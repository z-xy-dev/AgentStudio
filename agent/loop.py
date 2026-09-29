"""Agent run loop: provider routing, tool-call loop, permissions, history cap."""
import json
import os
import re
import sys
import uuid
import subprocess
import time
import threading
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import tools as toolmod
from . import context
from . import providers
from . import memory as mem
from . import harness
from . import compaction
from . import tool_archive
from . import microcompact
from . import churn_guard
from . import session_state
from .checkpoint import CheckpointManager
from .diff_engine import StagingManager


def _log(msg):
    """打印调试日志到 stderr，便于定位问题。"""
    ts = time.strftime("%H:%M:%S", time.localtime())
    print(f"[agent-loop {ts}] {msg}", file=sys.stderr, flush=True)


def _lint_file(filepath):
    """Lint a single file, return list of error dicts or empty list if clean.

    Supports Python (py_compile), plain JS (.js/.mjs via node --check),
    JSON (json.load). TS/JSX (.ts/.tsx/.jsx) are SKIPPED on purpose —
    see the comment in the branch below (node --check misreports them).
    Returns [{"line": int, "message": str, "severity": "error"}, ...]
    """
    if not os.path.isfile(filepath):
        return []
    ext = os.path.splitext(filepath)[1].lower()
    errors = []
    try:
        if ext == '.py':
            r = subprocess.run(
                [sys.executable, "-m", "py_compile", filepath],
                capture_output=True, text=True, timeout=10,
                encoding="utf-8", errors="replace",
            )
            if r.returncode != 0:
                for line in r.stderr.split('\n'):
                    if 'Error' in line or 'error' in line:
                        errors.append({"line": 0, "message": line.strip(), "severity": "error"})
        elif ext in ('.ts', '.tsx', '.jsx'):
            # ★ 2026-09-19 真实误报缺陷：node --check 不认识 JSX/TS 语法——
            #   实测（node v22.22.2）：.tsx **恒报** ERR_UNKNOWN_FILE_EXTENSION
            #   （rc=1，无论代码对错）；.ts 恰好能过（22 原生 type-stripping），
            #   但该行为随 node 版本漂移，不可依赖。
            #   误报的代价极大：每次写完前端文件都会 emit"检测到 N 个语法错误，
            #   AI 将尝试自动修复"→ 模型被注入的 [LINT ERROR] 带去修一个
            #   不存在的错误 → 结账复检仍误报 → 用户看到"❌ 自动修复未成功"
            #   的假警报（AgentLearn 会话实翻车，用户："还是没和我说干了什么"）。
            #   语法验证交给项目自己的 tsc / vite build 流程——宁可跳过，不可误报。
            return []
        elif ext in ('.js', '.mjs'):
            try:
                r = subprocess.run(
                    ["node", "--check", filepath],
                    capture_output=True, text=True, timeout=10,
                    encoding="utf-8", errors="replace",
                )
                if r.returncode != 0 and r.stderr:
                    # 报错首行常是 "node:internal/..." 堆栈，对用户没意义；
                    # 取第一条人类可读的错误行（如 SyntaxError 描述）。
                    lines = [l.strip() for l in r.stderr.strip().splitlines() if l.strip()]
                    msg = next((l for l in lines if not l.startswith('node:internal')),
                               lines[0] if lines else r.stderr.strip())
                    errors.append({"line": 0, "message": msg[:500], "severity": "error"})
            except Exception:
                pass
        elif ext == '.json':
            try:
                with open(filepath, 'r', encoding='utf-8') as f:
                    json.load(f)
            except json.JSONDecodeError as e:
                errors.append({"line": e.lineno, "message": str(e), "severity": "error"})
    except Exception:
        pass
    return errors


def _est_tokens(text):
    """估算 token 数：CJK（含中文/全角）约 1 token/字，ASCII 约 1 token/4 字符。

    旧实现 len//4 把中文也按 4 字符≈1 token 算，对中文/代码严重低估约 2 倍，
    导致 enforce_context_budget 永远认为上下文没超 max_context_tokens、闸门形同虚设，
    上下文每轮膨胀到 17 万 token、单次任务累计输入 1300 万 token、花费虚高。
    这里按字符类型分别计：中文/全角标点按 ~1 token/字（贴近 cl100k 实测），
    ASCII 按 ~1/4，使预算闸门真正生效、从源头压住输入 token 与花费。
    """
    text = text or ""
    if not text:
        return 0
    cjk = 0
    ascii_chars = 0
    for ch in text:
        if ord(ch) > 0x2E80:  # CJK 统一表意文字 + 全角标点 + 假名/谚文等
            cjk += 1
        else:
            ascii_chars += 1
    return int(cjk + ascii_chars / 4.0) + 1


# ★ 上下文预算：默认按"当前模型窗口的百分比"算，而不是写死的绝对 token 数。
#
# 为什么改成百分比（2026-09-19，基于业界最佳实践 + 本项目实测）：
#   旧实现把 max_context_tokens 写成固定 200000，混用不同档位时严重错配 ——
#   DeepSeek V4.1-Flash 的窗口实测 **1,000,000**，固定 200K 等于白扔 80% 窗口，
#   大任务频繁触发压缩、反复重读同一批文件（反而更费 token）。
#   而 Copilot/Claude Code 等成熟产品的做法都是**按窗口占比**控制：
#   Claude Code 的 auto-compact 就是 `窗口 - 预留` 再减去安全垫，
#   按 fill% 而非绝对数判定（warn 70% / compact 85%）。
#
# 取值：
#   - agent.context_window_ratio（默认 0.6）：用窗口的 60%。
#     留 40% 给模型回复 + 工具输出增量，同时把占用压在"质量开始劣化"的
#     70% 线以下（长上下文"lost in the middle"共识）。
#   - agent.max_context_tokens：**显式配置时仍然生效**，并作为**上限**夹住
#     百分比结果 —— 用户想省钱就把这个调小，不必去碰比例。
#   - agent.default_context_window：查不到模型窗口时的兜底窗口（默认 200K）。
DEFAULT_CONTEXT_RATIO = 0.55
FALLBACK_CONTEXT_WINDOW = 200000

# ── 上下文模式预设（2026-09-26 新增显式开关）────────────────────────
# 用户要一个能一键切换的「大项目 / 短任务」开关，而不是每次手改
# auto_context_top_k 和 context_window_ratio。两个预设直接对应这两组旋钮：
#   large_project：高预算 + 多代码块，适合大型代码库长任务（0.85 / 8）；
#   short_task   ：低预算 + 少代码块，省 token（0.55 / 3）。
#
# 优先级（从高到低）：
#   1. 显式单项配置（context_window_ratio / auto_context_top_k）
#      —— 用户手动调过的单项，优先级最高（= 基于预设再微调）
#   2. context_profile 预设
#      —— 一键切换的快捷方式，short_task / large_project
#   3. 默认预设（short_task）
#      —— 什么都不配时默认省 token
CONTEXT_PROFILES = {
    "large_project": {"context_window_ratio": 0.85, "auto_context_top_k": 8},
    "short_task":    {"context_window_ratio": 0.55, "auto_context_top_k": 3},
}
DEFAULT_CONTEXT_PROFILE = "short_task"


def _resolve_context_profile(agent_cfg):
    """解析上下文模式：返回 (profile_name, preset_dict)。

    始终返回一个有效的预设（至少是默认 short_task），不会返回 None。
    显式单项配置（context_window_ratio / auto_context_top_k）由调用方
    在拿到预设后再覆盖，不在本函数里处理。
    """
    p = (agent_cfg or {}).get("context_profile")
    if isinstance(p, str) and p in CONTEXT_PROFILES:
        return p, dict(CONTEXT_PROFILES[p])
    # 未配置或非法 → 用默认预设（short_task = 省 token）
    return DEFAULT_CONTEXT_PROFILE, dict(CONTEXT_PROFILES[DEFAULT_CONTEXT_PROFILE])


def _profile_effective(agent_cfg, key, fallback=None):
    """取某个配置项的有效值：显式配置 > profile 预设 > fallback。

    统一优先级逻辑，避免每个调用点各写一套、行为不一致。
    """
    agent_cfg = agent_cfg or {}
    _prof_name, _prof = _resolve_context_profile(agent_cfg)
    val = agent_cfg.get(key)
    if val is not None and val != "":
        return val  # 显式配置优先
    val = _prof.get(key)
    if val is not None:
        return val  # 预设次之
    return fallback  # 兜底


def _resolve_context_budget(agent_cfg, config, model_id=None):
    """算出本轮实际的上下文预算（token）。

    优先级：模型窗口 × ratio，再用显式配置的 max_context_tokens 封顶。
    任何环节拿不到值都安全退化，绝不抛异常（预算统计不能拖垮主流程）。
    """
    agent_cfg = agent_cfg or {}
    try:
        win = 0
        try:
            win = int(providers.get_model_context_window(model_id, config) or 0)
        except Exception:
            win = 0
        if win <= 0:
            # 窗口未知：退到配置的兜底窗口（没有就用 200K）
            try:
                win = int(agent_cfg.get("default_context_window") or 0)
            except Exception:
                win = 0
            if win <= 0:
                win = FALLBACK_CONTEXT_WINDOW

        # 取比例：显式配置 > profile 预设 > 默认值
        _ratio_raw = _profile_effective(agent_cfg, "context_window_ratio",
                                        DEFAULT_CONTEXT_RATIO)
        try:
            ratio = float(_ratio_raw)
        except Exception:
            ratio = float(DEFAULT_CONTEXT_RATIO)
        # 夹到合理区间：比例太小会让 agent 几乎没法干活，太大则贴近劣化区
        ratio = min(max(ratio, 0.10), 0.90)
        budget = int(win * ratio)

        # ★ 关于旧的 max_context_tokens（这里是最容易搞错的一步）：
        #   它的历史语义是"绝对预算"，旧值 200000 是给当时 200K 窗口配的。
        #   现在预算改由「窗口 × ratio」决定后，**不再拿它去 min** ——
        #   否则会在 1M 窗口的档位上把预算重新锁死回 20 万，这次优化等于白做。
        #   收紧预算的正确入口是 context_window_ratio（比例），
        #   它对每个档位都自动成立；写死的绝对值换档位就会错配。
        #   budget 已由 win * ratio（ratio ≤ 0.9）保证不超过窗口本身。
        return max(budget, 1000)
    except Exception:
        return FALLBACK_CONTEXT_WINDOW


def _suggest_tool_name(bad_name, valid_names, max_suggest=3):
    """给一个不存在的工具名找出最接近的合法工具名（供纠错提示用）。

    用朴素编辑距离（工具名都短，开销可忽略）。没有足够接近的就返回空列表
    —— 宁可只说"这个工具不存在"，也不要瞎猜一个风马牛不相及的名字。
    """
    def _dist(a, b):
        if a == b:
            return 0
        la, lb = len(a), len(b)
        if not la or not lb:
            return la or lb
        prev = list(range(lb + 1))
        for i in range(1, la + 1):
            cur = [i] + [0] * lb
            for j in range(1, lb + 1):
                cur[j] = min(prev[j] + 1, cur[j - 1] + 1,
                             prev[j - 1] + (0 if a[i - 1] == b[j - 1] else 1))
            prev = cur
        return prev[lb]

    low = (bad_name or "").lower()
    scored = []
    for n in (valid_names or []):
        d = _dist(low, n.lower())
        # 阈值随名字长度放宽；太远的不要
        limit = max(2, int(len(n) * 0.5))
        if d <= limit:
            scored.append((d, n))
    scored.sort(key=lambda x: (x[0], x[1]))
    return [n for _, n in scored[:max_suggest]]


def _unknown_tool_text(name, valid_names):
    """工具名不存在时回给模型的纠错文本。

    ★ 为什么要有这道闸门（2026-09-19）：
    实测 DeepSeek 把界面上可见的**档位 label**（`DeepSeek V4.1-Flash`）当成工具名
    填进 function.name（工具名幻觉），而旧代码走的是 `execute()` 末尾的
    `[unknown tool: Flash]` —— 模型收到这句会以为自己"调用了但失败了"，
    很可能换个名字再猜一次，连猜几轮白烧 token；用户端则看到一行莫名其妙的工具卡片。
    这里改成：**明确否定** + **给出候选** + **附上真实可用清单**，
    让模型一次就能自我纠正，而不是反复猜。
    """
    cands = _suggest_tool_name(name, valid_names)
    hint = ""
    if cands:
        hint = ("你是不是想调用：" + "、".join(f"`{c}`" for c in cands) + "？\n")
    listing = "、".join(sorted(valid_names or []))
    return (f"[工具不存在] 没有名为 `{name}` 的工具，本次调用未执行。\n"
            f"{hint}"
            f"请从以下已注册的工具里选一个正确的名字重试：\n{listing}\n"
            f"注意：不要把界面上的模型名称、档位名称或任务描述当成工具名。")


def _cfg_bool(value, default=False):
    """配置布尔解析：绝不信任 bool(str)（bool("false")==True 会误开危险开关）。

    手改配置或前端序列化都可能给出字符串；统一按白名单判定，空值回退 default。
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    if s == "":
        return default
    return s not in ("false", "0", "no", "off", "f")


# ══════════════════════════════════════════════════════════════════
# 上下文预算管理（省 token 的核心）
# ──────────────────────────────────────────────────────────────────
# 背景：agent 循环每轮都把整个 messages 重发给模型，输入量随轮次呈三角形
# 累积（第 N 轮要重发前 N-1 轮的所有工具输出）。80 轮 × 每轮 2K token 的
# 工具输出 ≈ 6.8M token，这是"读个项目就烧很多钱"的真正原因。
#
# 三级梯度压缩，绝大多数任务在第 1 级就够：
#   1) 老化：较早的工具输出 → 只留开头摘要（免费，立省大头）
#   2) 清除：仍超预算则把更老的工具输出整个移除
#   3) 摘要：最后手段才调 LLM 压缩（花钱，只在极端长任务触发）
# ══════════════════════════════════════════════════════════════════

def _friendly_error(e):
    """把异常翻译成用户看得懂的中文原因。

    AI 崩溃时抛 `PermissionError: [WinError 32] ...` 这种原始信息给用户，
    等于什么都没说——用户既不知道发生了什么，也不知道该怎么办。
    """
    s = f"{type(e).__name__}: {e}"
    low = s.lower()
    if "winerror 32" in low or "being used by another process" in low:
        return "文件被其它程序占用，请先关闭占用它的程序后重试"
    if "permission denied" in low or "winerror 5" in low or "eperm" in low or "eacces" in low:
        return "权限不足（可尝试以管理员身份运行，或关闭占用文件的程序）"
    if "filenotfound" in low or "no such file or directory" in low or "winerror 2" in low or "winerror 3" in low:
        return "文件或目录不存在"
    if "timed out" in low or "timeout" in low:
        return "操作超时"
    if "connection" in low or "ssl" in low or "proxy" in low:
        return "网络连接失败，请检查网络或代理设置"
    if "unicode" in low or "codec" in low or "gbk" in low:
        return "文件编码问题（文件可能不是 UTF-8 编码）"
    if "json" in low:
        return "参数或返回内容的 JSON 解析失败"
    if "memory" in low:
        return "内存不足"
    return s[:120]


# ══════════════════════════════════════════════════════════════════
# 工具调用确认策略
# ──────────────────────────────────────────────────────────────────
# 设计原则：不可逆 / 高风险的操作，无论 permission_mode 是什么都必须让用户点头；
# 普通文件编辑不弹窗（已有 checkpoint + staging diff + 一键回滚兜底），
# 否则每次写文件都弹确认会把流畅度毁掉。
# ══════════════════════════════════════════════════════════════════

# 一旦命中就必然不可逆或影响范围极大的命令
_DESTRUCTIVE_RE = re.compile(
    r"(\brm\s+(-rf|-fr|-r\s+-f|--recursive)\b)"
    r"|(\bgit\s+reset\s+--hard\b)"
    r"|(\bgit\s+clean\s+-[fdxFX]+)"
    r"|(\bgit\s+push\s+(-f|--force|--force-with-lease))"
    r"|(\bgit\s+checkout\s+--\s)"
    r"|(\bgit\s+branch\s+-[dD]\b)"
    r"|(\bdel\s+/[sfqSFQ])"
    r"|(\brmdir\s+/s)"
    r"|(\bformat\s+[a-zA-Z]:)"
    r"|(\bmkfs\b)"
    r"|(>\s*/dev/sd)",
    re.I,
)


# 无人值守模式下也绝不自动放行的目标：命中即视为"不可逆且影响范围极大"。
# 这一层是 sleep 场景的安全兜底 —— 用户睡觉时 agent 全自动跑，写文件/改代码
# 放行无所谓（有 checkpoint + diff 可回滚），但"删掉整个盘/整个用户目录"
# 这类操作没有回滚余地，必须硬拦。
#
# ⚠️ 这里最大的风险是【误判】：一旦把正常操作当成高危，夜里任务就会白停。
#   所以每个分支都要求「目标就是那个根本身」，不能只是以它开头 ——
#   例如 `rm -rf /tmp/x` 绝不能因为以 `/` 开头就被拦（曾写错成 `(/|...)`
#   分支，结果 `/tmp/xxx` 命中了裸 `/` 前缀，误判成清盘）。
_UNIX_ROOT = r"(?:/|/\*|/\.|/\*/\*)"          # /  或 /*  （必须到此为止）
_WIN_ROOT = r"(?:[a-zA-Z]:[\\/]?\*?|/[a-d](?:/\*)?)"  # C:  C:\  C:\*  /c  /c/*
_HOME_ROOT = r"(?:~|\$\{?HOME\}?|%USERPROFILE%)"
# 所有"根目标"的合集，供 rm 的两个分支复用
_TARGET = _UNIX_ROOT + r"|" + _WIN_ROOT + r"|" + _HOME_ROOT
# 目标根之后不能紧跟路径分隔符（否则是在删子目录，不是删根）
_ROOT_END = r"(?:\s*$|\s*[;&|)\"']|\s+2>|\s+>)"

_CATASTROPHIC_RE = re.compile(
    # ── rm -rf <root> / rm -fr <root>  （根本身，后面不能再跟 /xxx）──
    r"\brm\s+(?:-[a-zA-Z]+\s+)*-?[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+"
    r"(?:" + _TARGET + r")" + _ROOT_END
    + r"|\brm\s+(?:-[a-zA-Z]+\s+)*-?[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*\s+"
    r"(?:" + _TARGET + r")" + _ROOT_END
    # ── rm <root> -rf / rm <root> -fr （参数写在后面）──
    + r"|\brm\s+(?:" + _TARGET + r")\s+(?:-[a-zA-Z]+\s+)*-?[a-zA-Z]*[rf][a-zA-Z]*"
    + _ROOT_END
    # ── Windows: del /s /q C:\   rd /s /q C:\   rmdir /s /q C:\ ──
    + r"|\bdel\s+(?:/[sfqSFQ]+\s+)+[a-zA-Z]:[\\/]?" + _ROOT_END
    + r"|\brd\s+(?:/[sqSQ]+\s+)+[a-zA-Z]:[\\/]?" + _ROOT_END
    + r"|\brmdir\s+(?:/[sqSQ]+\s+)+[a-zA-Z]:[\\/]?" + _ROOT_END
    # ── 不可逆的底层操作 ──
    + r"|\bformat\s+[a-zA-Z]:"
    + r"|\bmkfs\b"
    + r"|>\s*/dev/sd"
    + r"|\bdd\s+.*\bof=/dev/"
    + r"|\bdiskpart\b"
    + r"|\bcipher\s+/w"
    + r"|\bvssadmin\s+delete\s+shadows"
    + r"|\bbcdedit\b",
    re.I,
)

# 整目录级别的危险目标（路径以这些为"根"时不允许被删除/清空）
_PROTECTED_ROOTS = (
    "c:\\", "d:\\", "c:\\windows", "c:\\program files", "c:\\program files (x86)",
    "c:\\programdata", "c:\\users", "c:\\users\\zxy",
    "/", "/etc", "/usr", "/bin", "/boot", "/system", "/library",
)


def _is_catastrophic(name, args):
    """无人值守模式的最后一道闸：返回 (risk: bool, why: str)。

    只拦"删根/格式化/加密覆盖"这类没有回滚余地的操作。普通 rm -rf <项目内目录>、
    git reset --hard、删除单个文件都不算 —— 那些有 checkpoint / git 兜底，
    夜里跑任务正需要它们能自动执行。

    ═══ 2026-09-23 加固：同一套「近似绕过」问题，这次在最高危的闸上 ═══

    旧实现两个洞（**都实测确认是真实等价写法**，不是理论构造）：

      · `DeleteFile` 用 `p == r`（归一化后**精确相等**）→ `C:\\Users\\ZXY\\.`
        与 `C:\\Users\\ZXY\\..` 绕过。实测 `ntpath.normpath` 会把它们分别
        解析成 `C:\\users\\zxy`（受保护）与 `C:\\users`（受保护），
        但守卫拿的是**未归一化的字符串**，所以看不见。
      · `_CATASTROPHIC_RE` 是**纯字符串正则**，不认 shell 的等价写法：
        `rm -rf "/"`（引号）、`rm -rf //`（连续斜杠）都能删根目录，正则都不匹配。
        实测 `rm -rf "./x//y"` 等价于删 `./x/y`，双斜杠确实被 shell 折叠。

    修法沿用敏感文件闸学到的范式：**先归一化/去壳，再按模式判**。
    这次把「命令预处理」和「路径归一化」两步都显式做出来，而不是让正则去猜。
    """
    if name == "Bash":
        cmd = (args.get("command") or "").strip()
        if cmd:
            # ★ 先做 shell 无关的形态归一，再匹配。
            #   ① 去掉成对的引号：`rm -rf "/"` 里的根其实是 `/`
            #   ② 折叠连续斜杠：`//` → `/`、`C://` → `C:/`（shell 与内核都这么做）
            #   不解析变量/通配（$HOME、*），那是下一层的事；这里只消除
            #   "写法不同但字面等价"的分歧。
            c = _strip_shell_quotes(cmd)
            c = re.sub(r"/{2,}", "/", c)
            if _CATASTROPHIC_RE.search(c) or _CATASTROPHIC_RE.search(cmd):
                return True, "高危命令（可能清空磁盘/根目录）"
            # 兜底：命令里出现「rm 且带递归+强制标志」且目标归一到根
            if _rm_targets_root(c):
                return True, "高危命令（rm 递归删除根目录）"
    if name == "DeleteFile":
        ps = args.get("paths") or ([args["path"]] if args.get("path") else [])
        for _p in ps:
            _hit = _protected_root_of(_p)
            if _hit:
                return True, f"受保护目录：{_hit}"
    return False, ""


def _strip_shell_quotes(s):
    """去掉命令里成对的引号，让 `rm -rf "/"` 与 `rm -rf /` 等价。

    ★ 只去引号、不动引号内容（不做转义解码）：目的是消掉"写法差异"，
      不是实现一个 shell 解析器 —— 解析器越复杂越容易自己出洞。
    """
    return s.replace("'", "").replace('"', "")


def _rm_targets_root(cmd):
    """命令是否是「rm 带递归+强制标志，且目标归一到根/受保护目录/当前目录」。

    ★ 为什么正则不够、还要这一层：`_CATASTROPHIC_RE` 要同时匹配标志组合与
      目标形态，写成一整条正则后**任何一处字面差异都会整体失配**
      （实测 `rm -rf //` 就漏了）。拆成"先判是不是 rm -rf，再单独归一路径"
      两个独立步骤，任一环节变宽都不会互相掩盖。

    ═══ 2026-09-23 补的三个洞（都是实测漏掉的）═══
      · `rm -rf .` / `..` / `./` —— **最容易真实发生的误操作**
        （agent 想"清空当前目录"，而当前目录可能是项目根甚至家目录）
      · `rm -r -f /` —— 短标志分开写（`-r` 与 `-f` 不相邻）
      · `rm --recursive --force /` —— 长标志写法
    判据统一为：**先把标志归一成"有递归 + 有强制"，再把目标归一到规范路径**，
    两步各自独立，不依赖标志与目标的字面顺序。
    """
    if not re.search(r"(^|[;&|(\s])rm\s", cmd):
        return False

    # ── 步骤 1：归一标志 ──
    #   合并短标志（`-r -f` / `-rf` / `-fr` 视为同一件事），并识别长标志。
    #   只扫"出现在 rm 之后、目标之前"的 token，避免把命令别处的 -f 算进来。
    _seg = cmd[re.search(r"(^|[;&|(\s])rm\s", cmd).end() - 3:]
    _recursive = bool(
        re.search(r"(?:^|\s)-[a-zA-Z]*r[a-zA-Z]*(?:\s|$)", _seg, re.I)
        or re.search(r"(?:^|\s)--recursive(?:\s|$)", _seg, re.I)
    )
    _force = bool(
        re.search(r"(?:^|\s)-[a-zA-Z]*f[a-zA-Z]*(?:\s|$)", _seg, re.I)
        or re.search(r"(?:^|\s)--force(?:\s|$)", _seg, re.I)
    )
    if not (_recursive and _force):
        return False

    # ── 步骤 2：归一到规范路径后判是不是"根" ──
    for _tok in re.findall(r"(?:^|\s)([^\s;&|]+)", _seg):
        if _tok.startswith("-") or _tok == "rm":
            continue
        if _is_root_target(_tok):
            return True
    return False


def _is_root_target(tok):
    """单个 rm 目标是否是"根 / 受保护目录 / 当前目录自身"。

    ★ `.` 与 `..` 必须拦：实测 `rm -rf .` 会递归删掉**当前目录的全部内容**
      （GNU rm 会拒绝裸 `.`，但 `rm -rf ./`、`rm -rf ..` 以及本机
      /bin/rm 的行为都不一致 —— 不能依赖某个实现去替我们兜底）。
      而 `rm -rf ./*.pyc`（带通配、只删某类文件）是**正当操作**，必须放行，
      所以判据是「**目标恰好是** `.`/`..`/`./`/`../`」，不是"以点开头"。
    """
    t = _strip_shell_quotes(str(tok or "")).strip()
    if not t:
        return False
    # 当前目录自身（含 ./  ../  ././ 这类等价写法）
    _t_norm = t.rstrip("/")
    if _t_norm in (".", "..", ".\\", "..\\") or _t_norm == "":
        return True
    # 受保护目录（含 /etc、C:\ 等，经归一化判定）
    if _protected_root_of(t):
        return True
    # Unix 根及其通配形态：/  /*  /**  /.  /./  （'.' 已在上一条覆盖）
    if re.match(r"^/\*{0,2}$", t) or re.match(r"^/\./?$", t):
        return True
    # 家目录（目标就是家目录本身，不是它下面的东西）
    if t in ("~", "$HOME", "${HOME}", "%USERPROFILE%"):
        return True
    return False


def _norm_win_path(p):
    """把路径归一到「小写、反斜杠、无尾斜杠、已解析 . 与 ..」的规范形态。

    ★ 用 `os.path.normpath` 而不是自己去点号：Windows 下 `.`/`..`/重复分隔符/
      正反斜杠混用的解析规则有历史包袱（如 `C:\\Users\\ZXY\\..` → `C:\\Users`），
      自己写得越"聪明"越容易和操作系统不一致。**解析交给标准库**。
    """
    s = str(p or "").strip().strip("'\"")
    if not s:
        return ""
    try:
        s = os.path.normpath(s)
    except Exception:
        pass
    return s.replace("/", "\\").lower().rstrip("\\")


def _protected_root_of(p):
    """p 归一到受保护根**本身**时返回该根名，否则返回 None。

    ★ 判据刻意保持「**等于**」而不是「以其为前缀」：
      旧实现就是等值判断，唯一的洞是**没归一化**（`C:\\Users\\ZXY\\.` 原样比较
      不等于 `c:\\users\\zxy`）。修法是加归一化，**不是把等值放宽成前缀** ——
      一放宽就会把 `C:\\Users\\ZXY\\Desktop\\AgentStudio` 这类正常项目路径全拦死
      （实测过：`c:\\` 前缀匹配会命中所有 C 盘路径，夜里任务全停）。
      "删根"才没有回滚余地；"删项目内某个子目录"有 checkpoint 兜底，必须放行。
    """
    n = _norm_win_path(p)
    if not n:
        return None
    for root in _PROTECTED_ROOTS:
        r = _norm_win_path(root)
        if not r:
            continue
        if n == r:
            return root
    # 额外：`C:\Users\ZXY\..` 归一成 `C:\Users`，命中的是 c:\users 而不是
    # c:\users\zxy —— 等值比较已经覆盖，这里不需要前缀放宽。
    return None


def _tool_digest(name, args):
    """把一次工具调用压成一行供用户审查（pre_tool 钩子与确认弹窗共用）。

    只取"决定了这次调用实质"的字段，刻意不做通用 JSON dump：Write 的 content
    可能是上万字符，塞进弹窗既没人看也拖慢渲染。
    """
    try:
        a = args if isinstance(args, dict) else {}
    except Exception:
        a = {}
    if name == "Bash":
        return str(a.get("command") or "").strip()[:400]
    if name in ("Edit", "Write", "MultiEdit"):
        _p = a.get("path") or a.get("file") or ""
        _extra = ""
        if name == "Edit":
            _old = str(a.get("old_string") or "")
            _extra = "  ←「%s」" % _old.replace("\n", "⏎")[:60] if _old else ""
        elif name == "Write":
            _extra = "（写入 %d 字符）" % len(str(a.get("content") or ""))
        elif name == "MultiEdit":
            _extra = "（%d 处替换）" % len(a.get("edits") or [])
        return f"{_p}{_extra}".strip()
    if name == "DeleteFile":
        _ps = a.get("paths") or ([a["path"]] if a.get("path") else [])
        return "、".join(str(x) for x in _ps)[:400]
    if name == "SubAgent":
        return str(a.get("task") or "").replace("\n", " ")[:200]
    if name == "Skill":
        return str(a.get("name") or "")
    for _k in ("query", "pattern", "test_cmd", "summary", "message"):
        if a.get(_k):
            return str(a[_k]).replace("\n", " ")[:200]
    return ""


def _tool_paths(name, args):
    """取一次工具调用涉及的文件路径（供钩子做后缀/目录判断）。

    为什么单独给这个（2026-09-22 实测踩到）：digest 是**给人看的一行摘要**，
    Write 的 digest 形如 `NOTES.md（写入 5 字符）` —— 钩子作者写
    `digest.endswith('.md')` 永远为假，钩子看起来生效了却从不拦截，
    这种"静默不生效"最难排查。所以把结构化字段单独提供给钩子：
    要判断路径就用 AGENTSTUDIO_TOOL_PATHS，不要解析 digest。
    返回 JSON 数组（可能为空数组）。
    """
    try:
        a = args if isinstance(args, dict) else {}
    except Exception:
        a = {}
    out = []
    for k in ("path", "file"):
        v = a.get(k)
        if v:
            out.append(str(v))
    for p in (a.get("paths") or []):
        if p:
            out.append(str(p))
    try:
        return json.dumps(out, ensure_ascii=False)
    except Exception:
        return "[]"


def _run_pre_tool_hooks(hooks, name, args, project_dir):
    """执行 pre_tool 钩子。返回 (verdict, out, hook_name)。

    verdict 三态，**语义必须严格区分**（这是本项目的铁律：绝不能用真假值搪塞）：
      ""    = 没有钩子表态，照常走后续权限判定
      "allow" = 钩子明确放行 → 跳过后续确认（**但不越过 _is_catastrophic**）
      "deny"  = 钩子明确拒绝 → 不执行，理由回给模型
    钩子崩溃 / 超时 / 输出无法解析一律视为**不表态**，绝不能当成拒绝 ——
    否则一个配置写错的钩子会让所有工具调用静默失效。
    """
    if not hooks:
        return "", "", ""
    import subprocess as _sp
    for h in hooks:
        if not isinstance(h, dict):
            continue
        cmd = h.get("run")
        if not cmd:
            continue
        hname = h.get("name") or cmd
        timeout = int(h.get("timeout", 10))
        env = os.environ.copy()
        env["AGENTSTUDIO_TOOL"] = str(name)
        env["AGENTSTUDIO_TOOL_ARGS"] = json.dumps(args, ensure_ascii=False, default=str)[:4000]
        env["AGENTSTUDIO_TOOL_DIGEST"] = _tool_digest(name, args)
        # 结构化路径：让钩子能可靠地按后缀/目录过滤，不必解析 digest（见 _tool_paths）
        env["AGENTSTUDIO_TOOL_PATHS"] = _tool_paths(name, args)
        try:
            r = _sp.run(cmd, shell=True, cwd=project_dir, capture_output=True,
                        text=True, timeout=timeout, encoding="utf-8",
                        errors="replace", env=env)
            out = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
            verdict = ""
            for line in out.splitlines():
                _l = line.strip().lower()
                if _l in ("allow", "deny"):
                    verdict = _l
                elif _l.startswith("allow:"):
                    verdict = "allow"
                elif _l.startswith("deny:"):
                    verdict = "deny"
            _log(f"[hooks] pre_tool「{hname}」{name} → {verdict or '(不表态)'} "
                 f"(exit={r.returncode})")
            if verdict:
                return verdict, out, hname
        except _sp.TimeoutExpired:
            _log(f"[hooks] pre_tool「{hname}」超时(>{timeout}s)，按不表态处理")
            return "", f"[pre_tool 钩子「{hname}」超时，未表态，已忽略]", hname
        except Exception as e:
            # 钩子自身出错绝不能拦下工具调用，只记日志
            _log(f"[hooks] pre_tool「{hname}」异常: {e}，按不表态处理")
            return "", f"[pre_tool 钩子「{hname}」执行异常，未表态，已忽略]", hname
    return "", "", ""


def _needs_confirm(name, args, cat, perm_mode, always_confirm=True):
    """
    判断一次工具调用是否需要弹窗让用户确认。

    返回 (need_confirm: bool, reason: str, force: bool)

    三档规则：
    1) always_confirm（默认开，配置 agent.confirm_destructive）：
       删除文件、破坏性命令、风险命令 —— 任何权限模式下都要求确认，
       且 force=True（前端的"总是允许"白名单也不能自动放行）。
    2) permission_mode == "ask"：写类工具也要确认；exec 类里非风险命令放行
       （沿用既有策略，避免每条 ls/cat 都弹窗）。此时 force=False，
       用户勾选"总是允许"后白名单可以生效。
       ★ MCP 工具（cat == "mcp"）同样必须确认（2026-09-23 修，实测真缺陷）：
         `get_tool_category()` 给 `mcp__*` 返回的是 "mcp"，而旧判据只认
         ("write","exec") —— 于是**第三方 MCP 工具在询问模式下完全绕过弹窗**。
         实测 `mcp__filesystem__delete_file` / `mcp__shell__run` 返回
         (False,'',False) 静默执行，而同等危害的 Write/DeleteFile 会弹窗。
         MCP 服务器是可以执行 shell / 联网 / 删盘的**任意第三方代码**，
         用户选「询问」模式的全部预期就是"动手前问我"，这条不能有例外。
         用 `str(name).startswith("mcp__")` 兜底而不是只信 cat：类别判定若将来
         被改动（或某个 MCP 工具没带 category），前缀仍然能兜住。
    3) permission_mode == "unattended"（无人值守）：一切自动放行，
       连上面的破坏性操作也不弹窗 —— 场景是"用户睡觉了跑长任务，没人点确认"，
       否则任务会卡在等待授权上直到天亮。安全兜底改为 _is_catastrophic：
       只硬拦"删盘/格式化"这类没有回滚余地的操作，返回 need_confirm=True 且
       force=True（不可放行）。调用方看到 force=True 且无人值守时会直接拒绝执行
       而不是弹窗，因为弹了也没人点。
    """
    cmd = ""
    if name == "Bash":
        cmd = args.get("command") or ""

    # MCP 工具单独识别一次：第三方任意代码，权限判定必须走最保守的一侧。
    # 同时用于 unattended 分支的兜底（下面注释说明）。
    _is_mcp_tool = (cat == "mcp") or str(name).startswith("mcp__")

    if perm_mode == "unattended":
        catastrophic, why = _is_catastrophic(name, args)
        if catastrophic:
            return True, f"无人值守模式安全兜底：{why}", True
        return False, "", False

    if always_confirm:
        if name == "DeleteFile":
            return True, "删除文件不可恢复", True
        if cmd and _DESTRUCTIVE_RE.search(cmd):
            return True, "破坏性命令", True
        if cmd and toolmod.risky_command(cmd):
            return True, "风险命令", True

    if perm_mode == "ask" and (cat in ("write", "exec") or _is_mcp_tool):
        # exec 类里非风险命令放行；MCP 不适用这条豁免 —— 我们**判断不了**第三方
        # 工具的内部行为（名字里没有 shell 也可能在删盘），所以一律弹窗。
        if cat == "exec" and not _is_mcp_tool and not toolmod.risky_command(cmd):
            return False, "", False
        _why = ("MCP 工具来自第三方服务器，可能会执行命令/联网/改动文件"
                if _is_mcp_tool else "当前权限模式为「询问」")
        return True, _why, False

    return False, "", False


def _tool_error_text(name, e):
    """工具抛异常时喂给模型的内容：说清原因 + 逼它换方法，而不是原地重试。"""
    return (
        f"[工具执行异常] 工具 {name} 执行时抛出异常：{type(e).__name__}: {e}\n"
        f"原因推测：{_friendly_error(e)}\n"
        "请分析根本原因后换一种方式达成目标（换工具、改参数、先创建缺失的目录等），"
        "不要原样重复刚才这次调用。若尝试多种方式仍无法解决，"
        "请直接向用户说明：出了什么问题、你已经试过什么、建议用户怎么做。"
    )


# ══════════════════════════════════════════════════════════════════
# 只读工具并发预取
# ──────────────────────────────────────────────────────────────────
# 模型一轮里常一次性发 5~10 个 Read/Grep 去探索代码库，原先 `for c in tool_calls`
# 串行执行要排队，大项目里这段等待很可感。这些工具互不依赖且只读，可以并发。
# 写类工具（Edit/Write/MultiEdit/DeleteFile/Bash/GitCommit）保持严格串行。
# ══════════════════════════════════════════════════════════════════
_SAFE_PARALLEL_TOOLS = {
    "Read", "Grep", "Glob", "SearchCodebase",
    "GitStatus", "GitDiff", "GitLog", "WebFetch",
}


def prefetch_readonly_tools(tool_calls, base_ctx, enabled=True, max_workers=8):
    """并发预取一轮里所有只读工具的结果，返回 {tool_call_id: (out, imgs)}。

    这里只做"执行"，不做任何有副作用的事（不 emit 状态、不改 messages）；
    主循环随后仍按原顺序串行消费结果，所以 checkpoint / staging diff /
    lint / 重复调用熔断等逻辑完全不受影响。
    任一工具抛异常都会被捕获并转成错误文本，不会让整轮崩掉。
    """
    if not enabled or len(tool_calls) < 2:
        return {}
    jobs = []
    for c in tool_calls:
        nm = (c.get("function") or {}).get("name", "")
        if nm not in _SAFE_PARALLEL_TOOLS:
            continue
        try:
            args = json.loads((c.get("function") or {}).get("arguments") or "{}")
        except Exception:
            args = {}
        jobs.append((c.get("id"), nm, args))
    if len(jobs) < 2:
        return {}

    results = {}

    def _one(tid, nm, args):
        ctx = dict(base_ctx)
        ctx["tool_id"] = tid
        try:
            return tid, toolmod.execute(nm, args, ctx)
        except Exception as e:
            return tid, (_tool_error_text(nm, e), [])

    try:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(jobs))) as ex:
            futs = [ex.submit(_one, tid, nm, args) for tid, nm, args in jobs]
            for fut in as_completed(futs):
                try:
                    tid, val = fut.result()
                    results[tid] = val
                except Exception as e:
                    _log(f"[并行] 预取结果异常: {e}")
    except Exception as e:
        _log(f"[并行] 线程池不可用，回退串行: {e}")
        return {}
    if results:
        _log(f"[并行] 并发执行了 {len(results)} 个只读工具")
    return results


# 可以并发的写工具。Bash / GitCommit / DeleteFile 不在此列：
#   - Bash 副作用不可预测，无法静态判断它动了哪个文件；
#   - DeleteFile 一旦与其它操作交错，误删代价过高。
_PARALLELIZABLE_WRITE_TOOLS = {"Edit", "Write", "MultiEdit"}


def _write_target(name, args):
    """取写操作的目标文件（项目内相对路径，统一分隔符）。无法判断返回 None。"""
    if name not in _PARALLELIZABLE_WRITE_TOOLS:
        return None
    p = args.get("path") or ""
    if not p:
        return None
    return str(p).replace("\\", "/").lstrip("/")


def _plan_parallel_writes(tool_calls, prep, agent_cfg, enabled=True):
    """挑出本轮可以并发执行的写操作，返回 {tool_call_id}。

    并发条件（全部满足才允许）：
      1. 工具是 Edit/Write/MultiEdit（副作用可静态界定为目标文件）；
      2. 这些操作的目标文件互不相同 —— 同一文件的两次 Edit，后者的
         old_string 依赖前者的结果，并发会互相覆盖或匹配失败；
      3. 都已通过权限检查（需要用户确认的一律串行，避免并发弹窗）；
      4. 至少 2 个才值得开线程。
    """
    if not enabled or len(tool_calls) < 2:
        return set()
    by_file = {}
    for c in tool_calls:
        tid = c.get("id")
        ent = prep.get(tid)
        if not ent or not ent.get("allowed"):
            continue
        name = ent["name"]
        if name not in _PARALLELIZABLE_WRITE_TOOLS:
            continue
        target = _write_target(name, ent["args"])
        if target is None:
            continue
        # 同一文件出现两次 → 整个文件退出并发（保守但正确）
        if target in by_file:
            by_file[target] = None
        else:
            by_file[target] = tid
    ids = {tid for tid in by_file.values() if tid}
    if len(ids) < 2:
        return set()
    return ids


def _plan_parallel_subagents(tool_calls, prep, agent_cfg, enabled=True):
    """挑出本轮可以并发执行的 SubAgent，返回 {tool_call_id}。

    并发条件：
      1. 至少 2 个 SubAgent（1 个没必要开线程）；
      2. 都已通过权限检查（要弹窗确认的一律串行，避免并发弹窗）；
      3. ★ focus_files 互不重叠 —— 两个子 Agent 盯着同一个文件时，它们很可能
         各自去改那个文件，并发写会互相覆盖。有重叠就整批退回串行。
         这是"能用静态信息判出来的冲突"，比事后回滚便宜得多。
    """
    if not enabled or len(tool_calls) < 2:
        return set()
    entries = []
    for c in tool_calls:
        tid = c.get("id")
        ent = prep.get(tid)
        if not ent or not ent.get("allowed"):
            continue
        if ent.get("name") != "SubAgent":
            continue
        args = ent.get("args") or {}
        ff = args.get("focus_files") or []
        norm = set()
        for f in ff:
            if not f:
                continue
            norm.add(str(f).replace("\\", "/").lstrip("/"))
        entries.append((tid, norm))
    if len(entries) < 2:
        return set()
    owner = {}
    for tid, norm in entries:
        for f in norm:
            if f in owner:
                _log(f"[并行子Agent] 关注文件重叠（{f}），退化为串行执行")
                return set()
            owner[f] = tid
    return {tid for tid, _ in entries}


def execute_tools_parallel(jobs, base_ctx, max_workers=4):
    """并发执行多个工具调用。jobs: [(tool_call_id, name, args)]。

    调用方必须保证这些 job 之间互不冲突（写操作见 _plan_parallel_writes，
    子 Agent 见 _plan_parallel_subagents）。
    返回 {tool_call_id: (out, imgs, ok)}；任一失败转成错误文本，不影响其它 job。
    """
    if not jobs:
        return {}
    results = {}

    def _one(tid, nm, args):
        ctx = dict(base_ctx)
        ctx["tool_id"] = tid
        try:
            out, imgs = toolmod.execute(nm, args, ctx)
            return tid, (out, imgs, True)
        except Exception as e:
            return tid, (_tool_error_text(nm, e), [], False)

    try:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(jobs))) as ex:
            futs = [ex.submit(_one, tid, nm, args) for tid, nm, args in jobs]
            for fut in as_completed(futs):
                try:
                    tid, val = fut.result()
                    results[tid] = val
                except Exception as e:
                    _log(f"[并行写] 结果异常: {e}")
    except Exception as e:
        _log(f"[并行写] 线程池不可用，回退串行: {e}")
        return {}
    if results:
        _log(f"[并行] 并发执行了 {len(results)} 个工具调用")
    return results


# 旧名保留：并发执行器本身不区分读写，写操作与 SubAgent 共用同一套实现
execute_writes_parallel = execute_tools_parallel


# ── 会话级冻结系统提示（Scheme A：最大化 DeepSeek 前缀缓存命中）──
# DeepSeek 前缀缓存要求系统提示整段逐字节一致才命中（命中仅收 1/10 费用）。
# 我们把整条系统提示按 (conv_id, handoff) 冻结；仅在「提示代际」变化
# （写工具成功 / 记忆或决策写入，见 context.bump_prompt_generation）时重建。
# 代际不变则两次构建产出完全一致的字符串，前缀缓存才能持续命中。
_SYSPROMPT_CACHE = {}


def _get_system_prompt(project_dir, config, conv_id, inject_handoff):
    gen = context.get_prompt_generation(project_dir)
    key = (conv_id, bool(inject_handoff))
    cached = _SYSPROMPT_CACHE.get(key)
    if cached is not None and cached[1] == str(project_dir) and cached[2] == gen:
        return cached[0]
    prompt = context.build_system_prompt(project_dir, config, inject_handoff=inject_handoff)
    _SYSPROMPT_CACHE[key] = (prompt, str(project_dir), gen)
    # 一个 conv 一个 key，数量很小；这里只是防御性兜底，避免极端情况下无限膨胀
    if len(_SYSPROMPT_CACHE) > 512:
        _SYSPROMPT_CACHE.clear()
    return prompt


def _pick_helper_cfg(config, main_cfg):
    """挑一个便宜的模型来干"打杂"的活（历史压缩、强制总结、lint 修复提示）。

    这些任务不需要旗舰推理能力，却会在长任务里被反复调用。默认用配置里的
    helper 槽位（建议填免费/极低价的模型）；没有配置就退回主模型。
    """
    h = config.get("helper")
    if isinstance(h, dict) and h.get("api_key") and h.get("base_url") and h.get("model"):
        return h
    return main_cfg


def _pick_cheap_model_cfg(config, main_cfg):
    """挑一个"便宜模型"给子任务/代码审查等场景用。

    ★ 2026-09-27 应用层智能路由（方案B）：简单任务用便宜模型，复杂任务才用主模型。

    优先级（从高到低）：
    1. agent.cheap_model 显式指定 → 从 models 列表按 id/name 查找
    2. 特殊值 "helper" → 直接用 helper 槽位的模型
    3. agent.subagent_cheap_model → 向后兼容
    4. 回退主模型

    返回 (cfg, label)：cfg 是 providers.chat 能用的配置 dict，label 是描述
    （用于日志/提示）。
    """
    agent_cfg = config.get("agent") or {}

    # 1：cheap_model（支持 "helper" 特殊值）
    _want = str(agent_cfg.get("cheap_model") or "")
    if _want == "helper":
        h = config.get("helper")
        if isinstance(h, dict) and h.get("api_key") and h.get("base_url") and h.get("model"):
            return h, f"{h.get('model', 'helper')}（helper）"
    elif _want:
        for m in (config.get("models") or []):
            if str(m.get("id")) == _want or str(m.get("name")) == _want:
                return m, f"{_want}（cheap_model）"

    # 2：subagent_cheap_model（向后兼容）
    _compat = str(agent_cfg.get("subagent_cheap_model") or "")
    if _compat:
        for m in (config.get("models") or []):
            if str(m.get("id")) == _compat or str(m.get("name")) == _compat:
                return m, f"{_compat}（subagent_cheap_model）"

    # 3：回退主模型
    return main_cfg, "主模型（无便宜模型配置）"


def _msg_text(m):
    """取出一条消息的纯文本（兼容 content 为 list 的多模态格式）。"""
    c = m.get("content")
    if isinstance(c, list):
        return " ".join(
            (p.get("text", "") if isinstance(p, dict) else str(p))
            for p in c
        )
    return str(c or "")


def _messages_tokens(messages):
    """只估算 messages 列表本身的 token（不含 system prompt / 工具 schema）。

    ★ 2026-09-29：新增计入 assistant 的 reasoning_content。
    推理模型（DeepSeek-reasoner / 智谱 GLM-Z1 等）每轮都会把上一轮的
    reasoning_content 原样带回 API（不带回会 400），所以它**确实是每轮
    实际发送的 token**，漏算会让预算闸门低估真实占用、在推理模型场景下
    形同虚设。计进来后闸门才会准确触发压缩 —— 而压缩只会把"旧轮"的
    reasoning_content 整段替换成 system 摘要（loop.py:2669 的 recent 之外
    部分），最近几轮仍原样保留并正确回传，既不算错、也顺带把陈旧的
    推理链压掉（这正是省 token 想要的效果）。
    非推理模型消息里根本没有 reasoning_content 字段，get 返回 None → 0，
    天然不影响其它模型。
    """
    total = 0
    for m in messages:
        total += _est_tokens(_msg_text(m))
        rc = m.get("reasoning_content")
        if rc:
            total += _est_tokens(rc)
        for tc in (m.get("tool_calls") or []):
            fn = tc.get("function") or {}
            total += _est_tokens(str(fn.get("name", "")) + str(fn.get("arguments", "")))
    return total


# 非对话部分的固定开销（system prompt + 工具 schema）缓存。
# 这两块只依赖 project_dir/config，一轮任务内不会变，且体积可观
# （实测 system ≈5.0K + 工具 schema ≈4.6K ≈ 9.6K），漏算会让预算门槛
# 和前端进度条都严重偏低——真正的输入量还没到对话历史就先撞上模型上限。
_session_tokens_cache = {}


def get_session_overhead(project_dir, config, tool_schemas=None, inject_handoff=False):
    """估算"每次请求都要重发的固定开销"：system prompt + 工具 schema。

    这是 _context_tokens 与前端 /api/tokens/count 的共同口径来源。
    inject_handoff: 新会话第一轮 system 里会多一块 handoff 注入，
    这里传同样的标志，保证预算口径与模型实际看到的一致。
    任何异常都退化为 0——预算统计绝不能让主流程崩。
    """
    try:
        key = (str(project_dir or ""), id(config), len(tool_schemas or ()), bool(inject_handoff))
        hit = _session_tokens_cache.get(key)
        if hit is not None:
            return hit
        total = 0
        try:
            total += _est_tokens(context.build_system_prompt(
                project_dir, config, inject_handoff=inject_handoff))
        except Exception:
            pass
        if tool_schemas is None:
            try:
                tool_schemas = toolmod.get_all_tool_schemas(project_dir, config)
            except Exception:
                tool_schemas = []
        try:
            total += _est_tokens(json.dumps(tool_schemas, ensure_ascii=False))
        except Exception:
            pass
        _session_tokens_cache.clear()   # 只服务当前这一轮，避免 id() 复用串味
        _session_tokens_cache[key] = total
        return total
    except Exception:
        return 0


def _context_tokens(messages, overhead=0):
    """估算一次模型请求的真实输入 token：messages + 固定开销。

    overhead 由 get_session_overhead() 提供（system prompt + 工具 schema）。
    旧版只算 messages，导致：
      ① enforce_context_budget 严重低估，压缩触发过晚、真撞墙时已来不及；
      ② 前端 36.0K (68%) 这类数字看似自洽，实际每次都少算了那份固定开销。
    """
    return _messages_tokens(messages) + max(int(overhead or 0), 0)


def truncate_tool_output(out, max_chars=6000):
    """工具输出智能截断：保留头部（多为路径/错误）与尾部（多为结果），
    中间折叠成一行提示。避免一个 npm test / git log 塞进上万 token。"""
    if not out or len(out) <= max_chars:
        return out
    head = int(max_chars * 0.65)
    tail = max(max_chars - head, 0)
    omitted = len(out) - head - tail
    note = (f"\n\n…[中间省略 {omitted} 字符，内容过长已被折叠；"
            "如需查看具体段落请缩小范围重新读取]…\n\n")
    if tail <= 0:
        return out[:head] + note
    return out[:head] + note + out[-tail:]


# 子 Agent 报告里承载结论的段落标记（见 subagent.py 的返回格式）。
_SUB_RESULT_MARK = "📝 结果："
_SUB_TAIL_MARKS = ("📋 子任务清单：", "ℹ️ 子任务上下文较长", "⚠️ 有 ")


def _truncate_subagent_report(out, max_chars=6000):
    """子 Agent 报告的专用截断：**优先保结论**，而不是保头尾。

    为什么不能复用 truncate_tool_output（2026-09-23）：
    子 Agent 报告的格式是

        [SubAgent] 子任务完成（深度模式 · 角色 reviewer · 25/25 轮）
        📋 任务：xxx
        📝 结果：
        <真正有价值的结论，可能几千字>
        📋 子任务清单：3/5 完成 …

    通用截断按"头 65% + 尾 35%"保留 —— 头是状态行与任务复述、尾是待办清单，
    **唯独中间的结论被折叠**。而结论正是主 Agent 需要的全部。
    实测 deep 模式报告约 9000 字符时，结论被砍掉 70% 以上。

    这里改为锚定结构：先保住元信息头（到 `📝 结果：` 为止，通常很短），
    剩余预算全部给结论正文；若还放不下，结论段内部按"保头 + 保尾"再收一次
    （结论的开头是"做了什么"、结尾是"下一步/注意事项"，两头都不能丢）。
    """
    if not out or len(out) <= max_chars:
        return out

    # 元信息头 + 结论正文
    idx = out.find(_SUB_RESULT_MARK)
    if idx < 0:
        # 不是预期格式（比如被中断的提示），退回通用逻辑
        return truncate_tool_output(out, max_chars)

    meta = out[:idx + len(_SUB_RESULT_MARK)]
    body = out[idx + len(_SUB_RESULT_MARK):]

    # 元信息头本身过长（任务描述很啰嗦）时也要收，但**必须保住它的尾部** ——
    # `📝 结果：` 这个标记就在头部的最末尾，砍头会把标记一起砍掉，
    # 于是"结论从哪开始"这个信息就没了（2026-09-23 实测踩到：第一版写
    # `meta[:cap]`，结果 meta 只剩下状态行和半截任务描述，标记消失）。
    # 头部真正必要的是：状态行（第 1 行）+ `📋 任务：` + `📝 结果：`，
    # 所以超长时保留前 300 字符 + 最后 meta_cap 字符。
    meta_cap = min(len(meta), max(int(max_chars * 0.25), 400))
    if len(meta) > meta_cap:
        _keep_front = min(300, meta_cap // 2)
        _keep_back = meta_cap - _keep_front
        meta = (meta[:_keep_front]
                + "\n…（任务描述过长已截断）…\n"
                + meta[-_keep_back:])
    body_budget = max(max_chars - len(meta) - 200, 500)

    if len(body) <= body_budget:
        return meta + body

    # 结论段内部：保开头（做了什么）与结尾（注意事项/下一步）
    head = int(body_budget * 0.55)
    tail = max(body_budget - head - 120, 100)
    omitted = len(body) - head - tail
    return (meta
            + body[:head]
            + f"\n\n…[子 Agent 结论过长，中间省略 {omitted} 字符"
              "；完整内容见子 Agent 的运行记录，如需细节可让它重跑并指定更窄的范围]…\n\n"
            + body[-tail:])


def _tool_call_files(messages):
    """建立 tool_call_id -> 目标文件 的映射，用于识别"活跃文件"相关的输出。

    工具结果消息本身不带文件名（只有 tool_call_id），必须回查发起它的那条
    assistant 消息里的 arguments 才能知道它属于哪个文件。
    """
    mapping = {}
    for msg in messages:
        for tc in (msg.get("tool_calls") or []):
            tid = tc.get("id")
            if not tid:
                continue
            fn = tc.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except Exception:
                args = {}
            if not isinstance(args, dict):
                continue
            p = args.get("path")
            if not p:
                paths = args.get("paths") or []
                p = paths[0] if paths else None
            if p:
                mapping[tid] = str(p).replace("\\", "/")
    return mapping


def _protected_tool_ids(messages, active_files):
    """算出与活跃文件相关的 tool_call_id 集合——这些输出不该被压缩掉。"""
    if not active_files:
        return set()
    active = {str(f).replace("\\", "/") for f in active_files if f}
    if not active:
        return set()
    return {tid for tid, f in _tool_call_files(messages).items() if f in active}


# 自动检索注入的分隔标记。★ 唯一真源：注入端与老化端都必须用这个常量。
#   2026-09-23 踩坑记录：最初两处各自硬编码中文字面量，且老化端的"已处理"判据
#   用了 _AUTO_CTX_STUB 的前 14 字符 —— 而那 14 字符正是注入自身的抬头标题，
#   于是"注入过"被误判成"已经老化过"，老化逻辑一次都没生效（测试当场抓到）。
_AUTO_CTX_MARK = "═══ 自动检索的相关代码 ═══"
_AUTO_CTX_STUB = ("\n\n" + _AUTO_CTX_MARK + "\n"
                  "（本轮的自动检索结果已精简以节省上下文；"
                  "如仍需这些代码，请用 SearchCodebase / Read 重新获取）\n")
# 判"已经老化过"的专用哨兵：只出现在占位符里，绝不出现在新鲜注入里
_AUTO_CTX_AGED_SENTINEL = "本轮的自动检索结果已精简以节省上下文"


def evict_old_tool_outputs(messages, keep_recent=8, stub_chars=300, protected_ids=None):
    """第 1 级：把较早的工具输出替换为开头摘要，只保留最近若干条完整输出。

    模型一旦"消化"过某次工具结果，后续轮次几乎不再需要它的全文。
    protected_ids 里的输出直接跳过——它们属于正在编辑/阅读的活跃文件，
    砍掉会让模型"看不到自己刚写的代码"，反复读回反而更费 token。
    返回被省下的字符数（用于日志/提示）。

    ★ 顺带处理**粘在 user 消息上的自动检索注入**（2026-09-23）：
      这类注入不是 role=="tool"，所以旧实现永远碰不到它 —— 实测 1300 token/轮
      会一路重发到会话结束。这里在"已经不是最后一条 user 消息"时把它换成占位符
      （最后一轮的要留着，那时它才有用）。放在同一级里是因为性质相同：
      都是"模型已经看过、后续轮次不必再看"的早期材料。
    """
    saved = 0
    # ── 先处理自动检索注入（不受 tool 条数门槛限制）──
    _last_user = -1
    for i, m in enumerate(messages):
        if m.get("role") == "user":
            _last_user = i
    for i, m in enumerate(messages):
        if not m.get("auto_ctx") or i >= _last_user:
            continue
        c = m.get("content")
        if not isinstance(c, str):
            m.pop("auto_ctx", None)
            continue
        # 已经老化过（占位符里有专用哨兵）→ 清标记收工，避免重复处理
        if _AUTO_CTX_AGED_SENTINEL in c:
            m.pop("auto_ctx", None)
            continue
        if _AUTO_CTX_MARK not in c:
            m.pop("auto_ctx", None)
            continue
        _head = c.split(_AUTO_CTX_MARK)[0]
        _new = _head + _AUTO_CTX_STUB
        saved += max(0, len(c) - len(_new))
        m["content"] = _new
        m.pop("auto_ctx", None)   # 处理过就不再重复处理

    idxs = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    if len(idxs) <= keep_recent:
        return saved
    for i in idxs[:-keep_recent]:
        m = messages[i]
        if protected_ids and m.get("tool_call_id") in protected_ids:
            continue
        c = m.get("content")
        if not isinstance(c, str) or not c:
            continue
        if c.startswith("[输出已老化"):
            continue  # 已处理过
        head = c[:stub_chars]
        _new = (
            "[输出已老化，仅保留开头摘要；如确需完整内容请重新调用该工具]\n"
            f"{head}\n…（已省略 {max(0, len(c) - stub_chars)} 字符）"
        )
        # ★ 负收益保护：老化文案本身就有几十字符，stub 又只省下"超出 300 字符"的
        #   部分。对一条本就短于（老化文案 + stub）的输出做老化，替换后**反而变长**
        #   —— 实测日志出现"省下约 -11 token"，压缩越压越大。这里直接跳过。
        if len(_new) >= len(c):
            continue
        saved += len(c) - len(_new)
        m["content"] = _new
    return saved


def drop_old_tool_outputs(messages, keep_recent=8, protected_ids=None):
    """第 2 级：仍超预算时，把更早的工具输出整条移除（保留 assistant 文本）。

    同样跳过 protected_ids（活跃文件相关输出）。
    """
    idxs = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    if len(idxs) <= keep_recent:
        return 0
    saved = 0
    for i in idxs[:-keep_recent]:
        m = messages[i]
        if protected_ids and m.get("tool_call_id") in protected_ids:
            continue
        c = m.get("content")
        if isinstance(c, str) and c:
            saved += len(c)
        m["content"] = "[该工具输出已为控制上下文长度而移除]"
    return saved


class BackgroundCompactor:
    """后台预压缩：在上下文接近预算上限时提前启动 LLM 摘要，消除同步阻塞。

    对标 WorkBuddy 异步后台压缩 + Claude Code 50% 前置触发。
    当上下文用量达到预算的 pre_compress_ratio（默认 75%）时，
    在后台线程里跑 _compress_history，等真正撞到 100% 时结果通常已就绪。

    线程安全：_lock 保护 _result 读写。
    daemon=True：进程退出时自动回收，不阻塞。
    """

    def __init__(self):
        self._thread = None
        self._result = None      # (summary, compressed_count, msg_fingerprints, keep_at_start)
        self._lock = threading.Lock()
        self._compressing = False

    def _fingerprint(self, msg):
        """对单条消息生成稳定指纹（用于兼容性校验）。"""
        try:
            raw = json.dumps(msg, sort_keys=True, ensure_ascii=False, default=str)
            return hashlib.md5(raw.encode("utf-8")).hexdigest()
        except Exception:
            return ""

    def try_start(self, messages, compress_fn, prov_cfg, emit, abort_check,
                  project_dir, conv_id, overhead, budget,
                  keep_recent=8, pre_ratio=0.75):
        """当上下文进入预压缩区间时启动后台压缩。

        只在 [pre_ratio × budget, budget) 区间、且无后台任务在跑时启动。
        压缩对象 = 与 enforce_context_budget 第3级相同的 old = body[:-keep]。
        """
        if self._compressing or (self._thread and self._thread.is_alive()):
            return False

        current = _context_tokens(messages, overhead)
        trigger = int(budget * pre_ratio)
        if current < trigger or current >= budget:
            return False  # 不在预压缩区间

        head = messages[0] if messages and messages[0].get("role") == "system" else None
        body = messages[1:] if head else list(messages)
        keep = min(keep_recent, max(4, len(body) // 4))
        if len(body) <= keep + 2:
            return False  # 消息太少，不值得压缩

        old = [dict(m) for m in body[:-keep]]
        fingerprints = [self._fingerprint(m) for m in old]

        _log(f"[预压缩] 启动后台压缩：{len(old)} 条消息，"
             f"当前 {current} / 预算 {budget}（触发线 {trigger}）")

        def _bg():
            self._compressing = True
            try:
                _silent_emit = lambda e: None  # 后台压缩不向前端推 notice
                summary = compress_fn(
                    old, prov_cfg, 4096, _silent_emit, abort_check,
                    project_dir=project_dir, conv_id=conv_id)
                with self._lock:
                    if summary:
                        self._result = (summary, len(old), fingerprints, keep)
                        _log(f"[预压缩] 后台完成：摘要 {len(summary)} 字符")
                    else:
                        self._result = None
                        _log("[预压缩] 后台完成但摘要为空")
            except Exception as e:
                with self._lock:
                    self._result = None
                    _log(f"[预压缩] 后台异常: {e}")
            finally:
                self._compressing = False

        self._thread = threading.Thread(target=_bg, daemon=True)
        self._thread.start()
        return True

    def try_get_result(self, old_messages):
        """检查预压缩结果是否可用且与当前消息兼容。

        兼容判据：old_messages 的前 N 条指纹与预压缩时一致（消息未被修改）。
        兼容时返回 (summary, compressed_count)；
        否则返回 None（调用方回退到同步压缩）。
        """
        with self._lock:
            if not self._result:
                return None
            summary, compressed_count, fingerprints, _keep = self._result
            # 消费后清空（一次性使用）
            self._result = None

        if len(old_messages) < compressed_count:
            return None  # 消息变少了，不兼容

        current_fps = [self._fingerprint(m) for m in old_messages[:compressed_count]]
        if current_fps != fingerprints:
            return None  # 消息被修改过，摘要可能过时

        _log(f"[预压缩] 命中：复用后台摘要，覆盖 {compressed_count} 条消息")
        return summary, compressed_count

    @property
    def is_running(self):
        return self._compressing or (self._thread and self._thread.is_alive())


def enforce_context_budget(messages, agent_cfg, emit, prov_cfg=None,
                           compress_fn=None, abort_check=None, active_files=None,
                           overhead=0, budget=None, config=None,
                           compress_project_dir="", compress_conv_id="",
                           bg_compactor=None):
    """按预算逐级压缩上下文。返回 (最终估算token数, 采取的动作描述)。

    active_files: 当前正在编辑/阅读的文件。与这些文件相关的工具输出会被
    保护，优先压缩无关历史——这是"保护活跃上下文"策略的核心。
    overhead: system prompt + 工具 schema 的估算 token（get_session_overhead）。
    计入它，预算才与"模型实际收到的输入"同口径。
    budget: 外部已算好的预算（调用方用 _resolve_context_budget 求过）。
            不传则就地按 max_context_tokens 取（保持旧调用点/旧测试的兼容）。
    config: 用于解析模型窗口；不传则退化为纯 max_context_tokens 口径。
    """
    if budget is None:
        # 无 config 时无法查模型窗口 → 保持旧行为（只用 max_context_tokens）
        if config is not None:
            budget = _resolve_context_budget(agent_cfg, config)
        else:
            budget = int(agent_cfg.get("max_context_tokens", 120000) or 0)
    budget = int(budget or 0)
    if budget <= 0:
        return _context_tokens(messages, overhead), ""
    keep_recent = int(agent_cfg.get("tool_output_keep_recent", 8) or 8)
    stub_chars = int(agent_cfg.get("tool_output_stub_chars", 300) or 300)

    # ★ 死锁短路：固定开销（system prompt + 工具 schema）本身就超过预算时，
    #   下面三级压缩全是针对 messages 的，压不动 overhead —— 无论历史清空到什么
    #   程度都必然 overflow。实测 interview-assistant：overhead 63703 > 预算 36000，
    #   于是**每一轮**都要白跑一遍压缩流程、还可能真发一次 LLM 摘要调用（烧钱+拖慢），
    #   结果依然超限。这里直接返回并说清原因，把问题交给人去调预算或精简提示词。
    _ov = max(int(overhead or 0), 0)
    if _ov > budget:
        _log(f"[预算] 固定开销 {_ov} 已超预算 {budget}，跳过压缩（压不动）")
        if emit:
            emit({"type": "notice", "text":
                  f"⚠️ 本项目的系统提示词 + 工具定义约 {_ov} token，已经超过上下文预算 "
                  f"{budget}。压缩历史无法减少这部分开销，因此本轮直接跳过压缩。"
                  f"请调大 agent.max_context_tokens，或精简项目记忆 / 项目规则文件。"})
        return _context_tokens(messages, _ov), "overhead_exceeds_budget"

    before = _context_tokens(messages, overhead)
    _over_budget = before > budget

    protected = None
    if active_files and agent_cfg.get("protect_active_files", True):
        protected = _protected_tool_ids(messages, active_files)

    # ══════════════════════════════════════════════════════════════
    # 第 0 级：微压缩（Microcompact）—— 本地、零 API 成本，所有压缩的第一道防线
    # ══════════════════════════════════════════════════════════════
    # ★ 为什么放在最前面（对标 Claude Code 的流水线设计）：它**不调用模型**，
    #   因此零成本零延迟。旧实现没有这一级，于是"模型把同一条失败命令重试 8 次、
    #   每轮塞 8KB 相同错误"这种最容易省、也最该省的重复，只能等预算爆掉后
    #   由"老化/移除"整条砍掉 —— 而那一级会连带丢掉**别的**有用输出来凑数。
    #   先把纯重复的噪音折掉，后面几级往往就不必启动了。
    #   microcompact 幂等（带哨兵前缀的不再处理），失败也不影响主流程。
    # ★ 注意：这一级**必须在"未超预算就早退"之前执行**。它是前置防线，
    #   意义就是趁便宜的时候顺手清掉纯重复噪音，而不是等预算爆了才动手。
    #   旧写法把 `if before <= budget: return` 放在它前面 → 大预算下永远轮不到，
    #   实测 5 条相同错误一条都不折（saved=0）。
    try:
        _mc_saved = microcompact.microcompact(messages, protected)
    except Exception as _mce:
        _mc_saved = 0
        _log(f"[预算] 第0级微压缩失败（忽略，继续走后续级别）: {_mce}")
    if _mc_saved:
        _now_mc = _context_tokens(messages, overhead)
        _log(f"[预算] 第0级微压缩折叠连续重复输出，省下约 {_mc_saved // 4} token → 当前 {_now_mc}")
        before = _now_mc
        _over_budget = before > budget
        if emit:
            # 无论是否因此回到预算内都要告知：这是"省了钱/省了上下文"的既成事实，
            # 静默瘦身违反"AI 做了什么必须可见"的项目铁律。
            emit({"type": "notice",
                  "text": f"🧹 检测到连续重复的工具输出，已折叠为指路摘要"
                          f"（省约 {_mc_saved // 4} token，完整原文可直接重跑该工具取回）"})

    if not _over_budget:
        return before, ("micro" if _mc_saved else "")

    # ★ 自适应保留条数（2026-09-23 修）：
    #   keep_recent 是"保留最近 N 条完整工具输出"的**偏好**，不是绝对约束。
    #   当工具消息**条数本来就少**（≤ keep_recent）但每条极大时，下面两级压缩
    #   会双双因为 `len(idxs) <= keep_recent` 而直接 return 0 —— 一个 token 都省不掉，
    #   最终落到 overflow。实测复现：3 条各 16 万字符的 Read 输出 → 130016 token
    #   压缩后**纹丝不动**，用户还收不到任何通知。
    #   修法：压不动就把保留条数逐步下调（8→4→2→1）再试，直到真正压下去。
    #   注意"保留条数"只影响**完整输出**保留几条，被老化的那部分仍保留开头摘要
    #   （stub_chars 字符），模型想细看可以重读 —— 不是把信息彻底删掉。
    # ★ 外层再叠一维"保护降级"（见 _protection_ladder）：某些情况下 keep_recent
    #   压到 1 也动不了一条，元凶是 protected 覆盖了全部输出，必须放开保护才压得动。
    for _prot, _prot_label in _protection_ladder(active_files, messages, agent_cfg):
        for _keep in _keep_recent_ladder(keep_recent, messages):
            saved = evict_old_tool_outputs(messages, _keep, stub_chars, _prot)
            now = _context_tokens(messages, overhead)
            if saved:
                _log(f"[预算] 第1级老化工具输出（保留最近 {_keep} 条"
                     f"{'，' + _prot_label if _prot_label else ''}），"
                     f"省下约 {saved // 4} token → 当前 {now}")
            if now <= budget:
                if emit:
                    _extra = ("（%s也一并老化了，如需细节请重新读取该文件）" % _prot_label
                              if _prot_label and _prot_label != "放开保护" else "")
                    emit({"type": "notice",
                          "text": f"🧹 上下文已达上限，较早的工具输出已压缩为摘要"
                                  f"（保留最近 {_keep} 条完整输出，省约 {saved // 4} token）{_extra}"})
                return now, "evict"

        # 第 2 级：移除（同样按阶梯下调保留条数）
        for _keep in _keep_recent_ladder(keep_recent, messages):
            saved2 = drop_old_tool_outputs(messages, _keep, _prot)
            now = _context_tokens(messages, overhead)
            if saved2:
                _log(f"[预算] 第2级移除旧工具输出（保留最近 {_keep} 条"
                     f"{'，' + _prot_label if _prot_label else ''}），"
                     f"再省约 {saved2 // 4} token → 当前 {now}")
            if now <= budget:
                if emit:
                    emit({"type": "notice", "text": "🧹 上下文仍然超限，更早的工具输出已移除"})
                return now, "drop"

    # 第 3 级：LLM 摘要（最后手段）
    if compress_fn and prov_cfg:
        try:
            keep = min(keep_recent, max(4, len(messages) // 4))
            head = messages[0] if messages and messages[0].get("role") == "system" else None
            body = messages[1:] if head else list(messages)
            if len(body) > keep + 2:
                old = body[:-keep]

                # ★ 异步预压缩优先（2026-09-24，对标 WorkBuddy/Claude Code）：
                #   如果后台预压缩结果已就绪且消息指纹兼容，直接复用——
                #   不阻塞主循环等 LLM 返回。
                #   不兼容（消息被修改/新增超过预压缩覆盖范围）时回退同步。
                _bg_summary = None
                _bg_compressed_count = 0
                _remaining_old = []  # 预压缩后新增的消息（保留为原样）
                if bg_compactor:
                    _bg = bg_compactor.try_get_result(old)
                    if _bg:
                        _bg_summary, _bg_compressed_count = _bg

                if _bg_summary and _bg_compressed_count > 0:
                    # 预压缩覆盖了 old[:_bg_compressed_count]，
                    # old[_bg_compressed_count:] 是预压缩后新增的——保留为原样。
                    _remaining_old = old[_bg_compressed_count:]
                    summary = _bg_summary
                    _log(f"[预算] 第3级使用后台预压缩结果（覆盖 {_bg_compressed_count} 条，"
                         f"新增 {_remaining_old and len(_remaining_old) or 0} 条保留）")
                else:
                    # 把 project_dir / conv_id 一并传下去 —— 压缩前要归档完整原文，
                    # 否则第 3 级压缩（最容易丢信息、也最不可逆的那一级）没有归档。
                    # 老签名不接受这两个参数时退回直接调用，避免破坏测试桩。
                    try:
                        summary = compress_fn(old, prov_cfg, 4096, emit, abort_check,
                                              project_dir=compress_project_dir,
                                              conv_id=compress_conv_id)
                    except TypeError:
                        summary = compress_fn(old, prov_cfg, 4096, emit, abort_check)
                if summary:
                    # ★ 压缩后重读（与主压缩路径同等待遇，2026-09-23 补收口）：
                    #   本级是"最容易丢信息也最不可逆"的一级，且长任务跑爆预算时
                    #   它才是真正常触发的入口——只给启动前压缩配重读、漏掉这里，
                    #   就是"同一机制的多个入口没过同一道闸"的老坑。
                    try:
                        _reread = session_state.build_reread_block(
                            compress_project_dir, old)
                    except Exception:
                        _reread = ""
                    if _reread and emit:
                        emit({"type": "notice",
                              "text": "📖 已自动重读压缩前最近编辑的文件，防压缩失忆"})
                    new_msgs = ([head] if head else []) + [
                        # 与主压缩路径同一句提醒：模型失忆后最容易做出与先前
                        # 不一致的修改，明确告知"先读再改"
                        {"role": "system", "content":
                            "[前序对话摘要]\n（注意：更早的对话已被压缩，细节你看不到了。"
                            "若下一步动作依赖某文件的当前内容，**先读一遍再改**。）\n"
                            + (_reread + "\n\n" if _reread else "") + summary}
                    ] + _remaining_old + body[-keep:]
                    messages[:] = new_msgs
                    now = _context_tokens(messages, overhead)
                    _log(f"[预算] 第3级 LLM 摘要压缩 → 当前 {now}")
                    if emit:
                        emit({"type": "notice", "text": "🧹 上下文超限，较早对话已由 AI 压缩为摘要"})
                    return now, "summarize"
        except Exception as e:
            _log(f"[预算] 第3级压缩失败: {e}")

    # 第 4 级（最后手段）：单条输出本身就是巨无霸时，前三级的"保留最近 N 条完整输出"
    # 策略全部失效 —— 因为元凶正是那条**要保留**的输出。实测：Read 一个 200KB 的
    # server.py → 单条 ≈5.4 万 token，keep 降到 1 时仍然一条不动、纹丝不动报 overflow。
    # 这里对**最长的几条近期工具输出**做有界截断（保头 65% + 保尾 35%，与
    # truncate_tool_output 同策略：头部多为路径/签名，尾部多为结果/报错）。
    # ★ 为什么敢处理"模型正要用的"最新输出：它已经在上一轮完整进入过模型视野并
    #   产出了这一轮决策；此刻留着它只会把整个请求顶爆，反而让任务直接失败。
    #   ★ 只处理**刚好够用**为止（逐条加严），不无差别砍所有输出。
    #
    # ═══ 2026-09-23 二次改造：截断 → 转存（对标 Cursor Dynamic Context Discovery）═══
    #   上一版这里是**直接截断**（丢掉中间、只留头尾）。问题：信息**不可逆丢失** ——
    #   模型事后要那段中间内容时毫无办法，只能整份重读（再被截一次）或干脆猜。
    #   Cursor 的实测做法是"把完整输出写成文件 + 告诉 agent 路径"：
    #     "write the output to a file and give the agent the ability to read it ...
    #      This has resulted in **fewer unnecessary summarizations**."
    #   本项目已具备取回通道：Grep 返回 路径:行号、Read 支持 offset/limit，
    #   归档又落在项目内（fs_access 白名单内），所以模型能直接精读回来。
    #   因此：**先转存拿路径，拿不到路径（归档失败）才退回截断**。
    _final = _context_tokens(messages, overhead)
    if _final > budget:
        _trunc_note = 0     # 退回截断的条数（无取回路径）
        _arch_note = 0      # 成功转存的条数（有取回路径）
        for _cap in (40000, 20000, 10000, 5000, 2000):
            idxs4 = [i for i, m in enumerate(messages)
                     if m.get("role") == "tool" and isinstance(m.get("content"), str)]
            # 只动超过当前上限的那些，别碰本来就小的
            touched = False
            for i in sorted(idxs4, key=lambda j: -len(messages[j]["content"])):
                m = messages[i]
                c = m["content"]
                if len(c) <= _cap:
                    continue
                # 已经处理过的不再处理（老化摘要 / 已转存 / 已截断）
                if (c.startswith("[输出已老化")
                        or c.startswith("[输出已转存")
                        or c.startswith("[输出为控制上下文已截断")):
                    continue
                _res = tool_archive.store_tool_output(
                    compress_project_dir, compress_conv_id, "tool_output",
                    c, tool_id=str(m.get("tool_call_id") or ""))
                if _res:
                    m["content"] = tool_archive.build_stub(
                        _res["rel"], c,
                        head_chars=max(int(_cap * 0.6), 200),
                        tail_chars=max(int(_cap * 0.24), 100))
                    _arch_note += 1
                else:
                    # 归档失败（磁盘满 / 权限）→ 退回截断，但**措辞说明无法取回**，
                    # 别让模型以为还能找回那段内容（静默降级 = 缺陷）
                    m["content"] = (
                        "[输出为控制上下文已截断（转存失败，该段内容无法取回）；"
                        "如需完整内容请用 Grep/带 offset 的 Read 缩小范围]\n"
                        + truncate_tool_output(c, _cap)
                    )
                    _trunc_note += 1
                touched = True
            _final = _context_tokens(messages, overhead)
            if _final <= budget:
                break
            # ★ 旧写法把"这一档没碰到任何东西"也当成结束条件 —— 那是致命的：
            #   _cap 是**从大到小**遍历的，最大档（40000）对"普遍只有几 KB 的常规
            #   文件读取"来说几乎必然 touched=False，于是循环第一轮就退出，
            #   20000/10000/5000/2000 这些真正能起作用的档位**一次都不执行**。
            #   实测：8 条各 4.7KB 的 Read 输出（22960 token，预算 20000），
            #   第 4 级一个字符都没动就退出，直接落到 overflow。
            #   正确语义：没碰到东西说明"这一档门槛太宽"，应当继续收紧；
            #   只有走到最后一档（2000）仍然无事可做，才是真的没得压了。
            if _cap == 2000:
                break
        if _arch_note or _trunc_note:
            _log(f"[预算] 第4级转存 {_arch_note} 条 / 截断 {_trunc_note} 条 → 当前 {_final}")
        if _final <= budget:
            if emit:
                _parts = []
                if _arch_note:
                    _parts.append(
                        f"把 {_arch_note} 条超大工具输出**完整转存为文件**"
                        f"（路径已写进上下文，需要时可 Grep + Read 精读取回）")
                if _trunc_note:
                    _parts.append(f"截断 {_trunc_note} 条（转存失败，无法取回）")
                emit({"type": "notice", "text": "🧹 上下文超限，已" + "；".join(_parts) + "。"})
            return _final, "truncate"

    # ★ 四级压缩全部失败 → 上下文**仍然超限**。这一步必须吭声（2026-09-23 修）：
    #   旧实现只返回 ("overflow") 让调用方记进 trace 就完了，**不发任何面向用户的通知**。
    #   后果：模型会把超限的输入照发出去 → API 报错 → 整个任务在中途断掉，
    #   而用户全程看不到"上下文已无法压缩"这个真正的原因（只会看到一句 API 报错）。
    #   实测复现：3 条各 16 万字符的 Read 输出 = 130016 token，压缩后纹丝不动、
    #   通知数 0。这正是项目铁律里禁止的"静默失败"。
    _final = _context_tokens(messages, overhead)
    if emit:
        emit({"type": "notice", "text":
              f"⚠️ 上下文已达 {_final} token，超过预算 {budget}，"
              f"且四级压缩（老化 / 移除 / AI 摘要 / 转存）都未能降到预算以内。"
              f"本轮仍会继续，但很可能被服务端拒绝。"
              f"建议：把任务拆小、少读整份大文件（用 Grep/Read 带范围），"
              f"或调大该模型的 context_window_ratio。"})
    return _final, "overflow"


def _keep_recent_ladder(keep_recent, messages):
    """压缩时"保留最近几条完整工具输出"的**候选阶梯**：keep → … → 1。

    为什么需要调整它：keep_recent 是用户的**偏好**，但 `evict_old_tool_outputs`
    和 `drop_old_tool_outputs` 都写了 `if len(idxs) <= keep_recent: return 0`
    ——工具消息条数本来就少（但每条极大）时，两级压缩会**双双空转**，一个 token
    都省不掉。实测：3 条各 16 万字符的 Read 输出 → 130016 token 压缩后纹丝不动。

    这里按"条数上限"生成递减阶梯，让调用方逐个试到压下去为止：
    条数少时阶梯自然短（不必试没意义的档位），条数多时从用户偏好值开始降。
    返回去重后的降序列表，且**保底包含 1**（最后一档总允许只留最近 1 条完整输出）。
    """
    idxs = [m for m in messages if m.get("role") == "tool"]
    n = len(idxs)
    if n <= 0:
        return []
    top = max(int(keep_recent or 8), 1)
    # 只生成"有实际压缩空间"的档位：档位必须 < n，否则该档一条都动不了
    ladder = [k for k in (top, max(top // 2, 4), 4, 2, 1) if 1 <= k < n]
    if not ladder:
        # n 条全在保留区内（例如 n=1）→ 仍给出 1，让"移除"级能把它换成摘要
        ladder = [1]
    # 去重保序（降序，先试最温和的档位）
    seen, out = set(), []
    for k in sorted(ladder, reverse=True):
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def _protection_ladder(active_files, messages, agent_cfg=None):
    """产出 protected_ids 的候选序列：从"全保护"逐级放开到"完全不保护"。

    ═══ 为什么必须有这一级（2026-09-23 修，端到端长任务演练实证）═══
    `protect_active_files` 的本意是好的：别把模型**正在编辑/阅读**的文件的
    工具输出压掉，否则模型会"看不到自己刚写的东西"、反复读回反而更费 token。
    但它与压缩需求之间存在**死锁**：

        活跃文件名单（active_files_max，默认 12）可能覆盖**全部**工具输出。
        此时 1/2 两级对每一条都走 `if tool_call_id in protected_ids: continue`，
        saved 恒为 0，keep_recent 阶梯从 8 试到 1 也一个 token 压不掉，
        直接落到 overflow —— 而 LLM 摘要那一级又因为 keep 判定可能被跳过。

    实测对照（8 个模块各 Read 一次，16 条 tool 消息全在活跃文件里）：
        全保护        → before=22960  after=22960  action=overflow（纹丝不动）
        只保护最近 2 个 → before=22960  after=14988  action=evict（立刻回到预算内）

    ★ 这不是实验室构造的边界情况，而是**企业长任务的常态**：任务越长，
      越容易反复在同一批文件上工作，保护名单天然覆盖全部输出。
      于是出现荒谬的结果——恰恰是那些"最该保护的长任务"，压缩全部空转。

    修法：把保护从"全有或全无"改成**随压缩压力逐级放开**。第 0 档行为与旧版
    完全一致（不会误伤普通场景），压不下去才逐步牺牲保护；且降级时会在提示里
    说明"活跃文件相关输出也被老化了"，不让模型无声失忆。
    """
    if not active_files:
        return [(None, "")]
    if not (agent_cfg or {}).get("protect_active_files", True):
        return [(None, "")]
    af = [str(f).replace("\\", "/") for f in active_files if f]
    if not af:
        return [(None, "")]

    mapping = _tool_call_files(messages)   # 只算一次，避免每档重复遍历
    if not mapping:
        return [(None, "")]

    n = len(af)
    candidates = [af]
    for k in (max(n // 3, 2), 1):
        if 0 < k < n:
            candidates.append(af[-k:])   # af 末尾是最近活跃的（见 _run_agent_inner）
    candidates.append(None)

    out, seen = [], set()
    for item in candidates:
        key = None if item is None else tuple(item)
        if key in seen:
            continue
        seen.add(key)
        if item is None:
            out.append((None, "放开保护"))
        else:
            ids = {tid for tid, f in mapping.items() if f in set(item)}
            out.append((ids, "保护最近 %d 个活跃文件" % len(item)))
    return out


def _summarize_tools(produced):
    """Last-resort fallback when even the forced summary call fails."""
    tools = [m for m in produced if m.get("role") == "tool"]
    if not tools:
        return "（已完成处理，但未生成文字回复。可以在下方继续追问了解详情。）"
    return f"（AI 执行了 {len(tools)} 项工具操作，但未能生成文字总结。可以在下方继续追问了解详情。）"


def _force_summary(messages, helper_cfg, max_tokens, mid, emit, abort_check):
    """Force one more LLM call to generate a text summary when the agent loop
    ended without producing a final text response (e.g. hit max_turns with
    only tool calls).  Passes tools=None so the model cannot call more tools."""
    msgs = list(messages)
    msgs.append({"role": "user", "content":
        "请根据你刚才完成的操作，用中文简要总结你做了什么、发现了什么结果。"
        "不要调用任何工具，直接用文字回复。"})
    cleaned = _sanitize(msgs, False)
    summary_buf = []
    try:
        # 注意：这里必须用 helper_cfg（本函数的形参）。历史上误用了外层作用域的
        # prov_cfg，本函数内并不存在该名字 → NameError 被下面的 except 静默吞掉，
        # 导致"强制总结"永远返回空串，AI 跑到轮次上限后一句话都不说。
        # providers.chat 已统一分派 anthropic / openai-compatible，不再用
        # providers.chat_anthropic（该函数在重构后被并入 chat，旧名已删除）。
        stream = providers.chat(helper_cfg, cleaned, tools=None, max_tokens=max_tokens)
        for ev in stream:
            if abort_check and abort_check():
                break
            if ev["type"] == "text":
                summary_buf.append(ev["text"])
                emit({"type": "text", "text": ev["text"]})
            elif ev["type"] == "usage":
                emit({"type": "usage", "model_id": mid, "usage": ev.get("usage", {})})
    except Exception as e:
        # 不要静默吞掉：总结失败意味着用户看不到任何结论，必须留痕便于排查
        _log(f"[强制总结] 失败: {type(e).__name__}: {e}")
    return "".join(summary_buf)


def _compress_history(old_messages, prov_cfg, max_tokens, emit, abort_check,
                      project_dir="", conv_id="", focus=""):
    """把较早的对话历史压缩成一份**信息完整**的摘要（调用 LLM）。

    ═══ 2026-09-23 重写：从"丢信息"到"保清单" ═══

    旧实现有两个致命缺陷（证据见 agent/compaction.py 的模块说明）：

      ① transcript 构建时 assistant 只取 `content[:200]`，**完全丢掉
         tool_calls 的参数**。本机真实会话实测：Write 调用的 content 长度
         为 0、arguments 长度 18141 —— 压缩器拿到的是「[AI调用工具: Write]」
         这十几个字，对"写了什么代码"一无所知。压完模型立刻失忆，
         于是重读文件、重想方案，长任务越跑越贵越乱。

      ② 提示词只说"保留关键信息"，没有定义关键信息是什么。
         长任务真正致命的是具体清单（改了哪个文件哪个函数、测试报的
         原始错误、已拍板的决策），这些一旦丢失就会做出前后矛盾的修改。

    现在的做法：
      · transcript 用 compaction.build_transcript —— 展开工具参数
      · system 提示词用 compaction.COMPACT_SYSTEM_PROMPT —— 显式列 6 类必留信息
      · 压缩前把**完整原文**归档到 data/compaction_archive/，并在摘要末尾
        附上路径。归档不可逆的压缩才有回头路可走。

    归档失败**不阻断**压缩（压不动就会爆窗口，代价更大），但会在摘要里
    注明"归档失败"—— 默默丢掉历史是最坏的结果。
    """
    transcript_text = compaction.build_transcript(old_messages)
    if not transcript_text.strip():
        return ""

    # 压缩前归档原文。label 用消息条数，便于在目录里对照规模。
    archive_note = ""
    try:
        ap = compaction.archive_transcript(
            project_dir, conv_id, old_messages,
            label="pre-compact",
            meta={"触发原因": "上下文预算接近上限"},
        )
        if ap:
            rel = compaction.relative_archive_path(project_dir, ap)
            # ★ 2026-09-23：从"可读取该文件"升级为**可执行的检索步骤**。
            #   旧文案只说了"有这个文件"，没说"怎么用它" —— 实测模型拿到路径后
            #   要么整份 Read（大归档等于没省），要么干脆忽略这段提示继续重猜。
            #   对标 Cursor 的"总结时引用聊天历史文件"（两层记忆）：
            #   摘要负责"高效压缩"，全历史文件负责"可查询备份"，
            #   但**必须把查询动作写清楚**，否则备份等于不存在。
            #   ⚠️ 这个目录在 .gitignore 的 `data/` 之下 → Grep 默认会跳过它，
            #   所以 tools/fs.py 的 _is_retrievable_rel() 里专门放行了
            #   data/compaction_archive/（否则这里给的路径搜不到，只有提示没入口）。
            archive_note = (
                "\n\n---\n"
                "【完整对话原文已归档，可随时回查】\n"
                "路径：%s\n"
                "怎么用（不要整份读，太大）：\n"
                "  1) 用 Grep 在该文件里搜关键词拿到行号"
                "（例如 Grep(pattern=\"函数名或报错片段\", path=\"%s\")）；\n"
                "  2) 再用 Read 带 offset/limit 只读那一段。\n"
                "什么时候该用：当上面摘要里的信息不够具体（缺原始报错文本、"
                "缺某个文件的改动细节、拿不准之前是否已改过某个位置）时，"
                "**先回查再动手**，不要凭印象直接改。" % (rel, rel))
        else:
            archive_note = ("\n\n---\n"
                            "（⚠️ 压缩前归档失败，被压缩的历史已无法回查 —— "
                            "若发现摘要信息不足，请重新读取相关文件确认现状。）")
    except Exception:
        archive_note = ("\n\n---\n"
                        "（⚠️ 压缩前归档失败，被压缩的历史已无法回查 —— "
                        "若发现摘要信息不足，请重新读取相关文件确认现状。）")

    prompt_msgs = [
        # 项目可在 .agentstudio/compaction.md 里补充"本项目压缩时必留什么"
        # （通用提示词只能写通常重要的，项目特有的信息类型得项目自己说）
        {"role": "system", "content": compaction.build_compact_system_prompt(project_dir)},
        {"role": "user", "content":
            # focus 来自用户手动压缩时指定的关注点（对照 Claude Code 的
            # `/compact Focus on X`）。自动压缩时为空，不影响原有行为。
            # 它只加"还要重点保住什么"，**不取消**系统提示里的 6 类必留信息：
            # 否则用户说"重点保留测试结果"就可能丢掉已改文件清单，反而更糟。
            (("【用户本次特别要求保留的重点】%s\n"
              "在上面 6 类必留信息全都保留的前提下，与上述重点相关的内容请写得更详细、"
              "更具体（保留原始文件名、函数名、命令与报错原文）。\n\n" % str(focus)[:1000])
             if str(focus or "").strip() else "")
            + "以下是需要压缩的对话历史。请按系统提示的要求输出摘要。\n\n"
            "════════ 对话历史开始 ════════\n%s\n════════ 对话历史结束 ════════"
            % transcript_text},
    ]
    summary_buf = []
    try:
        # providers.chat 已统一分派 anthropic / openai-compatible
        # max_tokens 提到 2048：旧值 1024 在"宁可具体而略长"的要求下会被
        # 中途截断，摘要断在半句比不摘要更坏。
        stream = providers.chat(prov_cfg, prompt_msgs, tools=None, max_tokens=2048, temperature=0.3)
        for ev in stream:
            if abort_check and abort_check():
                break
            if ev["type"] == "text":
                summary_buf.append(ev["text"])
            elif ev["type"] == "error":
                return ""
    except Exception:
        return ""
    out = "".join(summary_buf).strip()
    if not out:
        return ""
    return out + archive_note


def _user_message(content, images):
    if images:
        parts = []
        if content and content.strip():
            parts.append({"type": "text", "text": content})
        for im in images:
            mime = im.get("type", "image/png")
            b64 = im.get("data", "")
            parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
        return {"role": "user", "content": parts}
    return {"role": "user", "content": content or ""}


def _sanitize(messages, provider_is_vision):
    """Drop image content and custom fields when the provider cannot handle them."""
    allowed = {"role", "content", "tool_calls", "tool_call_id", "name",
               "reasoning_content", "reasoning_signature"}
    if provider_is_vision:
        msgs = [{k: v for k, v in m.items() if k in allowed} for m in messages]
    else:
        msgs = []
        for m in messages:
            c = m.get("content")
            if isinstance(c, list):
                text = " ".join(p.get("text", "") for p in c if p.get("type") == "text")
                msgs.append({k: v for k, v in m.items() if k in allowed} | {"content": text or "[用户发送了图片]"})
            else:
                msgs.append({k: v for k, v in m.items() if k in allowed})
    # Remove orphan tool messages (no matching assistant tool_calls) to avoid API 400 errors
    valid_tool_ids = set()
    for m in msgs:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            for tc in m["tool_calls"]:
                valid_tool_ids.add(tc.get("id"))
    cleaned = []
    for m in msgs:
        if m.get("role") == "tool":
            tid = m.get("tool_call_id")
            if tid not in valid_tool_ids:
                # Replace orphan tool message with a regular assistant message
                cleaned.append({"role": "assistant", "content": m.get("content", "")})
                continue
        cleaned.append(m)
    return cleaned


def _run_agent_inner(new_user, history, project_dir, config, emit,
                     permission_callback, abort_check=None, conv_id="", plan_callback=None,
                     trace=None, balance_watch=None, inject_poll=None,
                     produced_out=None, turn_id="", is_continue=False, conv_meta=None):
    """Run one conversation turn.

    new_user: {"content": str, "images": [{"type","data","name"}]}
    history:  list of stored OpenAI-format messages (no system)
    emit:     callable(event_dict)
    permission_callback: callable(tool_name, tool_input) -> bool
    conv_id:  会话ID，用于 checkpoint 和 staging 目录
    plan_callback: callable(plan_data) -> True | False | None
                   ★ 三态，别压成布尔：
                     True  = 用户批准计划；
                     False = 用户**显式**拒绝（看过计划后点了拒绝）；
                     None  = 无法确认（超时未表态 / 该通道没有审批弹窗）。
                   None 绝不可当成"用户拒绝"，否则 agent 会去索要不存在的用户反馈。
    balance_watch: callable(run_cost_cny) -> (stop: bool, message: str)
                   每轮复查余额，低于阈值时返回 stop=True 让本轮停下并提醒。
    inject_poll:  callable() -> list[str]
                   ★ 插话（追加对话）：用户在任务执行中补充的信息。
                   每个轮次边界（即将调用模型之前）调用一次，返回的文本会作为
                   **user 消息追加进 messages** —— 于是模型带着这些补充继续回答
                   原来的问题，而不是被当成一轮新对话（不打断当前执行、不重置上下文）。
                   取走即清空（由调用方负责），因此不会重复注入。
                   默认 None = 不支持插话，行为与旧版完全一致。
    Returns the list of new messages to append to history.
    """
    agent_cfg = config.get("agent", {})
    # 用户定义的生命周期 Hooks（post_edit / on_done），由 config.hooks 提供
    hooks_cfg = config.get("hooks", {}) or {}
    # ★ 2026-09-24 审核修复：恢复 todo 状态（修「任务列表只是内存变量、
    #   刷新/继续就丢」的核心缺陷）。
    #   从 history 最后一条带 todos 字段的 assistant 消息里读回主 Agent 的任务板，
    #   写到 toolmod._TODO_STORE。
    #   这样本轮一进来模型就有真实上下文，而不是从消息流里猜"上轮做了什么"。
    try:
        from .tools import task as _task_mod_for_restore
        _main_store = getattr(_task_mod_for_restore, "_TODO_STORE", None)
        if _main_store is not None:
            _main_store.clear()
            for _hm in reversed(history or []):
                if (isinstance(_hm, dict) and _hm.get("role") == "assistant"
                        and isinstance(_hm.get("todos"), list) and _hm.get("todos")):
                    for _t in _hm["todos"]:
                        if isinstance(_t, dict):
                            _main_store.append(_t)
                    break
    except Exception:
        pass
    # ★ 2026-09-26 省 token 优化 P4：max_turns 按 profile 差异化。
    #   short_task 模式下从 50 收紧到 20，防止异常循环烧钱；
    #   large_project 模式放宽到 80，长任务够用；
    #   显式配置 max_turns 始终优先。
    _prof_name, _prof = _resolve_context_profile(agent_cfg)
    _explicit_turns = agent_cfg.get("max_turns")
    if _explicit_turns is not None:
        max_turns = int(_explicit_turns)
    else:
        if _prof_name == "large_project":
            max_turns = 80
        elif _prof_name == "short_task":
            max_turns = 20
        else:
            max_turns = 50
    max_tokens = int(agent_cfg.get("max_tokens", 8192))
    perm_mode = agent_cfg.get("permission_mode", "ask")
    # ★ 上下文预算：按"当前模型窗口 × 比例"自适应（见 _resolve_context_budget）。
    #   旧实现写死 max_context_tokens 并用它当"夹到窗口内"的上界，在 1M 窗口的
    #   DeepSeek V4.1-Flash 上等于把预算锁死到 200K、白扔 80% 窗口。
    #   现在改为：窗口 × context_window_ratio(默认 0.6)，显式配置的
    #   max_context_tokens 只作为**上限**参与夹取。
    _budget = _resolve_context_budget(agent_cfg, config)
    try:
        _win = providers.get_model_context_window(None, config)
    except Exception:
        _win = 0
    _eff_ratio = _profile_effective(agent_cfg, "context_window_ratio",
                                     DEFAULT_CONTEXT_RATIO)
    _has_explicit = (agent_cfg.get("context_window_ratio") is not None
                     and agent_cfg.get("context_window_ratio") != "")
    _mode_label = _prof_name + ("+微调" if _has_explicit else "")
    _log(f"上下文预算 {_budget}（模型窗口 {_win or '未知'}，"
         f"模式 {_mode_label}，比例 {_eff_ratio}）")
    # 历史压缩阈值同样改为"按预算的百分比"：预算大时不该还在 40K 就压，
    # 那会把刚探索完、还需要的上下文摘要掉（大任务反复重读文件，更费 token）。
    # 显式配了 history_compress_threshold 就尊重它（保持向后兼容）。
    _hist_thresh_cfg = int(agent_cfg.get("history_compress_threshold", 0) or 0)
    if _hist_thresh_cfg > 0:
        threshold = _hist_thresh_cfg
    else:
        try:
            _hr = float(agent_cfg.get("history_compress_ratio") or 0.80)
        except Exception:
            _hr = 0.80
        threshold = max(int(_budget * min(max(_hr, 0.3), 0.95)), 8000)
    # 单条工具输出进上下文的字符上限（超出则头尾保留、中间折叠）。
    # 旧默认 6000 对"读一个大文件/跑一次测试"太小 —— 内容被折叠后模型只能
    # 缩小范围重读，反而多烧几轮。这里按预算放大：预算越大，单条能塞的越多。
    tool_out_max = int(agent_cfg.get("tool_output_max_chars", 0) or 0)
    if tool_out_max <= 0:
        # 预算 200K 时约 16000 字符，预算 600K 时约 30000 字符，上限 30000。
        # 为什么封顶 30K：单条输出不该吞掉超过 ~2.5% 的预算，否则一次 Read
        # 大文件就把后面的探索空间挤没了（宁可让模型缩小范围重读）。
        tool_out_max = max(4000, min(int(_budget / 20), 30000))
    # helper_cfg 在下方 prov_cfg/mid 确定后再选（见 token accounting id 之后）

    # 本轮任务的 token 累计（用于结束后告诉用户"这一条烧了多少"）
    turn_usage = {"prompt": 0, "completion": 0, "cache_hit": 0}
    # 本轮被 AI 修改过的文件（用于结束时的自动代码审查）
    _turn_edited_files = set()
    # ── 本轮跑过测试吗（2026-09-23）──
    #   用于结束时提醒"改了源码但从没验证过"。注意 **exec_cmd 自己跑的测试
    #   不算**：那种跑法不会被识别成测试，也就无法据此判定结论可靠。
    #   只认 RunTests —— 它的返回里明确写着结果是失败还是通过，口径统一。
    _tests_ran = False
    # ── 本轮写完后 lint 没过、已向用户许诺"AI 将尝试自动修复"的文件 ──
    #   ★ 为什么必须记下来（2026-09-19 修的真实缺陷）：
    #   以前 emit 完那句"⚠️ xx 检测到 N 个语法错误，AI 将尝试自动修复"就**没有下文**了——
    #   全文 _lint_file 只在写完时调用一次，之后再无任何复检，也不存在
    #   "修复成功/仍然失败"的回报文案。等于向用户开了一张空头支票：
    #   模型修没修、有没有把错误改得更多，用户全程无从知晓。
    #   现在记下这些文件，任务结束前统一复检并如实回报。
    #   值为"最后一次看到的错误条数"，用于区分"变好了"和"变更糟了"。
    _lint_pending = {}
    # ── 本轮所有面向用户的 notice 正文（按发出顺序）──
    #   ★ 为什么要在后端留存一份（2026-09-19 修的真实缺陷）：
    #   以前 notice 只作为 SSE 事件发给前端、由前端塞进 m._notices 数组，
    #   而那个数组**从不落盘**（实测会话文件 187 条 assistant 消息，含
    #   _notices 字段的 = 0 条）。后果是：自动代码审查报告、lint 警告、
    #   限流提示……**刷新页面就全没了**，回头再打开这个对话查不到任何痕迹。
    #   用户原话："我要的是你要把审查结果也告诉我啊，不然我怎么知道什么情况呢"
    #   —— 只在"当时"闪一下不算告诉。这里收一份，随会话一起落盘。
    _turn_notices = []
    # ★ 把 emit 包一层：所有 notice 都留一份到 _turn_notices。
    #   为什么在**入口**包而不是在每个 emit 点手动记：
    #   本项目 notice 的发出点有几十处（限流/成本/审查/lint/计划/余额…），
    #   逐个去加既容易漏、又会随着将来新增而悄悄失效。
    #   包一次，天然覆盖全部（含子模块通过 emit 参数发出来的那些）。
    _emit_raw = emit

    def emit(ev, _raw=_emit_raw, _sink=_turn_notices):  # noqa: F811
        try:
            if isinstance(ev, dict) and ev.get("type") == "notice":
                _t = str(ev.get("text") or "").strip()
                if _t:
                    _sink.append(_t)
        except Exception:
            pass
        return _raw(ev)
    # 本轮"活跃"文件（编辑过 + 最近读过），按最近使用排序。
    # 上下文压缩时优先保护它们的工具输出，避免模型看不到自己刚写的代码。
    _active_files = []
    # ── 单次任务成本熔断（单位：人民币）──
    # max_turns 只限制轮数、不限制钱。模型一旦陷入反复重试的死循环，200 轮
    # 足够烧掉几十块，而用户全程无感知——现存的 balance_threshold 是"事前"
    # 拦截（余额低就不让发），既挡不住单次失控，还依赖模型支持查余额。
    # 这里按金额设上限：到 80% 先提示并让模型自己收尾，到 100% 才真正停，
    # 避免硬掐断导致任务半途而废、用户不知道做到哪一步。
    # 0 或留空 = 不限制（保持旧行为）。
    _cost_cap_cny = float(agent_cfg.get("max_cost_per_run") or 0)
    # 可变上限：用户点「继续执行」时临时翻倍（硬停会让大任务半途而废，用户只能
    # 反复手动发「继续」，而大上下文任务几轮就又会触顶，体验很差）。
    _cost_cap_effective = _cost_cap_cny
    # 触顶处理：ask=弹窗问用户是否继续（默认）/ stop=直接停止（旧行为）
    _cost_cap_action = str(agent_cfg.get("cost_cap_action") or "ask").strip().lower()
    _run_cost_cny = 0.0
    _cost_warned = False

    # ── 长任务不中断模式 ──
    # 用户常跑长任务，希望像专业 agent 一样一气呵成跑完，不被截断 / 弹窗打断。
    # 开启后：① 回答撞 max_tokens 被截断 → 自动续写（模拟点"继续"），有上限防失控；
    # ② 轮次到顶 → 自动续轮（上限 max_turns_hard），不硬停；
    # ③ 成本到上限 → 自动翻倍续跑（同无人值守），仅发通知保持透明。
    # 三处都有硬上限，不会无限烧钱 / 死循环（死循环另有重复调用熔断 + 空谈检测兜底）。
    long_task_mode = _cfg_bool(agent_cfg.get("long_task_mode"), True)
    max_auto_continue = int(agent_cfg.get("max_auto_continue", 12) or 12)
    max_turns_hard = int(agent_cfg.get("max_turns_hard", 300) or 300)
    # ★ 2026-09-24 完美项目修 Bug #4：auto_continue_count 从 conv 持久层读
    #   跨 turn 累计。conv_meta 是 routes_chat 传入的 dict 引用（指向 conv），
    #   本轮累加的最终值会原地写回 dict，调用方收尾前 save_conversation 落盘。
    #   不传 conv_meta 走旧行为（每次 turn 重置）—— 保持向后兼容。
    if conv_meta is not None:
        auto_continue_count = int(conv_meta.get("auto_continue_count", 0) or 0)
    else:
        auto_continue_count = 0

    # ── 余额实时监控（回调由 server.py 注入）──
    # 签名 balance_watch(run_cost_cny) -> (stop: bool, message: str)
    # 由 server.py 负责：取当前主模型、查（带缓存的）余额、和阈值比较、去重。
    # loop 层不直接查余额，保持"agent 循环不依赖 billing/网络"的分层。
    _balance_watch = balance_watch

    def _touch_file(p):
        """记录一个活跃文件，维持"最近使用"顺序并限制数量。"""
        if not p:
            return
        rp = str(p).replace("\\", "/")
        if rp in _active_files:
            _active_files.remove(rp)
        _active_files.append(rp)
        # 只保留最近若干个，否则保护范围越来越大等于没保护
        cap = int(agent_cfg.get("active_files_max", 12) or 12)
        while len(_active_files) > cap:
            _active_files.pop(0)

    def _stash_notices(produced):
        """把本轮收集的 notice 正文挂到**最后一条 assistant 消息**上，随会话落盘。

        ★ 为什么要这么做（2026-09-19 修的真实缺陷）：
          前端收到 notice 只塞进内存里的 m._notices，从不落盘 —— 实测会话文件
          187 条 assistant 消息，含 _notices 的 **0 条**。于是自动代码审查报告、
          lint 警告、限流提示……**刷新即消失**，事后完全查不到。
          用户原话："我要的是你要把审查结果也告诉我啊，不然我怎么知道什么情况呢"

        挂最后一条 assistant 是因为：前端渲染时本来就按消息渲染气泡，
          挂在承载本轮结论的那条上，重新打开对话就能连结论带提示一起看到。
          没有任何 notice 时**不写字段**（避免给所有历史消息加噪音）。
        ★ 2026-09-24 审核修复：同时挂 todo 状态（修"任务列表只是内存变量、
          刷新/继续就丢"的核心缺陷）。两个 stash 是同一类问题的两面，
          共享最后一条 assistant 的"承载位"。
        """
        try:
            if not _turn_notices:
                _did_notice = False
            else:
                _did_notice = True
                for m in reversed(produced or []):
                    if isinstance(m, dict) and m.get("role") == "assistant":
                        # 去重：同一句重复发（如多轮都撞成本上限）只留一份
                        seen, uniq = set(), []
                        for t in _turn_notices:
                            if t not in seen:
                                seen.add(t)
                                uniq.append(t)
                        m["notices"] = uniq
                        break
            # ★ todo 落盘（与 notices 独立判定：有 todo 就挂，跟有没有 notice 无关）
            try:
                from .tools import task as _task_mod_for_stash
                snap_getter = getattr(_task_mod_for_stash, "get_last_todo_snapshot", None)
                if snap_getter:
                    snap = snap_getter()
                    if snap and snap.get("todos"):
                        for m in reversed(produced or []):
                            if isinstance(m, dict) and m.get("role") == "assistant":
                                if not m.get("todos"):
                                    m["todos"] = snap["todos"]
                                break
            except Exception as e:
                _log(f"[todo 落盘] 失败（不影响主流程）: {e}")
            if not _did_notice:
                return produced
        except Exception as e:
            _log(f"[notice 落盘] 失败（不影响主流程）: {e}")
        return produced

    def _emit_done(text):
        """统一收口：先报本轮用量，再发 done，保证每条回复都能看到成本。"""
        if turn_usage["prompt"] or turn_usage["completion"]:
            # 带上权威人民币成本（与成本上限提示、trace 同源，避免气泡显示 $ 而其他地方显示 ¥ 造成"虚高"错觉）
            # 缓存命中数一并下发：前端可显示命中率——Agent 每轮重发前缀，命中率就是省钱率。
            emit({"type": "turn_usage", "model_id": mid,
                  "prompt_tokens": turn_usage["prompt"],
                  "completion_tokens": turn_usage["completion"],
                  "cache_hit_tokens": turn_usage.get("cache_hit", 0),
                  "cost_cny": round(_run_cost_cny, 4)})
        emit({"type": "done", "text": text})
        # 任务正常结束时跑用户 on_done hooks（如跑测试）
        _run_hooks(hooks_cfg.get("on_done"), project_dir, emit, {})

    def _auto_code_review():
        """任务结束时自动对本轮修改过的文件做一次快速审查（走廉价模型）。

        对标 Cursor BugBot：问题直接作为 notice 展示给用户，不依赖 AI
        自己想起来调 CodeReview。**失败不再静默**——审查没跑成、
        尤其是被限流时，用户必须知道，否则他只会看到"怎么没审查结果"。
        审查本身仍是增值项，不阻塞主流程。
        """
        files = [f for f in _turn_edited_files if f]
        if not files:
            return
        review_cfg = dict(config)
        # 审查走便宜模型（cheap_model 配置），别烧主模型
        _cheap_cfg, _cheap_label = _pick_cheap_model_cfg(config, prov_cfg)
        review_cfg["main"] = _cheap_cfg
        _log(f"[自动审查] 使用便宜模型: {_cheap_label}")
        report_parts = []
        failed = 0
        rate_limited = 0
        failed_files = []
        for f in files[:5]:  # 一次最多审 5 个文件，避免审查本身变成长任务
            try:
                out, _ = toolmod.execute("CodeReview", {
                    "scope": "file", "file": f, "depth": "quick",
                }, {"project_dir": project_dir, "config": review_cfg, "emit": emit})
                # 只接受以「审查完成」开头的真实报告；失败/未生成结果一律不当报告展示，
                # 否则会像之前那样把"审查失败：未生成结果"当成审查结论呈现给用户。
                if out and out.startswith("[CodeReview] 审查完成"):
                    report_parts.append(out)
                elif out and out.startswith("[CodeReview]"):
                    failed += 1
                    failed_files.append(f)
                    if "限流" in out or "429" in out:
                        rate_limited += 1
                    _log(f"[自动审查] {f} 未产出报告: {out[:160]}")
            except Exception as e:
                failed += 1
                failed_files.append(f)
                _log(f"[自动审查] {f} 失败: {e}")
        if report_parts:
            joined = "\n\n".join(report_parts)
            if len(joined) > 3000:
                joined = joined[:3000] + "\n…（审查报告过长已截断）"
            emit({"type": "notice", "text": "🔍 自动代码审查完成：\n" + joined})
            _log(f"[自动审查] 已输出 {len(report_parts)} 个文件的审查结果")
        # ★ 失败也要说清，且区分"限流"和"真失败"——
        #   之前只在全部失败时提示一句含糊的"未返回有效报告"，
        #   部分失败（如 4 个文件里 2 个被 429）完全无声，用户无从知晓。
        if failed:
            _names = "、".join(os.path.basename(x) for x in failed_files[:3])
            if len(failed_files) > 3:
                _names += f" 等 {len(failed_files)} 个文件"
            if rate_limited:
                emit({"type": "notice", "text":
                      f"⏳ 自动代码审查有 {failed} 个文件被服务商限流（HTTP 429），未能完成：{_names}。\n"
                      f"这是请求过于频繁导致的临时限制，不是代码有问题。"
                      f"稍后可以重新手动审查，或在设置里降低自动审查频率。"})
            else:
                emit({"type": "notice", "text":
                      f"🔍 自动代码审查有 {failed} 个文件未产出报告：{_names}。"
                      f"（不影响主任务；可稍后手动重跑审查）"})
            _log(f"[自动审查] {failed} 个未产出（其中限流 {rate_limited} 个）")

    def _verify_lint_fix():
        """复检那些"许诺过会自动修复"的文件，如实回报结果。

        ★ 这是在补一个真实缺陷（2026-09-19）：以前写完文件发现语法错误时，
          只 emit 一句"AI 将尝试自动修复"就没了下文 —— 不再复检、也不回报，
          用户根本不知道到底修好没有。这里在任务结束前把账结清，分四种情况：
            · 已修好           → ✅ 明确说"已修复"
            · 还有错（变少/没变）→ ❌ 如实说"仍未修复"，附剩余错误
            · 错得更多          → ⚠️ 明确指出"修复过程引入了新错误"（最需要警惕）
            · 文件已不存在      → 跳过（可能被模型改名/删了）
          只回报，不擅自改代码 —— 修不修是模型的判断，瞒不瞒是我们的选择。
        """
        if not _lint_pending:
            return
        fixed, still, worse, gone = [], [], [], []
        for rel, before_n in _lint_pending.items():
            fp = os.path.join(project_dir, rel)
            if not os.path.isfile(fp):
                gone.append(rel)
                continue
            try:
                errs = _lint_file(fp)
            except Exception as e:
                _log(f"[lint 复检] {rel} 检查异常: {e}")
                continue
            n = len(errs)
            if n == 0:
                fixed.append(rel)
            elif n > before_n:
                worse.append((rel, before_n, n, errs))
            else:
                still.append((rel, n, errs))

        if fixed:
            emit({"type": "notice", "text":
                  f"✅ 语法错误已修复：{'、'.join(fixed)}"})
        if still:
            parts = []
            for rel, n, errs in still:
                msg = (errs[0].get("message") or "").strip().splitlines()[0][:160]
                parts.append(f"{rel}（仍有 {n} 个）{msg}")
            emit({"type": "notice", "text":
                  "❌ 以下文件仍有语法错误，自动修复**未成功**：\n  " + "\n  ".join(parts)
                  + "\n建议：把上面的报错原文发给 AI，或手动检查这些文件。"})
        if worse:
            parts = []
            for rel, before_n, n, errs in worse:
                msg = (errs[0].get("message") or "").strip().splitlines()[0][:160]
                parts.append(f"{rel}（{before_n} → {n} 个）{msg}")
            emit({"type": "notice", "text":
                  "⚠️ 自动修复过程中**引入了新的语法错误**：\n  " + "\n  ".join(parts)
                  + "\n这些文件比修复前更糟，建议用右侧 Diff 面板核对，或回退改动。"})
        if gone:
            _log(f"[lint 复检] 文件已不存在，跳过：{gone}")
        _log(f"[lint 复检] 修复={len(fixed)} 仍有={len(still)} 变糟={len(worse)} 消失={len(gone)}")

    def _verify_tests_ran():
        """本轮改了源码却从没跑过一次测试时，如实说清"结论未经验证"。

        ★ 补的是长项目里最隐蔽的一类问题（2026-09-23）：agent 改完代码直接
          宣布"完成"，用户以为验证过了。语法没问题**不等于**逻辑正确 ——
          lint 只能证明能解析，证明不了行为没坏。

        刻意**不自动跑**（不做"无授权副作用"）：测试可能很慢、可能有副作用、
          可能本来就在红。这里只把事实摆出来，跑不跑由模型/用户决定。
        与项目既有的"出错必须吭声"一致：不假装做了没做的事。
        """
        nonlocal _tests_ran
        try:
            if _tests_ran or not _turn_edited_files:
                return
            # 只有真源码才算：只看文档/配置的改动不该催测试
            code_exts = (".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
                         ".java", ".go", ".rs", ".rb", ".php", ".cs", ".c",
                         ".cc", ".cpp", ".h", ".hpp", ".kt", ".swift", ".scala",
                         ".vue", ".svelte", ".sql", ".sh")
            src = sorted(f for f in _turn_edited_files
                         if f and str(f).lower().endswith(code_exts))
            if not src:
                return
            shown = "、".join(src[:8])
            more = f" 等 {len(src)} 个" if len(src) > 8 else ""
            emit({"type": "notice", "text":
                  f"⚠️ 本轮修改了源码（{shown}{more}），但**从未运行过测试**。\n"
                  "上面的结论按语法检查通过来算，行为正确性未经验证。"
                  "如果项目有测试，建议调用 RunTests 跑一遍再下结论。"})
        except Exception as e:
            _log(f"[测试复检] 检查失败（不影响主流程）: {e}")

    # 初始化 checkpoint 和 staging 管理器（失败则跳过，不影响主流程）
    cp_mgr = None
    staging_mgr = None
    if conv_id:
        try:
            cp_mgr = CheckpointManager(project_dir, conv_id)
        except Exception:
            cp_mgr = None
        try:
            staging_mgr = StagingManager(project_dir, conv_id)
        except Exception:
            staging_mgr = None

    has_images = bool(new_user.get("images"))
    vision_key = (config.get("vision") or {}).get("api_key")
    use_vision_provider = bool(has_images and vision_key)
    if use_vision_provider:
        prov_cfg = config["vision"]
    else:
        prov_cfg = config["main"]

    # ── Model routing: pick a "planning" model for complex tasks ──
    # If config has a "planning" provider, use it for the first turn when the
    # user's message suggests a complex multi-step task (architecture, refactor,
    # new feature, etc.). Fall back to main model.
    planning_cfg = config.get("planning")
    user_text_lower = (new_user.get("content") or "").lower()
    _COMPLEX_SIGNALS = (
        "重构", "refactor", "新功能", "new feature", "架构", "architect",
        "重新设计", "redesign", "全面", "overhaul", "实现", "implement",
        "plan", "计划", "方案", "multiple files", "多文件",
    )
    is_complex = any(sig in user_text_lower for sig in _COMPLEX_SIGNALS)
    if planning_cfg and is_complex and not has_images:
        # Use planning model for the first turn, then switch to main for execution
        prov_cfg = planning_cfg

    # whether the chosen provider actually receives the image content:
    # - the dedicated vision provider (Qwen-VL), or
    # - Claude, which reads images natively
    images_to_model = bool(
        has_images
        and (use_vision_provider or (prov_cfg or {}).get("provider") == "anthropic")
    )

    # token accounting id
    if use_vision_provider:
        mid = "vision"
    elif prov_cfg is planning_cfg:
        mid = planning_cfg.get("id") or "planning"
    else:
        mid = (config.get("main") or {}).get("id") or "main"
    # DSH trace: the harness records which model actually drove this run
    if trace:
        trace.model_id = mid

    # 压缩/总结用的廉价模型（必须在 prov_cfg/mid 确定之后再选，
    # 否则 UnboundLocalError——这条修复来自 03:02 的线上事故）
    helper_cfg = _pick_helper_cfg(config, prov_cfg)

    # ★ 2026-09-23 省 token 优化 #5（阶梯式多档压缩 · 模型档位）：
    #   压缩/老化的 LLM 摘要调用可以路由到更便宜的模型，进一步压低压缩本身的成本。
    #   由 config.agent.compact_model 控制，缺省为空 = 沿用 helper_cfg（零影响）。
    #   只有配置了且模型真实存在时才切换，否则回退 helper_cfg。
    compact_cfg = helper_cfg
    _compact_id = str((agent_cfg or {}).get("compact_model") or "")
    if _compact_id:
        for m in (config.get("models") or []):
            if str(m.get("id")) == _compact_id or str(m.get("name")) == _compact_id:
                if (m.get("api_key") and m.get("base_url")):
                    compact_cfg = m
                break

    # ★ Handoff 交接注入（2026-09-23，对标 Claude Code 的 plan/memory 重注入）：
    #   只有新会话第一轮（history 基本为空）才注入上一个会话的自动交接；
    #   第 2 轮起交接内容已在对话上下文里，重复注入既费 token 又误导模型。
    #   这个标志同时传给 get_session_overhead，保证"预算判据的 system 开销"
    #   与"模型真正看到的 system"同口径（项目铁律：口径必须一致）。
    _inject_handoff = len(history or []) <= 1
    # 冷建索引进度流式化（2026-09-24）：Django 7091 文件冷建 8.7 分钟，期间用户
    # 只看到"任务下发中"，误以为卡死（真实用户反馈过"是不是卡了"）。
    # 直接调 build() + progress_cb：walk→读取→分词→向量化四阶段实时推 SSE。
    _idx_was_missing = False
    try:
        from . import codeindex as _ci
        _idx = _ci.get_index(project_dir, config=config)
        _idx_was_missing = not _idx._built
        if _idx_was_missing:
            emit({"type": "notice",
                  "text": "⏳ 首次在此项目运行：正在构建代码索引（大项目可能需要几分钟，"
                      "期间没有其他输出属正常现象）…"})
            def _index_progress(msg):
                try:
                    emit({"type": "notice", "text": "  📊 " + msg})
                except Exception:
                    pass
            _idx.build(progress_cb=_index_progress)
            emit({"type": "notice", "text": "✅ 代码索引构建完成，继续任务。"})
    except Exception:
        _idx_was_missing = False
    system = {"role": "system",
              "content": _get_system_prompt(project_dir, config, conv_id,
                                           _inject_handoff)}
    user_msg = _user_message(new_user.get("content", ""), new_user.get("images"))

    # ── Auto-Context: automatically retrieve relevant code from the codebase ──
    # Inject top-k relevant code snippets into the user message so the agent
    # doesn't have to manually search first. Skips for very short / non-code queries.
    auto_context = agent_cfg.get("auto_context", True)
    # auto_top_k：显式配置 > profile 预设 > 默认
    auto_top_k = int(_profile_effective(agent_cfg, "auto_context_top_k", 3) or 3)
    # ★ 2026-09-26 省 token 优化 P2：动态 auto-context。
    #   历史已经很长时，少注入点代码片段，省下来的空间留给对话。
    #   规则：历史 <30% 预算 → 原值；30~60% → 折半（最少1）；>60% → 关掉。
    if auto_context and history:
        hist_tokens = _messages_tokens(history)
        if _budget > 0:
            _hist_ratio = hist_tokens / _budget
            if _hist_ratio > 0.6:
                auto_top_k = 0  # 历史太长，关掉 auto_context
            elif _hist_ratio > 0.3:
                auto_top_k = max(1, auto_top_k // 2)
    user_text = new_user.get("content", "") or ""
    if (auto_context
            and auto_top_k > 0
            and not has_images
            and len(user_text.strip()) >= 10
            and not user_text.strip().startswith('/')):
        # Heuristic: skip if it's clearly not a code-related request
        _skip_patterns = (
            "你好", "hello", "hi ", "hi,", "谢谢", "thank",
            "再见", "bye", "好的", "ok", "明白",
        )
        lower_text = user_text.lower().strip()
        is_skip = any(lower_text.startswith(p) for p in _skip_patterns)
        if not is_skip:
            try:
                from .codeindex import search_codebase
                # 传入 config，自动上下文也能用上语义向量（可用时）
                results = search_codebase(project_dir, user_text, top_k=auto_top_k,
                                          config=config)
                if results:
                    # Format auto-context snippets
                    ctx_parts = ["\n\n" + _AUTO_CTX_MARK]
                    for i, r in enumerate(results):
                        preview = r.get('preview', '')
                        if len(preview) > 600:
                            preview = preview[:600] + '...'
                        ctx_parts.append(
                            f"\n[{i+1}] {r['path']}:{r['start_line']} "
                            f"(相关度 {r['score']:.2f})\n{preview}"
                        )
                    ctx_parts.append("\n═══ 以上为自动检索结果 ═══\n")
                    auto_ctx = "\n".join(ctx_parts)
                    # ★ 打上可老化标记（2026-09-23）。
                    #   这段注入是**粘在 user 消息上**的，而 evict_old_tool_outputs
                    #   只处理 role=="tool" —— 于是这 1300 token 会跟着整个会话
                    #   一路重发到结束，永远无法回收。实测 top_k=8 × 600 字符
                    #   ≈ 1300 token/轮；一轮 20 次模型调用就是 2.6 万 token 白烧。
                    #   标记的作用：让 enforce_context_budget 在后续轮次能把它
                    #   换成一行占位符（首轮必须完整保留 —— 那正是它有用的时候）。
                    # Inject into user message content
                    if isinstance(user_msg.get("content"), list):
                        # Multi-modal: find the text part and append
                        for part in user_msg["content"]:
                            if part.get("type") == "text":
                                part["text"] = part["text"] + auto_ctx
                                break
                    else:
                        user_msg = {
                            "role": "user",
                            "content": user_msg["content"] + auto_ctx,
                            "auto_ctx": True,   # ← 可老化标记
                        }
                    emit({"type": "notice", "text": f"🔍 自动检索到 {len(results)} 段相关代码，已注入上下文（后续轮次会自动精简）"})
            except Exception:
                pass  # Auto-context failure should never block the main flow

    # ── 工具 schema / 每轮固定开销（2026-09-30 从下方 history 块**之后**上移到此）──
    #   上移原因：紧随其后的 history 压缩块用 _hist_cap 夹"历史能占多少预算"，
    #   而 _hist_cap 依赖 _overhead（= 预算 - 固定开销）。原先 _overhead 在本段
    #   之后才赋值 → 上面读它必然 UnboundLocalError，又被 except Exception 吞成
    #   _hist_cap=0，于是这个 clamp 从来没生效过。移到这里后口径不变、顺序正确。
    # Compute full tool list: built-in + MCP tools (for gate checking, suggestions)
    all_tool_schemas = toolmod.get_all_tool_schemas(project_dir, config)

    # ★ 2026-09-26 省 token 优化 P1：工具懒加载（Lazy Tool Loading）。
    #   初始只发 core 级工具（~9 个，~1800 tokens），按需加载其他工具。
    #   比全量发 24+ 个工具（~4700 tokens）省 ~60% 工具 schema 开销。
    #   active_tool_schemas：当前发给模型的工具 schema 列表（动态增长）
    #   _loaded_tool_names：已加载的工具名集合（用于去重）
    active_tool_schemas = toolmod.get_core_tool_schemas(project_dir, config)
    _loaded_tool_names = set()
    for _t in active_tool_schemas:
        _fn = _t.get("function", {})
        _nm = _fn.get("name", "")
        if _nm:
            _loaded_tool_names.add(_nm)
    _deferred_count = len(all_tool_schemas) - len(active_tool_schemas)

    # 每次请求都要重发的固定开销（system prompt + 工具 schema）。
    # 预算判定与前端进度条都按"含这份开销"的口径算，否则新会话看起来才用
    # 30%，模型侧其实已经吃掉一大截，压缩永远来不及触发。
    # 注：用 active_tool_schemas 算（初始更准），加载更多工具后开销会增长一点，
    # 但相对于整个预算（110K+）影响很小。
    _overhead = get_session_overhead(project_dir, config, active_tool_schemas,
                                     inject_handoff=_inject_handoff)
    _log(f"上下文固定开销（system prompt + {len(active_tool_schemas)} 个核心工具 schema + {_deferred_count} 个按需）≈ {_overhead} token")

    # history cap to bound memory / context — LLM summarization replaces crude truncation
    # ★ 阈值 threshold 已按"本轮预算的百分比"算（见上方 _budget 解析），
    #   而不是写死的 20000 —— 否则大窗口模型上刚探索完就被摘要，白烧 token。
    #   这里额外按**历史在预算中真正能占的份额**夹一次：历史不该吃掉全部预算，
    #   还要给 system/工具/本轮新输出留位置。
    hist = list(history)
    try:
        _hist_cap = int(max(_budget - _overhead, _budget * 0.35))
    except Exception:
        _hist_cap = 0
    _hist_thresh_eff = threshold if _hist_cap <= 0 else min(threshold, _hist_cap)
    # ★ 判据必须和模型"真正看到的东西"同口径（2026-09-23 修）：
    #   旧实现是 _est_tokens(" ".join(m["content"]))，**完全漏掉 tool_calls**。
    #   而 assistant 消息的 content 常常只有"好的"两个字，真正的编辑内容全在
    #   tool_calls[].function.arguments 里 —— 实测 40 轮编辑类调用：
    #   判据只算出 90 token，模型那边实际是 24680 token（差 274 倍）。
    #   后果：历史明明早该压缩却永远不触发，一路膨胀到模型窗口上限才报错，
    #   中间还白烧大量输入 token（输入按量计费，这部分钱是纯浪费）。
    #   改用 _messages_tokens —— 它本来就带 tool_calls 口径，且是 _context_tokens
    #   的同一来源，避免"两套口径打架"。
    _hist_tokens = _messages_tokens(hist)
    if _hist_tokens > _hist_thresh_eff and len(hist) > 8:
        # Split: summarize older messages, keep recent in full
        keep_count = min(10, len(hist))
        old_msgs = hist[:-keep_count]
        recent = hist[-keep_count:]
        summary = _compress_history(old_msgs, compact_cfg, max_tokens, emit, abort_check,
                                    project_dir=project_dir, conv_id=conv_id)
        if summary:
            # ★ 在摘要头部加一句"你刚被压缩过，先核对再动手"。
            #   调研依据（Claude Code 已知问题）：auto-compact 命中后
            #   "Claude loses the thread of what it was doing" —— 模型失忆后
            #   最容易做出与先前不一致的修改（重复改、改错文件、推翻已定方案）。
            #   摘要本身的措辞要求是"别丢信息"，但模型并不知道自己失忆了；
            #   明确告知能让它先读文件确认现状，而不是凭残留印象直接动手。
            _head = ("[对话历史摘要]"
                     "\n（注意：你这轮开始前的对话历史已被压缩为下面的摘要，"
                     "更早的细节你**看不到**了 —— 档案路径见摘要末尾。"
                     "继续工作前，如果接下来的动作依赖某个具体文件的当前内容或某个函数的现有实现，"
                     "**先读一遍再改**，不要凭印象动手。）\n")
            # ★ 压缩后重读（2026-09-23，对标 Claude Code 已验证机制）：
            #   摘要管"叙事"，文件重读管"精确事实"。从被压缩掉的历史里提取最近
            #   读/编辑过的文件，把当前内容重新注入 —— 压缩从纯有损变成两层补偿。
            #   只取被压缩部分（old_msgs）：最近 keep_count 条模型仍完整可见，
            #   重读它们是纯浪费。旁路逻辑，失败不阻断压缩主流程。
            try:
                _reread = session_state.build_reread_block(project_dir, old_msgs)
            except Exception:
                _reread = ""
            if _reread:
                emit({"type": "notice",
                      "text": "📖 已自动重读压缩前最近编辑的文件，防压缩失忆（详见摘要上方注入内容）"})
            hist = [{"role": "system", "content": _head + (_reread + "\n\n" if _reread else "") + summary}] + recent
            emit({"type": "notice", "text": f"（较早的 {len(old_msgs)} 条对话已自动压缩为摘要，保留最近 {keep_count} 条）"})
        else:
            hist = recent
            emit({"type": "notice", "text": f"（对话历史过长，仅保留最近 {keep_count} 条）"})

    messages = [system] + hist + [user_msg]

    # ★ produced_out（2026-09-19 根治）：调用方可传入容器实时共享产出列表。
    #   之前 produced 是纯局部变量，run_agent 一旦抛异常（工具 bug 等），已跑
    #   几十轮的产出在 server 侧全部拿不到、整段丢失（"说了但没留下"的最重变种）。
    #   传入容器后异常时调用方仍能拿到已产出的全部消息。默认 None 行为不变。
    produced = produced_out if produced_out is not None else []
    produced.append(user_msg)
    full_text = []

    # ★ 2026-09-30：工具 schema 构建 + 每轮固定开销估算（_overhead）已**上移**
    #   到上面 "工具 schema / 固定开销" 段。原因：history 压缩块里的 _hist_cap
    #   要用 _overhead 算"历史能占多少预算"，而 _overhead 原先在这里才赋值 →
    #   上面读它必然 UnboundLocalError，还被 except 吞成 _hist_cap=0，
    #   导致那个 clamp 从来没生效过（静默失效，不报错但也没作用）。
    _log(f"开始 agent 循环，max_turns={max_turns}, max_tokens={max_tokens}, 核心工具={len(active_tool_schemas)}，按需工具={_deferred_count}")

    warned_deadline = False
    # ★ 重复调用熔断状态：连续相同 (工具名+参数) 签名计数
    rep_sig, rep_count = None, 0
    # ★ 近似重复软熔断状态（第 1.5 道防线）：抓"参数微变"的 churn。
    #   精确熔断的签名是全参数 json.dumps，模型只要每次把 offset 挪一点就绕过去了
    #   （实测：Read offset=1/50/80/120 四次，精确计数最多只到 1 → 一次都不触发）。
    #   本防线把签名降维成"工具家族 + 主目标"，抹掉分页类噪声，连续 5 次提醒、8 次截断。
    _churn = churn_guard.ChurnGuard()
    # ★ 后台预压缩器（2026-09-24，对标 WorkBuddy 异步后台压缩）：
    #   上下文达 75% 预算时后台启动 LLM 摘要，撞到 100% 时直接复用结果。
    _bg_compactor = BackgroundCompactor()
    _pre_compress_ratio = float(agent_cfg.get("pre_compress_ratio") or 0.75)
    turn = 0
    # ── 长任务进度可见性状态（2026-09-19 用户"怎么不执行"反馈）──
    # 模型连跑 100+ 轮工具却从不调 TaskUpdate 时，任务面板 0/9 纹丝不动，
    # 用户会误以为"它没在执行"。这里记录最近工具动作，供轮次边界提醒用。
    _last_tool_action = ""
    _todo_nudge_count = 0
    # ★ 收尾拦截：模型说"做完了"但任务列表还有未完成时，先给它一次自纠机会
    #   （2026-09-25 主人"保证执行完所有任务才能停止"）。只给一次——
    #   否则模型若反复空转就会卡在这里出不来。第二次要停就放行，但通知用户。
    _todo_wrapup_nudged = False
    # ★★ 2026-09-30 修（主人截图 ❌ UnboundLocalError: cannot access local variable
    #   't_tool'）：`t_tool` 是每个工具调用的起始时刻，原来只在**正常执行路径**
    #   （`emit(running)` 之后）赋值，但 LoadTool 的快速路径在那之前就
    #   `time.time() - t_tool` 算耗时并 `continue` —— **只要模型调一次 LoadTool
    #   就必崩**，整轮直接以 "worker 异常结束" 收场（前端只看到工具卡片 + 红叉，
    #   既没有总结也没有可用错误信息）。
    #   在**循环外**初始化成 0：任何在赋值前就走到计时分支的路径都退化成
    #   "耗时≈0"，而不是把整轮打崩。同类"分支早于赋值"的坑见 MEMORY 里的
    #   "标志位必须在 while 循环外初始化"那条。
    t_tool = 0.0

    while turn < max_turns:
        turn += 1
        # ★ 2026-09-24 审核修复：续写/手动继续时，把上轮的 todo 状态作为 user 消息
        #   注入 messages 流。只在第一轮注入（否则每次循环都加一遍会污染上下文）。
        #   修「长任务自动续写时 todo 状态不传模型」与「is_continue 把消息压成
        #   "请继续"」两个 bug 的合流点 —— todo 上下文是模型接续动作的真正依据。
        if turn == 1 and is_continue:
            try:
                from .tools import task as _task_mod_for_continue
                _injector = getattr(_task_mod_for_continue, "inject_todo_snapshot_into_messages", None)
                _injected = False
                if _injector:
                    _injected = _injector(messages, scope="main")
                if _injected:
                    _log("已注入上轮 todo 状态到 messages（continue 模式）")
                    emit({"type": "notice", "text":
                          "🔁 已恢复上轮任务列表到上下文，继续推进未完成项。"})
            except Exception as _ci_e:
                _log(f"[continue 注入 todo] 失败（不影响主流程）: {_ci_e}")
        # ★ 软截止期（soft deadline）：剩余轮次 ≤3 时注入"立即总结"指令，强制模型收敛到
        #   最终回答，而不是无限探索直到撞硬上限、以没有任何总结告终。业界标准做法。
        #   长任务模式：只要还能续轮就不提前强制总结，把总结推迟到真正接近硬上限时才触发，
        #   避免长任务被提前掐断。
        remaining = max_turns - turn
        if long_task_mode and max_turns < max_turns_hard and remaining <= 3:
            # 还能续轮：自动延长，并跳过本次软截止期注入
            max_turns = min(max_turns + 50, max_turns_hard)
            _log(f"长任务模式：自动续轮，max_turns → {max_turns}")
            emit({"type": "notice", "text":
                  f"🔄 长任务模式：自动延长执行轮次（当前上限 {max_turns}），继续推进。"})
            warned_deadline = True
        elif not warned_deadline and remaining <= 3:
            warned_deadline = True
            _log(f"剩余轮次仅 {remaining}，注入软截止期指令要求立即总结")
            messages.append({"role": "user", "content":
                f"【系统提醒】执行轮次即将用尽（仅剩 {remaining} 轮）。请立即停止探索和读文件，"
                "基于已收集到的信息直接输出最终中文总结：做了什么、关键发现、结论与建议。"
                "不要再调用任何工具，这一轮就必须给出完整回答。"})
            emit({"type": "notice", "text": "⏳ 执行轮次即将用尽，已要求 AI 立即总结回答"})
        # ── todo 长期不动时的双向提醒（2026-09-19 用户"怎么不执行"反馈）──
        #   每 12 轮检查一次：任务列表仍有未完成项、而模型已经跑了很久——
        #   ① 给模型注入一条轻提醒（轮次边界追加 user 消息，合法且不打断）；
        #   ② 给用户发一条"仍在执行"的 notice（含最近工具动作），作为任务
        #      面板不动时的活动证据。模型提醒最多 3 次，防止污染上下文；
        #   todo 全部完成后自动静音（面板本身在动，无需额外信号）。
        if turn > 1 and turn % 12 == 0:
            try:
                _todo_store = getattr(toolmod, '_TODO_STORE', []) or []
                _todo_pending = [t for t in _todo_store
                                 if isinstance(t, dict) and t.get("status") in ("pending", "in_progress")]
                if _todo_pending and _last_tool_action:
                    _todo_done = len(_todo_store) - len(_todo_pending)
                    _todo_total = len(_todo_store)
                    if _todo_nudge_count < 3:
                        _todo_nudge_count += 1
                        messages.append({"role": "user", "content":
                            f"【系统提醒】任务列表显示 {_todo_done}/{_todo_total} 完成，"
                            f"但你已连续执行 {turn} 轮都没有更新它。每完成一项任务，"
                            "请立即调用 TaskUpdate 把它标为 completed（正在做的标 in_progress），"
                            "让用户能看到真实进度。继续当前工作，不要停。"})
                        emit({"type": "notice", "text":
                              f"⏳ 仍在执行中（第 {turn} 轮，最近：{_last_tool_action}）；"
                              f"任务列表 {_todo_done}/{_todo_total} 长时间未更新，已提醒 AI 维护。"})
                    else:
                        emit({"type": "notice", "text":
                              f"⏳ 仍在执行中（第 {turn} 轮，最近：{_last_tool_action}）"})
            except Exception as _tnudge_e:
                _log(f"[todo 提醒] 失败（不影响主流程）: {_tnudge_e}")
        _log(f"=== 第 {turn} 轮开始 ===")
        if abort_check and abort_check():
            _log("检测到中止信号，返回")
            if trace:
                trace.set_status("aborted")
            emit({"type": "aborted"})
            return _stash_notices(produced)
        # ── 插话（追加对话）：取走用户在任务执行中补充的信息 ──
        #   注入点选在"轮次边界"（调用模型之前）而不是工具执行中途，原因：
        #   ① 此刻 messages 处于合法状态（上一轮的工具结果都已回填），插入一条
        #      普通 user 消息不会破坏 tool_calls/tool 的配对关系；
        #   ② 不打断正在跑的工具（Bash / SubAgent 跑到一半被抢走上下文更糟）；
        #   ③ 代价只是"晚到当前这一步"——通常几秒到几十秒，用户能接受。
        #   注入的正文**原样**追加，不加任何前缀标记：带上【】标记会被模型当噪音、
        #   也可能被复述进回答；"这是插话"的信息只走持久化字段和前端渲染。
        if inject_poll:
            try:
                _injected = inject_poll() or []
            except Exception as _ie:
                # 插话通道故障绝不能拖垮主任务：记日志、继续跑。
                _log(f"[插话] 取件失败（不影响主流程）: {type(_ie).__name__}: {_ie}")
                _injected = []
            for _jt in _injected:
                _jt = str(_jt or "").strip()
                if not _jt:
                    continue
                # messages（发给模型的）只放白名单字段，保持纯净；
                # injected 标记只写在 produced（落盘的）上，供前端复原气泡样式。
                messages.append({"role": "user", "content": _jt})
                produced.append({"role": "user", "content": _jt, "injected": True})
                _log(f"[插话] 已注入第 {turn} 轮（{len(_jt)} 字）")
            if _injected:
                emit({"type": "notice", "text":
                      f"📥 已收到你的补充（{len(_injected)} 条），AI 会带着它继续回答原来的问题。"})
        msgs = _sanitize(messages, images_to_model)
        text_buf = []
        # ★ 累积推理模型的 reasoning_content（思考过程）。OpenAI 兼容协议下，
        # DeepSeek-reasoner / 智谱 Z1 等要求把上一轮 assistant 的 reasoning_content
        # 原样带回，否则第 2 轮 400。这里先攒下来，等本轮结束后写回 assistant 消息，
        # 由 providers 按模型决定是否回发（见 providers._prep_openai_messages）。
        reasoning_buf = []
        # ★ Anthropic extended thinking 块签名：工具续轮回传 thinking 块时必带
        #   （由 providers 的 tool_calls 事件捎带上来；OpenAI 兼容路径恒为 None）
        reasoning_sig = None
        tool_calls = None
        got_tool = False
        turn_finish_reason = None
        _log(f"调用模型，消息数={len(msgs)}")
        t0 = time.time()
        # providers.chat 已统一分派 anthropic / openai-compatible（含模型降级），
        # 不再需要在这里按 provider 分支。
        # ★ 思考预算旋钮：把用户配置的 thinking_effort（low/medium/high）传给推理模型，
        #   直接收口"思考 token"这个 output 最大头；非推理模型 / 未配置则不传（None）。
        #   这是在主模型上调参、不是降级——遵守"用户用啥就用啥"铁律。
        _thinking_effort = agent_cfg.get("thinking_effort")
        if _thinking_effort not in ("low", "medium", "high"):
            _thinking_effort = None
        stream = providers.chat(prov_cfg, msgs, tools=active_tool_schemas,
                                max_tokens=max_tokens, thinking_effort=_thinking_effort)
        stream_aborted = False
        text_count = 0
        call_usage = {"prompt_tokens": 0, "completion_tokens": 0, "prompt_cache_hit_tokens": 0}
        for ev in stream:
            # abort_check 在单个 turn 内也可能变为 True（用户点了停止）。
            # 必须在流式迭代途中检查，否则只能等整轮生成完才生效，
            # 既浪费额度，又会把"已停止"的完整回复写回历史。
            if abort_check and abort_check():
                stream_aborted = True
                break
            if ev["type"] == "text":
                text_buf.append(ev["text"])
                full_text.append(ev["text"])
                text_count += 1
                emit({"type": "text", "text": ev["text"]})
            elif ev["type"] == "thinking":
                emit({"type": "thinking", "text": ev["text"]})
                reasoning_buf.append(ev["text"])
            elif ev["type"] == "tool_calls":
                tool_calls = ev["calls"]
                got_tool = True
                # Anthropic thinking：思考块签名随工具调用一起到，落盘供下轮回传
                if ev.get("reasoning_signature"):
                    reasoning_sig = ev["reasoning_signature"]
                _log(f"收到工具调用: {[c['function']['name'] for c in tool_calls]}")
            elif ev["type"] == "error":
                _log(f"模型错误: {ev['message']}")
                emit({"type": "error", "message": ev["message"]})
                # ★ 中断时保留已流式输出的半截文本（与下方 abort 分支同款处理）：
                # 否则"说了但没留下"——UI 流式显示过、落盘和上下文里没有，
                # 用户刷新就丢、后续也接不上（2026-09-19 全链路审计补）。
                _err_partial = "".join(text_buf)
                if _err_partial and not (got_tool and tool_calls):
                    produced.append({"role": "assistant", "content": _err_partial})
                if trace:
                    trace.set_status("error")
                return _stash_notices(produced)
            elif ev["type"] == "usage":
                _u = ev.get("usage", {}) or {}
                turn_usage["prompt"] += int(_u.get("prompt_tokens", 0) or 0)
                turn_usage["completion"] += int(_u.get("completion_tokens", 0) or 0)
                turn_usage["cache_hit"] += int(_u.get("prompt_cache_hit_tokens", 0) or 0)
                call_usage["prompt_tokens"] += int(_u.get("prompt_tokens", 0) or 0)
                call_usage["completion_tokens"] += int(_u.get("completion_tokens", 0) or 0)
                # DeepSeek/Claude 缓存命中的输入 token 数：成本按 cache_input 档计，
                # 同时让前端能显示命中率（Agent 每轮重发前缀，命中率就是省钱率）。
                call_usage["prompt_cache_hit_tokens"] += int(
                    _u.get("prompt_cache_hit_tokens", 0) or 0)
                emit({"type": "usage", "model_id": mid, "usage": _u})
            elif ev["type"] == "notice":
                # providers 层产生的提示（如降级到备用模型）原样转给前端
                emit({"type": "notice", "text": ev.get("text", "")})
            elif ev["type"] == "model_switched":
                # 主模型失败后已降级：后续 usage / trace 按备用模型记账，价格才不会算错
                if ev.get("id"):
                    mid = ev["id"]
                    _log(f"模型已降级到备用模型: {ev.get('id')} ({ev.get('model')})")
            elif ev["type"] == "done":
                # 记录 finish_reason 用于检测是否被截断
                turn_finish_reason = ev.get("finish_reason")
                _log(f"流式结束，finish_reason={turn_finish_reason}, 文本块数={text_count}, 耗时={time.time()-t0:.1f}s")
                pass
        # ── DSH trace: record this model call (tokens / cost / latency) ──
        if trace:
            trace.record_model_call(
                mid, call_usage["prompt_tokens"], call_usage["completion_tokens"],
                time.time() - t0, turn_finish_reason,
                cache_hit_tokens=call_usage["prompt_cache_hit_tokens"],
            )

        # ★ 本轮攒下的推理思考（reasoning_content），供下方写回 assistant 消息。
        #   放此处计算：流式循环已结束，buffer 完整；后续 abort / 工具 / 纯文本
        #   三条落盘路径都要用它，统一在此算一次。
        _reasoning = "".join(reasoning_buf) if reasoning_buf else ""

        # ── 成本累计 + 熔断：本轮花了多少人民币，累计后与上限比较 ──
        # ★ 累计【无条件】做：没配 max_cost_per_run 的用户也要看到真实花费
        #   （气泡成本、余额监控都靠它）；只把"超限动作"留在配了上限时。
        _run_cost_cny += harness.call_cost_cny(
            config, mid, call_usage["prompt_tokens"], call_usage["completion_tokens"],
            cache_hit_tokens=call_usage["prompt_cache_hit_tokens"])
        if _cost_cap_effective > 0 and _run_cost_cny >= _cost_cap_effective:
            _log(f"达到单次任务成本上限 ¥{_cost_cap_effective:.2f}"
                 f"（已花费 ¥{_run_cost_cny:.2f}）")
            # ★ 动作优先级（2026-09-17 收紧，显式配置压过模式默认值）：
            # 1) cost_cap_action="stop" 是用户显式写的 → 压过 unattended/长任务模式，硬停；
            # 2) unattended：设计本意就是"没人点确认"，不中断，余额阈值兜底；
            # 3) long_task_mode：有审批通道（用户在场）才自动续跑；
            #    无通道的后台任务（问不了也看不见通知）→ 硬停，不许没人看着烧钱；
            # 4) 其余：弹窗询问，批准则上限翻倍继续。
            _hard_stop = _cost_cap_action == "stop"
            _auto_run = (not _hard_stop
                         and (perm_mode == "unattended"
                              or (long_task_mode and permission_callback is not None)))
            if _auto_run:
                _log("长任务/无人值守模式：成本超上限不中断，继续执行（由余额阈值兜底）")
                emit({"type": "notice", "text":
                      f"💰 本次任务已花费约 ¥{_run_cost_cny:.2f}，超过成本上限 "
                      f"¥{_cost_cap_effective:.2f}。长任务模式下不会中断任务，"
                      f"继续执行；余额低于阈值时会自动停下并提醒你。"})
                # 把上限翻倍，避免每轮都重复发这条通知刷屏
                _cost_cap_effective = _run_cost_cny * 2
            elif _hard_stop or permission_callback is None:
                # 显式 stop；或既没开无人值守、又没有授权通道（后台/自动化任务）——
                # 问不了用户、通知也没人看，此时绝不允许自动续跑，宁可停下。
                _log("成本上限触发硬停（显式 stop 配置，或无授权通道无法询问）")
                emit({"type": "notice", "text":
                      f"⛔ 本次任务成本已达上限 ¥{_cost_cap_effective:.2f}"
                      f"（实际花费约 ¥{_run_cost_cny:.2f}），已停止继续执行。"
                      f"已完成的部分都保留了；需要接着做请发送「继续」，"
                      f"或到设置里调高 agent.max_cost_per_run。"})
                if trace:
                    trace.set_status("cost_capped")
                summary = _force_summary(messages, helper_cfg, max_tokens, mid, emit, abort_check)
                if not summary:
                    summary = _summarize_tools(produced)
                    emit({"type": "text", "text": summary})
                else:
                    produced.append({"role": "assistant", "content": summary})
                _emit_done(summary)
                return _stash_notices(produced)
            else:
                # 默认「问用户是否继续」，而不是直接硬停。
                # 硬停的问题：长任务被截断、用户还得手动发「继续」，而大上下文任务
                # 重新开跑几轮就又会触顶，表现为"说了继续又被截断"。改为弹窗询问，
                # 用户批准则把上限翻倍后继续（越来越少打扰），拒绝才收尾停止。
                _approved = False
                _can_ask = permission_callback is not None
                _next_cap = _cost_cap_effective * 2
                if _can_ask:
                    _reason = (
                        f"本次任务已花费约 ¥{_run_cost_cny:.2f}，达到成本上限 "
                        f"¥{_cost_cap_effective:.2f}。点「继续执行」将把上限临时提高到 "
                        f"¥{_next_cap:.2f} 并接着做；点「停止并总结」则现在收尾。")
                    try:
                        _approved = bool(permission_callback(
                            "__cost_cap__",
                            {"已花费": f"¥{_run_cost_cny:.2f}",
                             "当前上限": f"¥{_cost_cap_effective:.2f}",
                             "继续后上限": f"¥{_next_cap:.2f}"},
                            _reason, True))
                    except TypeError:
                        # 兼容旧的两参回调
                        _approved = bool(permission_callback("__cost_cap__", {}))
                if _approved:
                    _cost_cap_effective = _next_cap
                    _cost_warned = False
                    _log(f"用户批准继续，成本上限临时提高到 ¥{_cost_cap_effective:.2f}")
                    emit({"type": "notice", "text":
                          f"✅ 已批准继续。本次任务成本上限临时提高到 "
                          f"¥{_cost_cap_effective:.2f}，接着执行剩余工作。"})
                    # 不 return，继续本轮循环（下方照常执行工具/进入下一轮）
                else:
                    _log("成本上限未获批准（或无法询问用户），停止执行")
                    emit({"type": "notice", "text":
                          f"⛔ 本次任务成本已达上限 ¥{_cost_cap_effective:.2f}"
                          f"（实际花费约 ¥{_run_cost_cny:.2f}），已停止继续执行。"
                          f"已完成的部分都保留了；需要接着做请发送「继续」，"
                          f"或到设置里调高 agent.max_cost_per_run。"})
                    if trace:
                        trace.set_status("cost_capped")
                    summary = _force_summary(messages, helper_cfg, max_tokens, mid, emit, abort_check)
                    if not summary:
                        summary = _summarize_tools(produced)
                        emit({"type": "text", "text": summary})
                    else:
                        produced.append({"role": "assistant", "content": summary})
                    _emit_done(summary)
                    return _stash_notices(produced)
        if (_cost_cap_effective > 0 and not _cost_warned
                and _run_cost_cny >= _cost_cap_effective * 0.8):
            _cost_warned = True
            _log(f"成本达到上限 80%（¥{_run_cost_cny:.2f} / ¥{_cost_cap_effective:.2f}）")
            # 只做信息提示，不注入收尾指令截断任务；提示文案跟场景走：
            # 会询问的模式说"会询问"，不中断的模式（unattended/长任务）说"不会中断"。
            if perm_mode == "unattended" or long_task_mode:
                _cap_tail = "到上限后任务将继续执行（不中断），余额低于阈值时会自动停下。"
            else:
                _cap_tail = "到上限时会询问你是否继续。"
            emit({"type": "notice", "text":
                  f"⚠️ 本次任务已花费约 ¥{_run_cost_cny:.2f}，"
                  f"接近成本上限 ¥{_cost_cap_effective:.2f}；{_cap_tail}"})

        # ── 余额实时监控：低于用户设的阈值就停下本任务并提醒充值 ──
        # 以前只在一句话"发送前"查一次余额，任务一旦跑起来就没人管了，
        # 可能出现"挂机跑一夜把余额烧穿"。这里每轮（内部有 20s 缓存+节流）复查一次，
        # 跨过阈值时停任务、发一次提醒；同一个阈值区间内不重复提醒，
        # 避免"一直警告、一直截断"。充值回到阈值以上后自然恢复。
        if _balance_watch is not None:
            _bal_stop, _bal_msg = _balance_watch(_run_cost_cny)
            if _bal_stop:
                _log(f"余额低于阈值，停止任务：{_bal_msg}")
                emit({"type": "notice", "text": _bal_msg})
                if trace:
                    trace.set_status("balance_low")
                _bsum = _force_summary(messages, helper_cfg, max_tokens, mid, emit, abort_check)
                if not _bsum:
                    _bsum = _summarize_tools(produced)
                    emit({"type": "text", "text": _bsum})
                else:
                    produced.append({"role": "assistant", "content": _bsum})
                _emit_done(_bsum)
                return _stash_notices(produced)

        # ── embedding 预算提醒（旁路，不打断任务）──
        # embedding 供应商余额远端查不到（DashScope 404 实测），预算走本地
        # 台账（embeddings.encode 记账 + 跨阈值提醒一次）。有提醒就吭声，
        # 绝不静默烧钱——对齐 balance_watch 的"跨阈值提醒一次"语义。
        try:
            from agent import embeddings as _emb_mod
            _emb_alert = _emb_mod.pop_pending_alert()
            if _emb_alert:
                _log("embedding 预算提醒：" + _emb_alert[:80])
                emit({"type": "notice", "text": _emb_alert})
        except Exception:
            pass
        if stream_aborted:
            # 立即释放底层 HTTP 连接，避免后端继续空跑
            try:
                stream.close()
            except Exception:
                pass
            # 把已流式输出的 partial 文本写回历史，否则"停止后重开会话"
            # 会看不到刚才生成的内容（此时通常还没有工具调用，可安全保存）
            partial = "".join(text_buf)
            if partial and not (got_tool and tool_calls):
                _abort_asst = {"role": "assistant", "content": partial}
                # 用户中途停止时，若本轮已产出思考过程也一并留存（推理模型回传需要）
                if _reasoning:
                    _abort_asst["reasoning_content"] = _reasoning
                if reasoning_sig:
                    _abort_asst["reasoning_signature"] = reasoning_sig
                produced.append(_abort_asst)
            if trace:
                trace.set_status("aborted")
            emit({"type": "aborted"})
            return _stash_notices(produced)
        assistant_content = "".join(text_buf)
        if got_tool and tool_calls:
            # ★ 叙述切分标记：这一轮说的话到此为止，紧接着要执行下面这些工具。
            # 前端靠它把「说明一句 → 跟着这次动作」交错排布；没有这个标记，
            # 前端拿到的正文只是各轮首尾相接的一整块，只能把所有工具堆到最后。
            emit({"type": "narr_break", "tool_ids": [c["id"] for c in tool_calls]})
            asst = {
                "role": "assistant",
                "content": assistant_content,
                "tool_calls": [
                    {"id": c["id"], "type": "function",
                     "function": {"name": c["function"]["name"],
                                  "arguments": c["function"]["arguments"]}}
                    for c in tool_calls
                ],
            }
            # ★ 推理模型：把本轮思考过程（reasoning_content）随 assistant 消息落盘，
            #   下一轮 providers 会按模型决定是否原样回发（DeepSeek-reasoner 等要求回发，
            #   否则第 2 轮 400）。非推理模型这字段会被 _prep_openai_messages 剥离，无副作用。
            if _reasoning:
                asst["reasoning_content"] = _reasoning
            if reasoning_sig:
                asst["reasoning_signature"] = reasoning_sig
            messages.append(asst)
            produced.append(asst)
            # ── 只读工具并发预取（互不依赖，可同时跑）──
            # 只"执行"，不碰 messages / 不发状态事件；下面主循环照常按原顺序消费。
            prefetched = prefetch_readonly_tools(
                tool_calls,
                {
                    "project_dir": project_dir,
                    "config": config,
                    "agent_cfg": agent_cfg,
                    "conv_id": conv_id,
                    "emit": emit,
                    "abort_check": abort_check,
                    "plan_callback": plan_callback,
                },
                enabled=bool(agent_cfg.get("parallel_read_tools", True)),
            )
            # ══════════════════════════════════════════════════════
            # 预扫描：解析参数 / 权限判定 / 快照 / checkpoint
            # ──────────────────────────────────────────────────────
            # 这几步都不修改被编辑的源文件（checkpoint 只是备份），先串行做完再
            # 并发写入。并发写必须如此：若沿用"边执行边快照"，第二个 Edit 拍到
            # 的会是第一个 Edit 改后的内容，diff 直接少算一整段改动。
            # ══════════════════════════════════════════════════════
            _prep = {}
            # ★ 工具名白名单闸门（2026-09-19）：模型会幻觉出不存在的工具名
            #   （实测把档位 label `DeepSeek V4.1-Flash` 当成工具名）。
            #   在这里一次性判定，执行阶段绝不把它路由到 execute()。
            _valid_tools = set()
            try:
                for _s in all_tool_schemas:
                    _n = (_s.get("function") or {}).get("name")
                    if _n:
                        _valid_tools.add(_n)
            except Exception:
                _valid_tools = set()
            # ★ 闸门只认「真正注册过的工具名」，绝不靠"发给模型的那份工具表"来判定。
            #   为什么（2026-09-19 踩到，测试真抓出来了）：
            #   发给模型的 tool_schemas 会因为多种**正常**原因变窄 —— 轻量模型过滤、
            #   MCP 客户端未就绪、某个工具 schema 生成失败…… 拿它当白名单会把这些
            #   本该可用的工具全部误拦（实测：一个精简 config 下 Plan 被拦掉，
            #   连带把"参数解析失败"的既有测试打成红的）。
            #   所以改为向注册表要**完整**清单：内置 TOOLS + 工具类别判定器认识的名称，
            #   MCP 工具单独放行（mcp__ 前缀，注册表在运行时才知道，不参与"不存在"判定）。
            _builtin_names = set()
            try:
                for _t in getattr(toolmod, "TOOLS", []) or []:
                    _n = (_t.get("function") or {}).get("name")
                    if _n:
                        _builtin_names.add(_n)
            except Exception:
                pass
            _gate_active = bool(_builtin_names)
            for c in tool_calls:
                nm = c["function"]["name"]
                # 闸门 1：工具名不在注册表里 → 拦下并给出纠错提示。
                # - MCP 工具（mcp__ 前缀）不参与：它们的可用性运行时才知道
                # - 闸门未启用（拿不到内置工具清单）时一律放行，宁可漏拦不可误拦
                _is_mcp = str(nm).startswith("mcp__")
                if _gate_active and not _is_mcp and nm not in _builtin_names:
                    _log(f"工具名白名单拦截: {nm!r} 不在已注册工具列表")
                    _cands = _suggest_tool_name(nm, _valid_tools or _builtin_names)
                    _prep[c["id"]] = {"name": nm, "args": {}, "cat": "read",
                                      "unknown_tool": True}
                    if emit:
                        _tip = ("，你是不是想用 " + "、".join(f"`{x}`" for x in _cands) + "？")
                        emit({"type": "notice", "text":
                              f"⚠️ AI 想调用一个不存在的工具 `{nm}`{_tip if _cands else ''}"
                              f"已拦下并让它改正（不会误伤你的项目）。"})
                    continue
                try:
                    ag = json.loads(c["function"]["arguments"] or "{}")
                except Exception as e:
                    _log(f"工具参数 JSON 解析失败: {e}, 工具名={nm}, 参数字符串={c['function']['arguments'][:200]}")
                    # ★ 健壮性修复：参数 JSON 解析失败【不再】重置为空字典继续执行，
                    # 否则会产生空参数的意外副作用（空 Plan 弹窗、Write 写出空文件等）。
                    # 改为标记 parse_error，权限判定会把它判为 allowed=False，执行阶段
                    # 直接以 error 状态把错误交回模型，让它修参数重试，绝不落地任何副作用。
                    ag = {}
                    if emit:
                        emit({"type": "notice", "text":
                              f"⚠️ 工具 '{nm}' 的参数 JSON 格式不正确（{e}），已跳过执行，"
                              f"不会写入任何文件。请检查参数是否被截断。"})
                    _prep[c["id"]] = {"name": nm, "args": ag,
                                      "cat": toolmod.get_tool_category(nm),
                                      "parse_error": str(e)}
                    continue
                _prep[c["id"]] = {"name": nm, "args": ag,
                                  "cat": toolmod.get_tool_category(nm)}

            # 权限判定（纯计算，无副作用）
            for c in tool_calls:
                ent = _prep[c["id"]]
                if ent.get("unknown_tool"):
                    # 工具名不存在：不接受权限判定，直接判为不执行
                    ent["allowed"] = False
                    continue
                if ent.get("parse_error") is not None:
                    # 参数解析已失败：无需再做权限判定，直接判为不允许执行
                    ent["allowed"] = False
                    continue
                nm, ag, ct = ent["name"], ent["args"], ent["cat"]
                # ── 用户定义的 pre_tool 钩子（2026-09-22）──
                #   对照 Claude Code 的 PreToolUse：这是"在动作发生【之前】由用户
                #   自己的脚本表态"的唯一卡点。放在这里（而非执行处）是刻意的——
                #   它必须早于 checkpoint 备份与并发预取，否则钩子判 deny 时
                #   文件已经进过备份队列、只读工具已经在并发线程里跑完了。
                #   emit 面向用户：钩子拦了什么必须看得见，静默拦截是缺陷。
                _verdict, _hook_out, _hook_name = _run_pre_tool_hooks(
                    hooks_cfg.get("pre_tool"), nm, ag, project_dir
                )
                if _verdict:
                    ent["hook_verdict"] = _verdict
                    ent["hook_name"] = _hook_name
                    ent["hook_out"] = _hook_out
                    ent["hook_output"] = _hook_out   # deny 分支的说明用这个键
                    ent["hook_digest"] = _tool_digest(nm, ag)
                if _verdict == "deny":
                    ent["allowed"] = False
                    ent["deny_reason"] = (f"pre_tool 钩子「{_hook_name}」拒绝执行。"
                                          f"钩子输出：{(_hook_out or '(无输出)')[:400]}")
                    if emit:
                        emit({"type": "notice", "text":
                              f"🪝 pre_tool 钩子「{_hook_name}」拦下了 `{nm}`。"
                              f"这类拦截来自你配置的规则，不是 AI 的判断。"})
                    continue
                need_confirm, confirm_reason, force_confirm = _needs_confirm(
                    nm, ag, ct, perm_mode,
                    always_confirm=bool(agent_cfg.get("confirm_destructive", True)),
                )
                # ── 最后一道闸：不可逆操作优先级最高 ──
                #   ★ 顺序铁律（2026-09-22）：_is_catastrophic 必须在 pre_tool
                #   "allow" 之前判。钩子能放行的是"要不要弹窗问你"，绝不能放行
                #   "要不要格式化磁盘"。钩子写错一个 allow 就把删盘放过去了，
                #   这种能力边界要靠代码保证，不能靠钩子作者自觉。
                _catastrophic, _cat_why = _is_catastrophic(nm, ag)
                if _catastrophic:
                    need_confirm, confirm_reason, force_confirm = (
                        True, f"高危操作：{_cat_why}", True)
                elif _verdict == "allow":
                    # 钩子明确放行：把 reason 换成钩子署名，便于前端显示"因钩子免确认"
                    need_confirm, confirm_reason, force_confirm = False, "", False
                    if emit and ct in ("write", "exec"):
                        emit({"type": "notice", "text":
                              f"🪝 pre_tool 钩子「{_hook_name}」放行了 `{nm}`，本步不再弹窗确认。"})
                ent["allowed"] = True
                if need_confirm:
                    if perm_mode == "unattended" and force_confirm:
                        # 无人值守 + 安全兜底：这里 reason 说明是"删盘/格式化"级别，
                        # 弹窗也没人点，直接拒绝并把原因喂给模型让它换方法。
                        ent["allowed"] = False
                        ent["deny_reason"] = confirm_reason
                        if emit:
                            emit({"type": "notice", "text":
                                  f"🛡️ 无人值守模式已拦截一个高危操作（{confirm_reason}）。"
                                  f"这类操作没有回滚余地，不会自动执行。"})
                    elif permission_callback is None:
                        # 没有确认通道时，破坏性操作一律拒绝，绝不能悄悄执行
                        ent["allowed"] = False
                    else:
                        try:
                            ent["allowed"] = permission_callback(nm, ag, confirm_reason, force_confirm)
                        except TypeError:
                            # 兼容只接受 (name, args) 的旧回调
                            ent["allowed"] = permission_callback(nm, ag)

            # 快照 + checkpoint（必须在任何写入之前）
            for c in tool_calls:
                ent = _prep[c["id"]]
                ent.setdefault("pre_contents", {})
                ent.setdefault("cp_id", None)
                if not ent["allowed"]:
                    continue
                nm, ag, ct = ent["name"], ent["args"], ent["cat"]
                # ★ 执行前快照原文件内容（用于 diff 计算）。
                #   必须在工具执行【前】读盘，否则 create_diff 拿到的
                #   "原文"就是新内容，diff 永远是 +0 -0。
                if nm in ("Edit", "Write", "MultiEdit"):
                    _pfp = os.path.join(project_dir, ag.get("path", ""))
                    try:
                        if os.path.isfile(_pfp):
                            with open(_pfp, "r", encoding="utf-8", errors="replace") as _pf:
                                ent["pre_contents"][_pfp] = _pf.read()
                        else:
                            ent["pre_contents"][_pfp] = ""  # 新文件
                    except Exception:
                        pass

                # ---- write/exec 类工具：执行前创建 checkpoint ----
                if ct in ("write", "exec") and cp_mgr:
                    files_to_backup = []
                    if nm in ("Edit", "Write", "MultiEdit"):
                        fp = os.path.join(project_dir, ag.get("path", ""))
                        if os.path.isfile(fp):
                            files_to_backup.append(fp)
                    elif nm == "DeleteFile":
                        # 修复：DeleteFile 也属于 write 类，需要备份即将被删除的文件
                        for p in (ag.get("paths") or []):
                            fp = os.path.join(project_dir, p)
                            if os.path.isfile(fp):
                                files_to_backup.append(fp)
                    if files_to_backup:
                        _label = f"{nm}: {ag.get('path', '') or (ag.get('paths') or [''])[0]}"
                        ent["cp_id"] = cp_mgr.create(
                            files_to_backup,
                            label=_label,
                            turn_index=turn,
                            tool_call_id=c["id"],
                        )
                        emit({"type": "checkpoint_created", "checkpoint_id": ent["cp_id"], "label": _label})

            # ── LoadTool 元工具：懒加载按需工具的 schema ──
            # ★ 2026-09-26 P1 工具懒加载：模型调用 LoadTool(name) 时，
            #   把对应工具的完整 schema 加入 active_tool_schemas，下一轮模型
            #   就能正常调用了。这里直接返回成功/失败，不走正常执行链路。
            for c in tool_calls:
                nm = c["function"]["name"]
                if nm != "LoadTool":
                    continue
                # ★ 2026-09-30：LoadTool 走的是**快速路径**（下面算完结果直接
                #   `continue`），根本不会经过正常路径里的 `t_tool = time.time()`。
                #   所以起始时刻要在**这里**记一份，否则快速路径只能拿到 0.0
                #   （那个兜底初始值），trace 里的耗时永远是假的。
                _prep.setdefault(c["id"], {})["_t0"] = time.time()
                try:
                    ag = json.loads(c["function"]["arguments"] or "{}")
                except Exception:
                    ag = {}
                tool_name = ag.get("name", "")
                ent = _prep.get(c["id"], {})
                if not tool_name:
                    ent["_loadtool_result"] = "[LoadTool] 错误：请指定要加载的工具名（name 参数）。"
                    ent["_loadtool_status"] = "error"
                    continue
                if tool_name in _loaded_tool_names:
                    ent["_loadtool_result"] = f"[LoadTool] 工具 '{tool_name}' 已经加载过了，直接用就行。"
                    ent["_loadtool_status"] = "done"
                    continue
                # 从全量 schema 里找
                found = None
                for _t in all_tool_schemas:
                    _fn = _t.get("function", {})
                    if _fn.get("name") == tool_name:
                        found = _t
                        break
                if found:
                    active_tool_schemas.append(found)
                    _loaded_tool_names.add(tool_name)
                    desc = (found.get("function", {}).get("description", "") or "")[:100]
                    ent["_loadtool_result"] = (
                        f"[LoadTool] ✅ 工具 '{tool_name}' 已加载。\n"
                        f"简介：{desc}\n"
                        f"现在可以直接调用了。"
                    )
                    ent["_loadtool_status"] = "done"
                    _log(f"懒加载工具: {tool_name}（当前已加载 {len(active_tool_schemas)} 个）")
                    emit({"type": "notice", "text": f"🔌 按需加载工具：{tool_name}"})
                else:
                    ent["_loadtool_result"] = (
                        f"[LoadTool] ❌ 找不到工具 '{tool_name}'。\n"
                        f"可用的按需工具清单见系统提示词末尾的「按需工具索引」。"
                    )
                    ent["_loadtool_status"] = "error"

            # ── 并发执行互不冲突的写操作 / SubAgent ──
            # 结果统一收进 _par_res，主循环仍按 tool_calls 原顺序消费，
            # 所以回填给模型的顺序与串行时完全一致。
            _par_res = {}
            _pw_ids = _plan_parallel_writes(
                tool_calls, _prep, agent_cfg,
                enabled=bool(agent_cfg.get("parallel_write_tools", True)),
            )
            if _pw_ids:
                _par_res.update(execute_tools_parallel(
                    [(tid, _prep[tid]["name"], _prep[tid]["args"]) for tid in _pw_ids],
                    {
                        "project_dir": project_dir,
                        "config": config,
                        "agent_cfg": agent_cfg,
                        "conv_id": conv_id,
                        "emit": emit,
                        "abort_check": abort_check,
                        "plan_callback": plan_callback,
                    },
                    max_workers=int(agent_cfg.get("parallel_write_max_workers", 4) or 4),
                ))
            # SubAgent 各自跑一个完整 mini loop（最多 5/12/25 轮），串行时一轮里
            # 派 3 个子任务就要等 3 倍时间；它们上下文独立，天然可并行。
            _ps_ids = _plan_parallel_subagents(
                tool_calls, _prep, agent_cfg,
                enabled=bool(agent_cfg.get("parallel_subagents", True)),
            )
            if _ps_ids:
                _par_res.update(execute_tools_parallel(
                    [(tid, _prep[tid]["name"], _prep[tid]["args"]) for tid in _ps_ids],
                    {
                        "project_dir": project_dir,
                        "config": config,
                        "agent_cfg": agent_cfg,
                        "conv_id": conv_id,
                        "turn_id": turn_id,
                        "emit": emit,
                        "abort_check": abort_check,
                        "plan_callback": plan_callback,
                    },
                    max_workers=int(agent_cfg.get("parallel_subagents_max_workers", 4) or 4),
                ))

            for c in tool_calls:
                name = c["function"]["name"]
                args = _prep[c["id"]]["args"]
                pe = _prep[c["id"]].get("parse_error")
                _unknown = _prep[c["id"]].get("unknown_tool")
                # LoadTool 已经在前面处理过了，直接返回结果，跳过正常执行
                _lr = _prep[c["id"]].get("_loadtool_result")
                if _lr is not None:
                    _ls = _prep[c["id"]].get("_loadtool_status", "done")
                    tool_status = _ls
                    tool_err = None if _ls == "done" else _lr
                    out = _lr
                    imgs = []
                    emit({"type": "tool", "name": name, "status": tool_status,
                          "output": out, "tool_id": c["id"]})
                    # 跳过后面的权限判定和执行
                    # ★ 2026-09-30：起始时刻用**快速路径自己在前面记的 _t0**，
                    #   绝不去读 `t_tool`（那是正常路径的变量，在这里还没赋值 →
                    #   UnboundLocalError）。万一 _t0 没记到就退回"耗时≈0"，
                    #   宁可数字不准，也不能把整轮打崩。
                    _t0 = _prep[c["id"]].get("_t0") or time.time()
                    t_tool = _t0      # 同步一下本轮基准（纯赋值，不会引发读未定义）
                    _tc = time.time() - _t0
                    _trace = {"tool": name, "duration": round(_tc, 2),
                              "status": tool_status, "cat": "read",
                              "tokens": 0, "cached": False}
                    try:
                        emit({"type": "trace", "trace": _trace})
                    except Exception:
                        pass
                    # 把 LoadTool 结果写回 messages，跟正常工具路径一致
                    _out_ctx = truncate_tool_output(out, tool_out_max)
                    messages.append({"role": "tool", "tool_call_id": c["id"], "content": _out_ctx})
                    produced.append({"role": "tool", "tool_call_id": c["id"], "content": _out_ctx})
                    continue
                _log(f"执行工具: {name}, 参数长度={len(c['function']['arguments'])}")
                # 记录最近工具动作（供"仍在执行中"提醒展示，让长任务可感知）
                try:
                    _a = args if isinstance(args, dict) else {}
                    _akw = _a.get("path") or _a.get("command") or _a.get("pattern") or _a.get("query") or _a.get("file") or ""
                    _last_tool_action = f"{name} {str(_akw).strip()}".strip()[:60]
                except Exception:
                    _last_tool_action = str(name)
                emit({"type": "tool", "name": name, "input": args, "status": "running", "tool_id": c["id"]})
                # DSH trace: time this tool call end-to-end
                t_tool = time.time()
                tool_status = "done"
                tool_err = None
                cat = _prep[c["id"]]["cat"]
                allowed = _prep[c["id"]]["allowed"]
                pre_contents = _prep[c["id"]]["pre_contents"]
                cp_id = _prep[c["id"]]["cp_id"]
                if _unknown:
                    # ★ 工具名白名单闸门命中：绝不执行，把"不存在 + 候选名 + 清单"
                    #   一次性交回模型自我纠正（比旧代码那句 `[unknown tool: X]`
                    #   信息量大得多，能显著减少"换个名字再猜"的空转）。
                    out = _unknown_tool_text(name, _valid_tools or _builtin_names)
                    imgs = []
                    tool_status = "error"
                    tool_err = out
                    emit({"type": "tool", "name": name, "status": "error", "output": out, "tool_id": c["id"]})
                elif pe is not None:
                    # ★ 工具参数 JSON 解析失败：跳过执行，把错误交回模型修参数重试，
                    # 而不是用空字典跑出空 Plan 弹窗 / 空文件写入等意外副作用。
                    out = (f"[工具参数格式错误] 工具 '{name}' 的参数不是合法 JSON：{pe}\n"
                           f"原始参数字符串（前 500 字符）：{c['function']['arguments'][:500]}\n"
                           f"请补全被截断的引号、逗号或括号后重试（参数过长被截断是常见诱因）。")
                    imgs = []
                    tool_status = "error"
                    tool_err = out
                    emit({"type": "tool", "name": name, "status": "error", "output": out, "tool_id": c["id"]})
                    # ★ 不再发第二遍 notice（2026-09-19 用户反馈"不明确"）：
                    #   解析阶段（json.loads 失败处）已经发过一条更完整的
                    #   「参数 JSON 格式不正确…请检查参数是否被截断」，
                    #   这里再发一条措辞略不同的同义 notice，用户会看到
                    #   两张几乎一样的警告卡，还以为是两个问题。
                elif not allowed:
                    _why = _prep[c["id"]].get("deny_reason")
                    _hook_denied = _prep[c["id"]].get("hook_verdict") == "deny"
                    if _hook_denied:
                        # pre_tool 钩子拒绝：给模型的说明必须与"用户点了拒绝"区分开。
                        # 说成"用户拒绝了"会让模型以为这只是暂时不同意、下轮再问一次；
                        # 说成"安全策略"又会让它以为是自己操作太危险。两种都是误导。
                        out = (f"[pre_tool 钩子拒绝] 项目配置的钩子「{_prep[c['id']].get('hook_name')}」"
                               f"不允许执行 `{name}`（{_prep[c['id']].get('hook_digest') or ''}）。\n"
                               f"钩子输出：{(_prep[c['id']].get('hook_output') or '')[:400] or '(无)'}\n"
                               f"这是项目自动执行的规则，不是用户临时拒绝。请【换一种做法】"
                               f"达成目标（例如改用别的工具/路径、或先向用户说明为什么必须这么做），"
                               f"不要原样重复这次调用。")
                    elif _why:
                        # 无人值守下的安全兜底：说清"为什么没执行"，并明确要求换方法，
                        # 否则模型会以为用户只是暂时拒绝，下一轮原样再试。
                        out = (f"[操作被安全策略拦截] 原因：{_why}。\n"
                               f"这不是用户拒绝了你的方案，而是该操作没有回滚余地，"
                               f"系统不允许自动执行。请换用影响范围更小的方式达成目标"
                               f"（例如只处理项目内的具体文件/目录，而不是整个盘或用户目录），"
                               f"不要原样重复这次调用。")
                    else:
                        out = "[用户拒绝了该操作]"
                    imgs = []
                    tool_status = "denied"
                    emit({"type": "tool", "name": name, "status": "denied", "output": out, "tool_id": c["id"]})
                else:
                    if c["id"] in _par_res:
                        # 并发执行（写操作 / SubAgent）已在上面的线程池里跑完，这里直接取结果
                        out, imgs, _ok = _par_res[c["id"]]
                        if not _ok:
                            tool_status = "error"
                            tool_err = out
                            emit({"type": "tool", "name": name, "status": "error",
                                  "output": out, "tool_id": c["id"]})
                            emit({"type": "notice",
                                  "text": f"⚠️ 工具 {name} 执行出错：{_friendly_error(Exception(out))}。已把错误交给 AI，它会尝试换一种方法。"})
                    elif c["id"] in prefetched:
                        out, imgs = prefetched[c["id"]]
                    else:
                        # ★ 工具执行异常兜底：以前这里没有 try，工具一崩整个 run_agent
                        #   就向上抛，上层只发一句原始异常就结束——用户看到的就是
                        #   "AI 突然停了啥也不说"。现在：错误转成工具输出交给 AI 让它自愈，
                        #   同时用中文人话通知用户发生了什么。
                        try:
                            out, imgs = toolmod.execute(name, args, {
                                "project_dir": project_dir,
                                "config": config,
                                # ★ agent_cfg 必须透传（2026-09-23）：
                                #   Read 工具要靠它把"单条输出上限"与全局口径对齐
                                #   （过去 Read 内部硬编码 12000，把配置的 30000 顶回去）。
                                "agent_cfg": agent_cfg,
                                "conv_id": conv_id,
                                "turn_id": turn_id,
                                "emit": emit,
                                "abort_check": abort_check,
                                "tool_id": c["id"],
                                "plan_callback": plan_callback,
                            })
                        except Exception as te:
                            out = _tool_error_text(name, te)
                            imgs = []
                            tool_status = "error"
                            tool_err = str(te)
                            _log(f"工具 {name} 抛异常: {type(te).__name__}: {te}")
                            emit({"type": "tool", "name": name, "status": "error",
                                  "output": f"{type(te).__name__}: {te}", "tool_id": c["id"]})
                            emit({"type": "notice",
                                  "text": f"⚠️ 工具 {name} 执行出错：{_friendly_error(te)}。已把错误交给 AI，它会尝试换一种方法。"})

                    # ── 记录"本轮跑过测试"（2026-09-23）──
                    #   放在所有分支汇合之后：prefetched（预取）与异常兜底两条
                    #   路径都会经过这里，漏掉任意一条都会误报"从没跑过测试"。
                    #   非 local 绑定：上面的闭包 _verify_tests_ran 要读到它。
                    if name == "RunTests":
                        _tests_ran = True

                    # ---- 记录活跃文件（编辑 / 读取都算，供上下文压缩保护）----
                    if name not in ("Bash", "WebSearch", "WebFetch", "ImageGen", "TodoWrite"):
                        for _k in ("path", "file"):
                            if args.get(_k):
                                _touch_file(args[_k])
                        for _p in (args.get("paths") or []):
                            _touch_file(_p)

                    # ---- write 类工具：记录被修改的文件（供结束时的自动审查）----
                    if cat == "write":
                        for _k in ("path", "file"):
                            if args.get(_k):
                                _turn_edited_files.add(str(args[_k]).replace("\\", "/"))
                        for _p in (args.get("paths") or []):
                            _turn_edited_files.add(str(_p).replace("\\", "/"))
                        # ★ Scheme A+B：写工具成功 → 递增提示代际，下一轮重建系统提示
                        #   （文件树 / 记忆等易变内容随之刷新一次，之后又稳定下来，
                        #   最大化 DeepSeek 前缀缓存命中率）。仅在成功时触发，
                        #   被拒绝 / 出错（tool_status 非 done）不触发。
                        if tool_status == "done":
                            context.bump_prompt_generation(project_dir)

                    # ---- write 类工具：执行后创建 staging diff（不自动 accept，等用户审查）----
                    if cat == "write" and staging_mgr:
                        fp = os.path.join(project_dir, args.get("path", ""), )
                        rel = args.get("path", "")
                        if os.path.isfile(fp):
                            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                                new_content = f.read()
                            # original_content：执行前快照（关键，否则 diff 恒为 0）
                            diff_id, diff_meta = staging_mgr.create_diff(
                                fp, new_content,
                                tool_call_id=c["id"],
                                label=f"{name}: {rel}",
                                kind=name.lower(),
                                original_content=pre_contents.get(fp),
                            )
                            if diff_id:
                                stats = diff_meta.get("stats", {})
                                adds = stats.get("additions", 0)
                                dels = stats.get("deletions", 0)
                                # 跳过 0 行变更的无意义 diff
                                if adds == 0 and dels == 0:
                                    _log(f"跳过 0 行变更的 diff: {rel}")
                                    staging_mgr.reject(diff_id)
                                else:
                                    if perm_mode == "unattended":
                                        # 无人值守模式：自动接受，不弹窗打扰
                                        ok, msg = staging_mgr.accept(diff_id)
                                        if ok:
                                            _log(f"[无人值守] 自动接受 diff: {rel} (+{adds}/-{dels})")
                                            emit({"type": "diff_auto_accepted", "diff_id": diff_id, "diff": diff_meta})
                                        else:
                                            _log(f"[无人值守] 自动接受 diff 失败: {msg}")
                                    else:
                                        # 不自动 accept，保持 pending 状态等用户审查
                                        emit({"type": "diff_ready", "diff_id": diff_id, "diff": diff_meta, "checkpoint_id": cp_id})
                                        emit({"type": "notice", "text": f"📝 {rel} 有 {adds} 处新增、{dels} 处删除，请在右侧 Diff 面板审查"})

                    # ---- write 类工具：执行后自动 lint 检查 ----
                    if cat == "write":
                        fp = os.path.join(project_dir, args.get("path", ""))
                        rel = args.get("path", "")
                        if os.path.isfile(fp):
                            lint_errors = _lint_file(fp)
                            if lint_errors:
                                emit({"type": "lint_errors", "path": rel, "errors": lint_errors})
                                emit({"type": "notice", "text": f"⚠️ {rel} 检测到 {len(lint_errors)} 个语法错误，AI 将尝试自动修复"})
                                # 记下待复检（结束时统一核实"到底修没修"）
                                _lint_pending[rel] = len(lint_errors)
                                # 将 lint 错误附加到工具输出中，让 Agent 知道并修复
                                lint_note = (
                                    f"\n\n[LINT ERROR] 检测到 {len(lint_errors)} 个语法错误：\n"
                                    + "\n".join(
                                        f"  - {e['message']}" for e in lint_errors[:5]
                                    )
                                    + "\n请立即修复这些错误，修复后再继续。"
                                )
                                out = out + lint_note

                    # ---- write 类工具：执行后跑用户 post_edit hooks ----
                    if cat == "write":
                        _fp = os.path.join(project_dir, args.get("path", ""))
                        if os.path.isfile(_fp):
                            _run_hooks(hooks_cfg.get("post_edit"), project_dir, emit,
                                       {"file": args.get("path", "")})

                    # ★ 重复调用熔断：同一 (工具+参数) 连续出现 ≥3 次 → 截断输出并强制要求换策略。
                    #   实测案例：模型用同一条失败的 PowerShell 命令连续重试 8 轮，每轮塞 8KB 相同
                    #   错误进上下文，白烧大量 token。熔断后第 3 次起输出被截短 + 附带换方法指令。
                    try:
                        rep_sig_new = name + "::" + json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)[:500]
                    except Exception:
                        rep_sig_new = name + "::?"
                    if rep_sig_new == rep_sig:
                        rep_count += 1
                    else:
                        rep_sig, rep_count = rep_sig_new, 1
                    if rep_count >= 3:
                        out = (out or "")[:300] + (
                            f"\n\n⛔ [系统熔断] 这是你第 {rep_count} 次提交完全相同的工具调用，结果与之前完全一致，"
                            "继续重复没有任何意义。必须立即改变策略：\n"
                            "1. 读取文件改用 Read 工具（原生支持 offset/limit 分页，一次可读 2000 行，"
                            "无需 PowerShell 切片）；\n"
                            "2. 命令报错请修正参数后重试；\n"
                            "3. 若信息已足够，直接输出最终中文总结。")
                        _log(f"重复调用熔断触发: {name} x{rep_count}")
                        emit({"type": "notice", "text": f"⛔ AI 已连续 {rep_count} 次重复同一操作，系统已熔断并要求其更换方法"})

                    # ★ 第 1.5 道防线：近似重复（参数微变）的 churn 检测。
                    #   精确熔断只认"全参数完全相同"，模型每次挪一点 offset 就能绕过。
                    #   这里按"工具家族 + 主目标"归一化计数，第 5 次软提醒、第 8 次硬截断。
                    #   注意：与上面的精确熔断**独立计数、互不干扰**——
                    #   精确重复时两者都会响，但不冲突（都是在给模型施压）。
                    try:
                        _churn_lvl, _churn_info = _churn.observe(name, args)
                    except Exception as _ce:
                        _churn_lvl, _churn_info = "", None
                        _log(f"[churn] 近似重复检测失败（忽略，不影响主流程）: {_ce}")
                    if _churn_lvl == "hard":
                        _tgt = (_churn_info or {}).get("target", "")
                        _cnt = (_churn_info or {}).get("count", 0)
                        out = (out or "")[:300] + churn_guard.hard_text(_tgt, _cnt)
                        _log(f"[churn] 近似重复硬熔断: {_tgt} x{_cnt}")
                        emit({"type": "notice", "text":
                              f"⛔ AI 已连续 {_cnt} 次在同一目标上打转（{_tgt}），"
                              f"系统已熔断并要求其更换方法"})
                    elif _churn_lvl == "warn":
                        _tgt = (_churn_info or {}).get("target", "")
                        _cnt = (_churn_info or {}).get("count", 0)
                        out = (out or "") + churn_guard.warn_text(_tgt, _cnt)
                        _log(f"[churn] 近似重复软提醒: {_tgt} x{_cnt}")
                        # 软提醒只在第 1 次和之后每 2 次发一次通知，避免刷屏
                        if _cnt == churn_guard.WARN_AT or _cnt % 2 == 0:
                            emit({"type": "notice", "text":
                                  f"💡 AI 已在同一个目标上重复 {_cnt} 次（{_tgt}），"
                                  f"已提醒它收敛"})

                    out_display = out if out else "[无输出]"
                    _log(f"工具 {name} 执行完成，输出长度={len(out_display) if out else 0}")
                    emit({"type": "tool", "name": name, "status": "done", "output": out_display[:6000], "tool_id": c["id"]})
                    if trace:
                        trace.record_tool_call(name, tool_status, time.time() - t_tool, tool_err)
                    # ── 自动捕获错误经验 ──
                    # ★ 旧实现是 `if pat.lower() in out.lower()`：只要命令输出里**出现**
                    #   这些词就整段截 200 字符存进 error_lessons。结果是灾难性的——
                    #   读源码、打印 SQL、列目录这些**正常**输出里天然带 "Error:" /
                    #   "TypeError" 字样，全被当成"错误经验"存了下来。实测某个项目
                    #   攒出 135 条，其中 116 条是源码片段和命令 stdout，把系统提示词
                    #   撑到 13.5 万字符（≈53K token），每次请求都重发一遍。
                    #   现在改成三条硬门槛：① 命令真的失败了(exit code != 0)；
                    #   ② 不存过短或过长的；③ 与已有条目高度相似就不重复存。
                    if name == "Bash" and out and tool_status == "error":
                        _err_pats = ["EADDRINUSE", "EPERM", "EACCES", "Cannot find module",
                                     "FATAL", "command not found", "Permission denied", "超时"]
                        _matched = next((p for p in _err_pats if p.lower() in out.lower()), None)
                        # 取最后 15 行：报错通常在尾部，头部往往是命令本身的回显
                        _tail = "\n".join([l for l in (out or "").splitlines() if l.strip()][-15:])[:600]
                        # 太短的多半是碎片，不值得记；也避免把整段巨型输出塞进记忆
                        if _matched and 20 <= len(_tail) <= 2000:
                            try:
                                mem.increment_error_count(project_dir, f"{_matched}: {_tail}")
                            except Exception:
                                pass
                # ★ 子 Agent 的报告不是"工具输出"（2026-09-23）。
                #   SubAgent 返回的是一份结构化结论（任务/结果/待办/压缩回告），
                #   对它套用通用截断 `truncate_tool_output` 有个致命问题：
                #   它按"头 65% + 尾"保留，而子 Agent 报告的**头尾都是元信息**
                #   （"[SubAgent] 子任务完成…" + "📋 任务：…"），真正值钱的
                #   "📝 结果："整段在中间 —— 恰好是会被折叠掉的那部分。
                #   实测一份 deep 模式（25 轮）的报告约 9000 字符，套通用截断后
                #   结论部分被砍掉大半，主 Agent 只看到"子任务完成了"这句废话。
                #   这里改为：子 Agent 报告单独给更高的上限（1.5 倍），
                #   且超限时保**结论段**（从 📝 结果 开始的部分）。
                if name == "SubAgent":
                    out_ctx = _truncate_subagent_report(out, tool_out_max)
                else:
                    out_ctx = truncate_tool_output(out, tool_out_max)
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": out_ctx})
                produced.append({"role": "tool", "tool_call_id": c["id"], "content": out_ctx})
            # ── 上下文预算控制（每轮执行后检查，防止输入量三角形累积）──
            # ★ 2026-09-23 省 token 优化 #3：压缩前先量一次上下文体量，
            #   压缩后之差就是本次动作实际省下的 token —— 这是 ROI 看板的数据源。
            _before_tok = _context_tokens(messages, _overhead)
            _final_tok, _bact = enforce_context_budget(
                messages, agent_cfg, emit,
                prov_cfg=compact_cfg,
                compress_fn=_compress_history,
                # 归档需要知道压的是哪个项目/会话（压缩不可逆，原文必须留）
                compress_project_dir=project_dir,
                compress_conv_id=conv_id,
                abort_check=abort_check,
                # 活跃文件（最近编辑/读取）的工具输出优先保留
                active_files=list(_active_files) + list(_turn_edited_files),
                overhead=_overhead,
                budget=_budget,          # 已按模型窗口比例算好，直接用，别重算
                bg_compactor=_bg_compactor,
            )
            if trace and _bact:
                _saved = _before_tok - _final_tok
                trace.record_budget_action(_bact, saved_tokens=max(_saved, 0))

            # ★ 预压缩触发（2026-09-24）：当前上下文在 75%~100% 预算区间时，
            #   后台启动 LLM 摘要——等真正撞到 100% 时结果通常已就绪，零阻塞。
            if _final_tok < _budget and not _bg_compactor.is_running:
                _keep_recent_cfg = int(agent_cfg.get("tool_output_keep_recent", 8) or 8)
                _bg_compactor.try_start(
                    messages, _compress_history, compact_cfg, emit, abort_check,
                    project_dir, conv_id, _overhead, _budget,
                    keep_recent=_keep_recent_cfg, pre_ratio=_pre_compress_ratio)

            continue  # next turn to let model use tool results
        else:
            asst = {"role": "assistant", "content": assistant_content}
            if _reasoning:
                asst["reasoning_content"] = _reasoning
            if reasoning_sig:
                asst["reasoning_signature"] = reasoning_sig
            messages.append(asst)
            produced.append(asst)
            # ★ 模型只生成文本没调用工具：若文本很短且像"准备做"的空谈（而非已完成的工作总结），
            #   追加一条执行提示让模型实际调用工具，而不是只描述打算做什么（业界称 "Promise Without Tools" 反模式）。
            #   长度阈值(<300)避免误伤正常的长回答（长回答里出现"让我/我来"通常是解释性文字）。
            #   turn 每次循环自增，因此即便模型反复空谈也最多被纠正 max_turns 次，不会死循环。
            #   软截止期已注入后不再触发（此时要的是总结，不是工具调用）。
            if assistant_content and len(assistant_content) < 300 and not warned_deadline:
                _PROMISE_PATTERNS = (
                    "let me", "i'll", "i will", "i should", "i'm going to",
                    "让我", "我来", "我将", "我准备", "我将要",
                    "开始探索", "开始分析", "先看", "首先",
                )
                text_lower = assistant_content.lower()
                looks_like_promise = any(p in text_lower for p in _PROMISE_PATTERNS)
                if looks_like_promise:
                    _log("检测到空谈式回复（无工具调用），追加执行提示让模型实际调用工具")
                    messages.append({"role": "user", "content":
                        "请直接使用工具执行上述操作，不要只描述你打算做什么。"
                        "用 SearchCodebase/Glob/Grep/Read 等工具实际探索代码并给出分析结果。"})
                    continue  # 让模型重新生成，这次应该会调用工具
            if not assistant_content:
                _log("助手内容为空，尝试生成总结")
                summary = _force_summary(messages, helper_cfg, max_tokens, mid, emit, abort_check)
                if not summary:
                    summary = _summarize_tools(produced)
                    emit({"type": "text", "text": summary})
                else:
                    produced.append({"role": "assistant", "content": summary})
                _emit_done(summary)
            else:
                _log(f"本轮无工具调用，直接返回文本回答，长度={len(assistant_content)}")
                # 如果输出被 token 上限截断：长任务模式自动续写（模拟用户点"继续"），
                # 让长回答一气呵成跑完；有 max_auto_continue 硬上限防失控，超出才降级为手动继续。
                if turn_finish_reason == "length":
                    if long_task_mode and auto_continue_count < max_auto_continue:
                        auto_continue_count += 1
                        # ★ Bug #4 修：每轮累加的最终值要写回持久层，让下一轮接着累计
                        if conv_meta is not None:
                            conv_meta["auto_continue_count"] = auto_continue_count
                        _log(f"长任务模式：回答被截断，自动续写（{auto_continue_count}/{max_auto_continue}）")
                        emit({"type": "notice", "text":
                              f"✍️ 回答较长，已自动续写（{auto_continue_count}/{max_auto_continue}）…"})
                        # ★ 续写指令必须带断点锚（截断处最后 80 字）。旧指令只说
                        #   "把上面的回答完整写完"——实测模型会理解成"重新完整写一遍"，
                        #   每轮重写又撞 max_tokens，8 次续写全在原地打转（2026-09-19
                        #   截图⑥）。带锚后模型明确从哪个字接着写。
                        _anchor = (assistant_content or "")[-80:].replace("\n", " ")
                        # ★ 2026-09-24 审核修复：续写指令**也带上 todo 状态**。
                        #   否则模型在自动续写时只看到"接着写这段文字"，完全不知道
                        #   任务列表做到哪了；连续几次续写后失忆，与"未完成就停"的
                        #   现象同源。把 todo 快照作为附件追加在续写指令里。
                        _todo_block = ""
                        try:
                            from .tools import task as _task_mod_for_auto_cont
                            _bts = _task_mod_for_auto_cont._TODO_STORE or []
                            if _bts:
                                _lines = ["【当前任务列表（自动续写时一并带出）】"]
                                for _t in _bts:
                                    _st = _t.get("status") or "pending"
                                    _ic = {"completed": "✓", "in_progress": "▶", "pending": "○"}.get(_st, "·")
                                    _lines.append(f"  {_ic} [{_t.get('id','')}] {( _t.get('content') or '').strip()[:60]}")
                                _todo_block = "\n" + "\n".join(_lines) + "\n"
                        except Exception:
                            _todo_block = ""
                        messages.append({"role": "user", "content":
                                         f"（你的回答因输出长度限制被截断，最后的文字是：「…{_anchor}」。"
                                         "请从这句话的下一个字开始无缝接着写：不要重复任何已写内容，"
                                         "不要重新开头或换一种写法，不要加'好的，我继续'之类的过渡语。"
                                         "如果内容其实已经写完，就直接给出收尾。）"
                                         + _todo_block})
                        continue
                    # ★ 2026-09-24 完美项目修 Bug #4：超过 max_auto_continue 时
                    #   不再让模型陷入"接着写同一个长文"的循环——明确告诉用户
                    #   "任务过长建议新建会话"，并把所有当前 todo 状态告诉他。
                    #   把当前计数写回持久层，跨 turn 累计。
                    if conv_meta is not None:
                        conv_meta["auto_continue_count"] = auto_continue_count
                    _log(f"长任务模式：已超过 max_auto_continue={max_auto_continue}，停止自动续写")
                    try:
                        from .tools import task as _task_mod_for_cap
                        _cap_todos = _task_mod_for_cap._TODO_STORE or []
                        _cap_lines = []
                        for _t in _cap_todos:
                            _st = _t.get("status") or "pending"
                            if _st in ("pending", "in_progress"):
                                _cap_lines.append(f"- [ ] {( _t.get('content') or '').strip()[:80]}")
                        _cap_block = "\n".join(_cap_lines) if _cap_lines else "-（无未完成任务）"
                    except Exception:
                        _cap_block = "-（无法读取任务列表）"
                    emit({"type": "notice", "text":
                          f"⚠️ 自动续写已达上限（{auto_continue_count}/{max_auto_continue}），"
                          f"回答已暂停。建议：①新建会话分段处理；或②发「继续」手动接着写。\n"
                          f"当前未完成任务：\n{_cap_block}"})
                    emit({"type": "text", "text":
                          f"\n\n[已自动续写 {auto_continue_count} 次，达上限后停止。"
                          f"请发「继续」让 AI 接着写，或拆任务到新会话。]"})
                    # 不再 continue，自然落到收尾
                # ★ 收尾拦截（2026-09-25 主人"保证执行完所有任务才能停止"）：
                #   模型准备收尾了，但任务列表还挂着未完成项。
                #   旧行为 = 直接结束 + 提示用户"发『继续』" —— 把继续的负担丢给用户，
                #   主人反馈的"没完成任务就停了"就是这里。
                #   现在先给模型一次自纠机会：要么接着做完，要么把确实不必做的
                #   标成 completed/cancelled 再说总结。**只给一次**（下面有兜底），
                #   否则模型若反复输出总结就永远出不来。
                if turn_finish_reason != "length" and not _todo_wrapup_nudged:
                    _wrap_pending = []
                    try:
                        _ws = getattr(toolmod, '_TODO_STORE', []) or []
                        _wrap_pending = [t for t in _ws
                                         if isinstance(t, dict)
                                         and t.get("status") in ("in_progress", "pending")]
                    except Exception:
                        _wrap_pending = []
                    if _wrap_pending:
                        _todo_wrapup_nudged = True
                        _wp_lines = "\n".join(
                            "  - [ ] " + ((_t.get("content") or "").strip()[:80])
                            for _t in _wrap_pending[:8])
                        _log(f"收尾拦截：还有 {len(_wrap_pending)} 项未完成，要求模型处理后再收尾")
                        # ★ 出错必须吭声：让用户知道 AI 被要求接着做，而不是又卡住了
                        emit({"type": "notice", "text":
                              f"⏳ 回复本要收尾，但任务列表还有 {len(_wrap_pending)} 项未完成，"
                              f"已要求 AI 处理完再收尾。"})
                        messages.append({"role": "user", "content":
                            "【系统提醒】你准备收尾了，但任务列表里还有 "
                            + str(len(_wrap_pending)) + " 项未完成：\n" + _wp_lines + "\n"
                            "请二选一，**不要用文字解释代替行动**：\n"
                            "  ① 确实还没做完 → 立刻继续调用工具把它做完，做完再收尾；\n"
                            "  ② 其实已完成或不再需要 → 调用 TaskUpdate 把它标成 completed"
                            "（或说明为何取消），然后给出最终总结。\n"
                            "不要在没有实际行动的情况下重复一遍已有的总结。"})
                        continue
                # ★ 模型返回文字≠任务全做完：不自动标记完成，而是提醒用户哪些没完成。
                #   旧逻辑把 in_progress/pending 一律标 completed，导致回归测试还没跑完
                #   就显示 ✓（2026-09-24 截图反馈）。现在保留真实状态，让用户自己判断。
                try:
                    store = getattr(toolmod, '_TODO_STORE', [])
                    if store:
                        incomplete = [t for t in store
                                      if t.get("status") in ("in_progress", "pending")]
                        if incomplete:
                            names = "、".join(
                                (t.get("content", "?") or "?")[:24]
                                for t in incomplete[:5])
                            suffix = "…" if len(incomplete) > 5 else ""
                            emit({"type": "notice", "text":
                                  f"⚠️ 回答已完成，但有 {len(incomplete)} 项任务未完成："
                                  f"{names}{suffix}。可发送「继续」让 AI 接着做。"})
                            _log(f"检测到 {len(incomplete)} 项未完成任务，不自动标记完成")
                except Exception:
                    pass
                # ── 自动代码审查（对标 Cursor BugBot）：本轮有文件修改时，
                #    任务结束自动跑一次 quick 审查，问题直接作为提醒展示给用户，
                #    不依赖 AI 自己想起来调 CodeReview。config 可关。
                try:
                    if agent_cfg.get("auto_code_review", True) and _turn_edited_files:
                        _auto_code_review()
                except Exception as e:
                    _log(f"自动代码审查失败（不影响主流程）: {e}")
                # ── lint 复检：把"AI 将尝试自动修复"那句许诺兑现掉（如实回报结果）──
                try:
                    _verify_lint_fix()
                except Exception as e:
                    _log(f"lint 复检失败（不影响主流程）: {e}")
                # ── 测试复检：改了源码却没跑过测试时说清"结论未经验证"──
                try:
                    _verify_tests_ran()
                except Exception as e:
                    _log(f"测试复检失败（不影响主流程）: {e}")
                _emit_done(assistant_content)
            return _stash_notices(produced)
    _log(f"达到最大轮次 {max_turns}，结束循环")
    # ★ 自动标记未完成任务为中断状态，让用户看到哪些没做完
    try:
        pending_tasks = getattr(toolmod, '_TODO_STORE', [])
        if pending_tasks:
            changed = False
            for t in pending_tasks:
                if t.get("status") in ("in_progress", "pending"):
                    t["status"] = "pending"
                    t["_interrupted"] = True
                    changed = True
            if changed:
                emit({"type": "todo_update", "todos": list(pending_tasks)})
    except Exception:
        pass  # never block the main flow
    final_text = "".join(full_text)
    if not final_text:
        final_text = _force_summary(messages, helper_cfg, max_tokens, mid, emit, abort_check)
        if final_text:
            produced.append({"role": "assistant", "content": final_text})
        else:
            final_text = _summarize_tools(produced)
            emit({"type": "text", "text": final_text})
    # 达到最大轮次时提示用户
    emit({"type": "notice", "text": f"⚠️ 已达到最大执行轮次（{max_turns} 轮），任务可能未完成。你可以发送「继续」让 AI 接着完成剩余工作。"})
    # ★ 这个分支同样要把 lint 的账结清：撞上限时模型很可能**正是修到一半**，
    #   此时"还有语法错误"的信息对用户最要紧 —— 否则他以为任务只是没做完，
    #   而实际上留下了一批编译不过的文件。
    try:
        _verify_lint_fix()
    except Exception as e:
        _log(f"lint 复检失败（不影响主流程）: {e}")
    # 如果最后一轮被截断，也提示
    if len(produced) > 0 and turn_finish_reason == "length":
        emit({"type": "notice", "text": "⚠️ 回答已达到输出长度上限，内容可能被截断。你可以发送「继续」让 AI 接着说。"})
    _emit_done(final_text)
    return _stash_notices(produced)


def _run_hooks(hooks, project_dir, emit, ctx):
    """Run user-defined lifecycle hooks (shell commands) at agent boundaries.

    Hooks are opt-in and explicitly configured under ``config.hooks``. They are
    strictly non-fatal: any error, timeout, or non-zero exit becomes a notice and
    never blocks or breaks the main agent flow. ``ctx`` carries context such as the
    edited file path so hook commands can reference it via env if they wish.
    """
    if not hooks:
        return
    import subprocess as _sp
    for h in hooks:
        if not isinstance(h, dict):
            continue
        cmd = h.get("run")
        if not cmd:
            continue
        name = h.get("name") or cmd
        timeout = int(h.get("timeout", 30))
        try:
            _log(f"[hooks] running {name}: {cmd}")
            r = _sp.run(cmd, shell=True, cwd=project_dir, capture_output=True,
                        text=True, timeout=timeout, encoding="utf-8", errors="replace")
            out = (r.stdout or "").strip()[:1500]
            if r.returncode == 0:
                emit({"type": "notice", "text": f"🪝 Hook「{name}」完成" + (f"：{out}" if out else "")})
            else:
                emit({"type": "notice", "text": f"⚠️ Hook「{name}」返回非零 {r.returncode}：{(r.stderr or '').strip()[:300]}"})
        except _sp.TimeoutExpired:
            emit({"type": "notice", "text": f"⚠️ Hook「{name}」超时（>{timeout}s），已跳过"})
        except Exception as e:
            emit({"type": "notice", "text": f"⚠️ Hook「{name}」执行异常：{_friendly_error(e)}"})


def run_agent(new_user, history, project_dir, config, emit,
              permission_callback, abort_check=None, conv_id="", plan_callback=None,
              balance_watch=None, inject_poll=None, produced_out=None, turn_id="",
              is_continue=False, conv_meta=None):
    """Public entry — wraps the inner loop with a DSH-style run trace.

    This is the "Harness" in the DSH formula ``Agent = Model + Harness``:
    it creates a :class:`TraceRecorder`, runs the inner agent loop, and always
    persists the trajectory in a ``finally`` block so that **every** run —
    completed, aborted, or errored — is traceable ("Every run is traceable").

    inject_poll: 见 _run_agent_inner 的说明（插话/追加对话，默认 None = 不支持）。
    produced_out: 可选共享容器（list）。传入后异常时调用方仍能拿到已产出的消息
                  （server 后台任务用：跑了几十轮的任务崩了不至于整段丢失）。

    conv_meta: ★ 2026-09-24 完美项目修：可选 dict 引用。loop.py 会原地读写
              ``auto_continue_count``，跨 turn 累计（修 Bug #4）。
              调用方传 ``conv`` dict 进来即可，收尾前最后把它写盘。
              不传就走旧行为（每次 turn 重置）。
    """
    run_id = uuid.uuid4().hex[:12]
    user_text = (new_user or {}).get("content", "")
    trace = harness.TraceRecorder(conv_id, config, user_text=user_text, run_id=run_id)
    # 实时观测（2026-09-23）：登记运行中状态 + tap 住 emit 流拿"工具正在执行"
    # 事件。旁路逻辑，观测层故障不影响本次 run（observability 内部全兜底）。
    from . import observability as _obs
    _obs.register(conv_id, trace, turn_id=turn_id)
    emit = _obs.wrap_emit(conv_id, emit)
    # handoff 落盘用的消息容器：优先复用 produced_out（异常时调用方仍拿得到的
    # 那份），否则自己兜一份。异常分支里 produced 可能未绑定，必须提前备好。
    _handoff_msgs = produced_out if produced_out is not None else []
    try:
        produced = _run_agent_inner(
            new_user, history, project_dir, config, emit,
            permission_callback, abort_check=abort_check, conv_id=conv_id,
            plan_callback=plan_callback, trace=trace, balance_watch=balance_watch,
            inject_poll=inject_poll, produced_out=produced_out, turn_id=turn_id,
            is_continue=is_continue, conv_meta=conv_meta,
        )
        _handoff_msgs = produced
        if trace.status == "running":
            trace.set_status("done")
        return produced
    except Exception:
        trace.set_status("error")
        raise
    finally:
        # ★ Handoff 自动交接（2026-09-23）：无论正常结束/中断/出错都写。
        #   纯寒暄轮次（无工具调用且文本产出少）由 write_handoff 内部跳过，
        #   不会用废话覆盖上一次有价值的交接。旁路逻辑，失败不影响本次运行。
        try:
            session_state.write_handoff(project_dir, user_text, _handoff_msgs,
                                        status=trace.status)
        except Exception:
            pass
        try:
            trace.finish()
        except Exception:
            pass


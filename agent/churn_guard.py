"""churn_guard —— 「近似重复调用」的软熔断（第 1.5 道防线）。

═══ 为什么需要它（2026-09-23 实测，可复现）═══

`loop.py` 里已有一个**精确**熔断：连续 ≥3 次 `(工具名 + 完整参数)` 完全相同时，
截短输出并强制换策略。签名算法是：
```python
name + "::" + json.dumps(args, sort_keys=True)[:500]
```
它挡得住"同一条命令原样重试"，但**完全挡不住参数微变的循环**。
实跑演示（4 次分片读同一个文件）：

    Read(offset=1)   → 签名累计 = 1  放过
    Read(offset=50)  → 签名累计 = 1  放过
    Read(offset=80)  → 签名累计 = 1  放过
    Read(offset=120) → 签名累计 = 1  放过
    结论：4 次近似重复读取，熔断计数最多只到 1 → 一次都不会触发

模型只要每次把 `offset` 挪一点，就能**无限 churn 下去**，每轮都真烧 token、
真占用轮次。而现有的兜底（单次成本上限 / 轮次上限 / 硬上限 300 轮）都是
**钝的后备**：它们最终会拦住，但代价是让模型先白跑几百轮，用户全程只看到
"它一直在读文件"却不知道钱在烧。系统提示词第 10 条虽然写了
「探索要有收敛意识」，但那**只是建议**——模型无视时没有任何反馈，
正是"写下来却没人验证"的老问题。

═══ 设计：归一化到"工具家族 + 主目标" ═══

思路是把签名从"完整参数"降维成**语义目标**：保留"在动哪个东西"，
丢掉"分页/切片/微调"这类噪声参数。

  · Read  / Edit / Write → 主目标 = `path`
  · Grep / Glob          → 主目标 = `pattern`（+ subpath 若很短）
  · Bash                 → 主目标 = `command` 归一化后的前 N 字符
                              （压掉数字：`sed -n '1,50p'` 与 `'50,100p'`
                               归一成同一个目标）
  · 其它                 → 回退到"完整参数哈希"，即退化为精确熔断

═══ 两档阈值：先提醒，后截断 ═══

为什么不一上来就硬截断：分片读大文件本身是**正当行为**（提示词第 9 条还
专门教模型用 offset/limit 分页读）。若第 3 次就硬砍，会误伤正常分页。
所以分两档：

  · `WARN_AT = 5`：连续 5 次同一目标 → 注入「收敛提醒」附在工具结果后
    （温和，不动内容），让模型有机会自己回正。
  · `HARD_AT = 8`：仍未收敛 → 升级为截断 + 明确要求换策略。

实测参考：一个正常的大文件分片读通常 2-4 次就该读完；到 5 次还在同一
文件上打转，基本可以判定为无效 churn。

═══ 与精确熔断的关系 ═══

**互补，不替代**。两道防线的分工：
  · 精确熔断：抓"完全原样重试"（最快、第 3 次就动手）
  · 本模块  ：抓"换汤不换药"（第 5/8 次才动手，因为容错窗口要更大）
两者计数各自独立，命中任意一个都会给模型施压。
"""

import json
import re

# 连续多少次同一目标 → 软提醒（不截断内容，只追加收敛提示）
WARN_AT = 5
# 连续多少次同一目标 → 硬截断 + 强制换策略
HARD_AT = 8

# Bash 命令归一化时保留的字符数
_BASH_TARGET_CHARS = 80

# 归一化目标里要抹掉的"分页/切片噪声"参数。
# 这些参数变了不代表换了目标——它只是同一件事的另一个切片。
_PAGINATION_KEYS = {
    "offset", "limit", "start", "end", "start_line", "end_line",
    "from", "to", "begin", "first", "last", "head", "tail",
    "page", "per_page", "skip", "take", "count",
}

# 各工具取哪个参数当作"主目标"
#
# ★ 2026-09-23 重要边界：**只对"探索/读取"类工具启用**本防线。
#   绝不能把 Edit / Write / MultiEdit 纳进来 —— 它们的目标参数只有 path，
#   而"对同一个文件改 5 处"是完全正当的编辑行为（大重构常这样），
#   按 path 计数会把正常编辑误判成 churn（实测：Edit 同文件第 5 次就误报）。
#   判据是：**重复做这件事是否可能毫无进展**。
#     · Read/Grep/Glob 重复 → 拿到的还是那些信息，确实无进展 → 该管
#     · Edit/Write   重复 → 每次都在改文件，本身就在推进 → 不该管
_TARGET_KEYS = {
    "Read": ("path", "file_path", "filepath"),
    "Grep": ("pattern", "query"),
    "Glob": ("pattern", "glob"),
    "SearchCodebase": ("query", "pattern"),
    "WebFetch": ("url",),
    "WebSearch": ("query",),
}

# 这些工具**永不参与**本防线（写操作 = 有进展，不会被判 churn）。
# 显式列出而不是"靠 _TARGET_KEYS 里没有来实现"，是为了让意图可读、
# 也防止后人好心把 Edit 加进 _TARGET_KEYS 又把误报带回来。
_NEVER_GUARD = {
    "Edit", "MultiEdit", "Write", "DeleteFile", "MoveFile", "CopyFile",
    "GitCommit", "TaskUpdate", "TodoWrite", "Memory", "Skill", "SubAgent",
    "ImageGen", "Plan",
}


def _norm_text(s, strip_digits=True):
    """文本归一化：去多余空白、可选抹掉数字。"""
    s = str(s or "")
    s = re.sub(r"\s+", " ", s).strip()
    if strip_digits:
        # 数字换成占位符：`sed -n '1,50p'` 与 `'50,100p'` 归一为同一形态。
        # 这一步是"抓参数微变"的关键——分片读的差别几乎全在数字上。
        s = re.sub(r"\d+", "#", s)
    return s


def target_of(name, args):
    """算出一次工具调用的"语义目标"标识。返回 None 表示无法归一（不参与本防线）。

    返回形如 `Read::src/app.py` 或 `Bash::sed -n '#'p'|'#'p' f.txt`。
    """
    if not name:
        return None
    if name in _NEVER_GUARD:
        # 写操作/状态变更类：每次都在推进，重复是正常的 → 永不参与
        return None
    if not isinstance(args, dict):
        return None

    # Bash / 终端类：目标 = 归一化后的命令（抹数字 → 抓住"同一命令换切片"）
    if name in ("Bash", "Terminal", "RunCommand"):
        cmd = args.get("command") or args.get("cmd") or args.get("script") or ""
        if not cmd:
            return None
        return f"{name}::{_norm_text(cmd)[:_BASH_TARGET_CHARS]}"

    # 其余：按工具取主目标参数
    keys = _TARGET_KEYS.get(name)
    if keys:
        for k in keys:
            v = args.get(k)
            if isinstance(v, str) and v.strip():
                return f"{name}::{_norm_text(v, strip_digits=False)}"
        # 声明的目标参数一个都没给 → 不肯归一，交给精确熔断去管
        return None

    return None


def _fingerprint(args):
    """对"有没有实质变化"做判断用的指纹：剔除分页类参数后的剩余参数。"""
    if not isinstance(args, dict):
        return ""
    rest = {k: v for k, v in args.items() if k not in _PAGINATION_KEYS}
    try:
        return json.dumps(rest, sort_keys=True, ensure_ascii=False, default=str)[:300]
    except Exception:
        return "?"


class ChurnGuard:
    """有状态的连续 churn 检测器（每次 run_agent 新建一个实例）。

    状态不放在模块级全局：多个会话/子 Agent 并发时，全局状态会互相污染
    （项目已有过同类教训——`_TODO_STORE` 的 scope 问题）。
    """

    def __init__(self, warn_at=WARN_AT, hard_at=HARD_AT):
        self.warn_at = max(2, int(warn_at or WARN_AT))
        self.hard_at = max(self.warn_at + 1, int(hard_at or HARD_AT))
        self._target = None
        self._count = 0
        self._fp = ""

    def observe(self, name, args):
        """喂一次工具调用。返回 (level, info)：

          level = ""      不作声（还没到阈值）
                  "warn"  软提醒：追加收敛提示
                  "hard"  硬截断：截短输出 + 强制换策略
        info  = {"target","count","hard_at"} —— **只要这次调用参与了本防线就一定返回**，
                level 为空时也不例外。调用方需要能看见"当前计数到几了"，
                否则无法区分"刚计数到 1"和"这条根本没参与"（`None` 会被误当成 0）。
                完全不参与（无法归一）时返回 None。
        """
        tgt = target_of(name, args)
        if tgt is None:
            # 不参与本防线 → 顺手把连续链断掉（中间夹了别的事）
            self._target, self._count = None, 0
            return "", None

        fp = _fingerprint(args)
        if tgt == self._target:
            self._count += 1
            self._fp = fp
        else:
            self._target, self._count, self._fp = tgt, 1, fp

        info = {"target": tgt, "count": self._count, "hard_at": self.hard_at}
        if self._count >= self.hard_at:
            return "hard", info
        if self._count >= self.warn_at:
            return "warn", info
        return "", info

    def reset(self):
        """显式重置（例如模型换了目标、或一轮结束后）。"""
        self._target, self._count, self._fp = None, 0, ""


def warn_text(target, count):
    """软提醒文案：温和、给方向，不指责。"""
    return (f"\n\n💡 [收敛提醒] 你已经连续 {count} 次在同一个目标上打转：`{target}`。\n"
            "如果这些调用拿到的信息已经足够回答问题，请**立即停止调用工具、直接输出中文总结**；\n"
            "如果还不够，请换一个**真正不同**的角度（换文件 / 换关键词 / 用 SearchCodebase 语义搜索），"
            "而不是继续在同一个文件上挪偏移量。")


def hard_text(target, count):
    """硬截断文案：明确、给可执行步骤。"""
    return (f"\n\n⛔ [系统熔断·近似重复] 你已经连续 {count} 次在同一个目标上打转：`{target}`，"
            "继续下去没有意义。必须立即改变策略：\n"
            "1. 若信息已足够 → 直接输出最终中文总结，停止调用工具；\n"
            "2. 需要看别处 → 换文件或换关键词，不要在同一目标上继续挪分页参数；\n"
            "3. 找不到 → 如实说明「没找到」，不要靠反复重试碰运气。")

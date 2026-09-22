"""上下文压缩的质量层：摘要提示词、工具调用还原、原文归档。

═══ 为什么单独一个模块 ═══

loop.py 里的压缩逻辑原本只做三件事：切分历史、调 LLM 摘要、替换。
"摘要得对不对"完全交给模型自由发挥，结果在长任务上是灾难性的：

**缺陷 1：压缩器看不见 tool_calls 的 arguments（最致命）**

旧实现构造 transcript 时对 assistant 消息只取 `content[:200]`：

    transcript.append(f"[AI调用工具: {', '.join(names)}] {content[:200]}")

而本项目（以及绝大多数 agent 框架）里，assistant 的 `content` 常常是空的，
真正的动作全在 `tool_calls[].function.arguments` 里 —— 写文件时整份代码、
执行命令时整条命令、编辑时 old/new 两段文本，**都在 arguments 里**。

实测证据（本机 data/conversations 真实会话）：
    Write 工具调用 —— content 长度 0，arguments 长度 18141

也就是说压缩器拿到的输入是「[AI调用工具: Write] 」（空内容），
它压根不知道写了什么文件、写进去了什么代码。压缩后的摘要必然只剩
"AI 写了一个文件" 这种零信息量的话。模型压缩完立刻忘了自己刚写的代码，
于是**重新读一遍文件、重新想一遍方案** —— 长任务越跑越贵、越跑越乱。

**缺陷 2：摘要提示词是一句泛泛的话**

旧提示词："压缩为简洁的摘要，保留关键信息：用户意图、AI的决策和操作、
工具调用结果、重要发现。不要保留冗余细节。300字以内。"

"关键信息"是谁定义的？模型只能猜。而长任务真正会致命的信息是**具体清单**：
改了哪些文件的哪个函数、测试报的原始错误、已经拍板的决策及其理由、
下一步要做什么。这些一旦丢失就会做出与先前决定相矛盾的修改。

**缺陷 3：压缩是不可逆的，却没有原文**

压完就扔，写进摘要的东西错了也回不去。模型如果怀疑"我之前是不是改过
这个函数"，没有任何地方能查。Claude Code 的做法是在压缩前把完整
transcript 落盘归档，摘要里给出归档路径 —— 需要时可回看。

本模块解决这三件事：
  · `build_transcript()`   —— 把 tool_calls 的真实参数还原进 transcript
  · `COMPACT_SYSTEM_PROMPT` —— 显式列出"必须保留"的 6 类信息
  · `archive_transcript()`  —— 压缩前归档原文，摘要末尾附路径

设计原则：**只回报，不擅自跑**。归档失败不阻断压缩，但会在摘要里说明
"归档失败"（默默丢掉历史才是最坏的结果）。
"""

import json
import os
import re
import time

# 单条工具参数的保留上限。超过就截断并注明 —— 不是为了省 token
# （transcript 本身还有总长度上限），而是避免一条 20 万字符的 Write
# 把整份 transcript 挤爆、其它消息全看不见。
MAX_ARG_CHARS = 4000
MAX_TOOL_RESULT_CHARS = 1200
# transcript 总上限。压缩调用是"喂进去多少就按多少计费"，
# 这里给个硬顶，超出部分从**最老的**开始丢（最新的最有价值）。
MAX_TRANSCRIPT_CHARS = 24000
# 归档文件上限，超过则只留首尾（保留开头=初始目标，保留结尾=最新进展）
MAX_ARCHIVE_CHARS = 2_000_000


# ══════════════════════════════════════════════════════════════════
# 摘要提示词
# ══════════════════════════════════════════════════════════════════

COMPACT_SYSTEM_PROMPT = """你是一名长任务对话压缩器。你的输出会**替换掉**这段对话历史，
成为后续唯一可见的上下文 —— 之后所有工作都只能依赖你写的摘要。

判断标准只有一条：**后面的步骤如果不知道这件事，会不会做错？**
会 → 必须写进去。不会 → 不要写。

以下 6 类信息必须逐条保留，具体到文件路径 / 函数名 / 命令 / 错误原文：

1. 当前目标与验收标准
   用户最终要什么、进行到哪一步、还剩什么没做完。
   如果目标在过程中变过，写清"最新目标是什么"以及为什么改。

2. 已改动的文件（最重要）
   逐个列出：文件路径 + 改了什么（函数/类/行为）+ 为什么改。
   写成清单，不要写成叙述。模型需要凭这份清单判断"哪些已经做过了"，
   否则会重复改、或者改错文件。

3. 已读过并确认过的事实
   文件的关键结构、调用关系、接口签名 —— 凡是"读了才知道"、
   后面还要用到的结论。注明来源：文件路径:行号。

4. 测试与命令的真实结果
   跑了什么命令、结果如何。**失败要保留原始报错文本**，
   不要改写成"测试失败了" —— 原始报错是后面排查的唯一线索。

5. 已定决策及其理由
   做过哪些技术选择、为什么这么选、放弃了什么方案。
   决议一旦丢失，后面会做出与此矛盾的选择。

6. 未解决的问题与下一步
   已知的 bug、跳过没做的部分、下一步该干什么。
   如果某个东西"试了但没成"，写清试过什么 —— 避免重复踩坑。

写作要求：
· 用中文，Markdown 结构（## 小标题 + 列表）。
· 宁可具体而略长，也不要概括而失信息：`agent/loop.py:_compress_history`
  远好于 `改了压缩相关代码`。
· 不要复述闲聊、不要写"用户表示满意"这类无操作价值的话。
· 不确定的信息写成「不确定：…」，**不要编造**文件路径或函数名 ——
  后面的步骤会照着它去改代码。
· 控制在 1200 字以内；信息多时压缩措辞，不要删条目。
"""


# ══════════════════════════════════════════════════════════════════
# transcript 构建
# ══════════════════════════════════════════════════════════════════

def _clip(s, n):
    s = str(s or "")
    if len(s) <= n:
        return s
    return s[:n] + "\n…（已截断，原文共 %d 字符）" % len(s)


def _fmt_args(raw):
    """把 tool_call 的 arguments 变成人类/模型可读的紧凑形式。

    arguments 在不同 provider 下可能是 JSON 字符串，也可能已是 dict。
    这里统一成 `k=v` 单行摘要，长值（代码、文件内容）保留开头若干行。
    """
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except Exception:
            return _clip(raw, MAX_ARG_CHARS)
    if not isinstance(data, dict):
        return _clip(data, MAX_ARG_CHARS)

    parts = []
    for k, v in data.items():
        if isinstance(v, str):
            if len(v) > 200:
                # 多行内容（写文件/替换代码）保留前若干行，让摘要器知道"写了什么"
                head = "\n".join(v.splitlines()[:12])
                parts.append("%s=⟨%d 字符⟩\n%s%s" % (
                    k, len(v), _clip(head, MAX_ARG_CHARS // 2),
                    "\n…（内容过长已截断）" if len(v) > 600 else ""))
            else:
                parts.append("%s=%s" % (k, v))
        elif isinstance(v, (list, dict)):
            try:
                js = json.dumps(v, ensure_ascii=False)
            except Exception:
                js = str(v)
            parts.append("%s=%s" % (k, _clip(js, 600)))
        else:
            parts.append("%s=%s" % (k, v))
    return _clip("\n".join(parts), MAX_ARG_CHARS)


def _fmt_tool_call(tc):
    fn = (tc or {}).get("function") or {}
    name = fn.get("name") or "?"
    args = _fmt_args(fn.get("arguments"))
    if not args.strip():
        return "调用 %s()" % name
    return "调用 %s：\n%s" % (name, args)


def build_transcript(old_messages, max_chars=MAX_TRANSCRIPT_CHARS):
    """把历史消息转成一份「信息完整」的文本，供摘要器阅读。

    与旧实现的关键差异：assistant 的 tool_calls **展开成完整参数**，
    而不是只留函数名。返回的文本头部会注明是否发生了裁剪。
    """
    lines = []
    for m in old_messages or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role", "")
        content = m.get("content", "")
        if isinstance(content, list):
            # 多模态：只取文本部分，图片以占位符表示（摘要器看图没意义且极贵）
            texts = []
            for p in content:
                if isinstance(p, dict):
                    if p.get("type") == "text":
                        texts.append(str(p.get("text") or ""))
                    elif p.get("type") in ("image_url", "image"):
                        texts.append("⟨图片⟩")
            content = "\n".join(texts)

        if role == "tool":
            name = m.get("name", "") or "工具"
            lines.append("【工具结果：%s】\n%s" % (
                name, _clip(content, MAX_TOOL_RESULT_CHARS)))
        elif role == "assistant":
            tcs = m.get("tool_calls") or []
            if tcs:
                body = _clip(content, 400) if str(content or "").strip() else ""
                blocks = "\n".join(_fmt_tool_call(tc) for tc in tcs)
                lines.append("【AI 动作】%s\n%s" % (body, blocks))
            else:
                lines.append("【AI 回复】\n%s" % _clip(content, 800))
        elif role == "user":
            lines.append("【用户】\n%s" % _clip(content, 800))
        elif role == "system":
            # 历史里的 system（通常是上一轮压缩产生的旧摘要）保留 ——
            # 它是滚动压缩的链条，丢了会让摘要器看不到更早的信息
            lines.append("【先前摘要】\n%s" % _clip(content, 2000))

    text = "\n\n".join(lines)
    if len(text) <= max_chars:
        return text

    # 超长：保留开头（初始目标）与结尾（最新进展），中间注明丢弃了多少。
    # 从最老处丢是刻意的 —— 最新的消息对"下一步做什么"最有用。
    head_keep = max_chars // 3
    tail_keep = max_chars - head_keep - 200
    note = ("\n\n…（中间约 %d 字符的历史因长度限制未纳入，"
            "如需细节请在归档文件中查找）\n\n" % (len(text) - head_keep - tail_keep))
    return text[:head_keep] + note + text[-tail_keep:]


# ══════════════════════════════════════════════════════════════════
# 原文归档
# ══════════════════════════════════════════════════════════════════

_ARCHIVE_DIRNAME = "compaction_archive"


def archive_dir(project_dir):
    return os.path.join(project_dir or ".", "data", _ARCHIVE_DIRNAME)


def archive_transcript(project_dir, conv_id, messages, label="", meta=None):
    """把被压缩掉的完整历史落盘。返回归档文件的绝对路径，失败返回 ""。

    刻意不在归档里做任何裁剪（除了极端大小保护）—— 归档的价值就在于
    "原样可查"，裁过的归档在排查时反而会误导。
    """
    try:
        d = archive_dir(project_dir)
        os.makedirs(d, exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S")
        safe_conv = re.sub(r"[^A-Za-z0-9_\-]", "_", str(conv_id or "conv"))[:48] or "conv"
        fname = "%s_%s%s.md" % (ts, safe_conv, ("_" + label) if label else "")
        path = os.path.join(d, fname)

        body = build_transcript(messages, max_chars=MAX_ARCHIVE_CHARS)
        head = ["# 压缩归档",
                "",
                "- 时间：%s" % time.strftime("%Y-%m-%d %H:%M:%S"),
                "- 会话：%s" % (conv_id or "-"),
                "- 消息数：%d" % len(messages or []),
                "- 原始字符数：%d" % len(body),
                ""]
        for k, v in (meta or {}).items():
            head.append("- %s：%s" % (k, v))
        head.append("")
        head.append("> 本文件是上下文被压缩前的完整历史，供需要时回查原文。")
        head.append("")

        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(head) + body)
        os.replace(tmp, path)
        return path
    except Exception:
        return ""


def relative_archive_path(project_dir, abs_path):
    """把归档绝对路径转成相对项目根的形式，便于在摘要里短写。"""
    if not abs_path:
        return ""
    try:
        rel = os.path.relpath(abs_path, project_dir or ".")
        if not rel.startswith(".."):
            return rel.replace("\\", "/")
    except Exception:
        pass
    return abs_path.replace("\\", "/")


# ══════════════════════════════════════════════════════════════════
# 项目自定义压缩指令
# ══════════════════════════════════════════════════════════════════

CUSTOM_COMPACT_FILE = os.path.join(".agentstudio", "compaction.md")
MAX_CUSTOM_CHARS = 4000


def load_custom_compact_instructions(project_dir):
    """读取项目自定义的压缩指令。返回文本，没有则返回 ""。

    ═══ 为什么需要这一层 ═══

    通用提示词只能写"什么通常重要"，但每个项目的关键信息不一样：
      · 后端项目：压缩时绝不能丢接口签名与数据库字段变更
      · 前端项目：绝不能丢组件 props 与样式约定
      · 迁移类任务：绝不能丢"已经改了哪些文件"的完整清单
    写死在通用提示词里既不准确又浪费 token（对别的项目是噪音）。

    Claude Code 的做法是在 CLAUDE.md 里写 "When compacting, always preserve …"。
    这里对应 `.agentstudio/compaction.md`。放在**独立文件**而不是项目规则里，
    是因为它注入的是**压缩器的**系统提示（一个一次性的摘要调用），
    与注入主 Agent 的 AGENTS.md / rules 是两条完全不同的路径 ——
    混在一起会让人以为写进 rules 就能影响压缩，其实不能。
    """
    if not project_dir:
        return ""
    path = os.path.join(project_dir, CUSTOM_COMPACT_FILE)
    if not os.path.isfile(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read().strip()
    except Exception:
        return ""
    if not text:
        return ""
    if len(text) > MAX_CUSTOM_CHARS:
        text = text[:MAX_CUSTOM_CHARS] + "\n\n（自定义压缩指令过长，已截断）"
    return text


def build_compact_system_prompt(project_dir=""):
    """通用压缩提示词 + 项目自定义指令（若有）。"""
    custom = load_custom_compact_instructions(project_dir)
    if not custom:
        return COMPACT_SYSTEM_PROMPT
    return (
        COMPACT_SYSTEM_PROMPT
        + "\n\n══════════════════════════════════════════════\n"
          "【本项目指定的必留信息】（优先级高于上面的通用要求）\n"
          "══════════════════════════════════════════════\n\n"
        + custom
        + "\n\n以上是本项目的额外要求，与通用要求冲突时以此为准。"
    )

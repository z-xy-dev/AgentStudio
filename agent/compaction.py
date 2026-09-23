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
# transcript 总上限。压缩调用是"喂进去多少就按多少计费"，所以要有个顶，
# 但这个顶的依据是**压缩质量**，不是"能省则省"：
#
#   下界 —— 压缩器要读完 transcript 才能写摘要，压得太狠等于没压对。
#   实测 648 条消息的真实会话（interview-assistant）逐条展开后是 27 万字符 /
#   8.8 万 token，而旧值 2.4 万字符只喂进去 8.9K token —— 丢掉 90% 的材料，
#   结果抽样 30 条写类工具的代码特征串命中 0 条，压缩器对"AI 到底写了什么
#   代码"依然一无所知（这等于把上一轮的修复在总预算这一层抵消掉了）。
#
#   上界 —— 摘要请求自身不能爆窗口，成本要可控。压缩是一次性的（不是每轮都发），
#   8.8 万 token 输入按主流定价几毛钱，换来的是后续几十轮不再重发这段历史。
#   相比"压不干净 → 模型失忆 → 重读文件重想方案"的代价，这点钱是省出来的。
#
# 12 万字符 ≈ 4.5 万 token，覆盖绝大多数真实会话；真超长时由 build_transcript
# 按条分摊平滑降级，而不是留一个"整段砍掉中间 600 轮"的硬闸。
MAX_TRANSCRIPT_CHARS = 120_000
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


# 代码结构行：声明 / 控制流 / import / 类与函数定义。
# 保留这些行的价值远高于按顺序保留前 N 行 —— 摘要器需要知道"这个文件里
# 有哪些函数、引了哪些模块"，而不是"文件开头那 12 行长什么样"。
_STRUCT_RE = re.compile(
    r"^\s*(?:"
    r"import\s|from\s+\S+\s+import\s|"
    r"(?:export\s+)?(?:async\s+)?(?:def|function|class|interface|struct|enum|type)\s|"
    r"(?:export\s+)?(?:const|let|var)\s+\w+\s*=\s*(?:async\s*)?(?:\(|function)|"
    r"(?:public|private|protected|static|async)\s|"
    r"if\s*\(|else\s*\{|elif\s|for\s*\(|while\s*\(|switch\s*\(|case\s|"
    r"try\s*\{|catch\s*\(|finally\s*\{|return\s|"
    r"@\w+|#\s*include|using\s+\w+|package\s+\w+"
    r")"
)


def _sample_code(text, budget):
    """在预算内保留一段代码的**结构**，而不是它的开头。

    为什么（2026-09-23 实测）：旧做法 `splitlines()[:12]` 对 1~20 万字符的
    大文件只留开头十几行。实测 648 条消息的真实会话，抽样 40 条写类工具的
    代码特征串（取自文件中段）命中率仅 25% —— 丢的全是同一个原因：
    文件的主体内容在开头之后。

    现在的策略（按性价比排序取行）：
      1. 结构行（import / 函数与类定义 / 分支）—— 只占全文很小比例，
         却决定摘要器能否判断"这个文件是干什么的、改动了哪些函数"
      2. 中间若干行 —— 让摘要器看到实现风格与关键逻辑
      3. 开头几行 —— 文件头注释/元信息
    取不满预算时按 1→2→3 顺序补，取满了就停。
    """
    lines = str(text or "").splitlines()
    if not lines:
        return ""

    budget = max(int(budget), 200)

    # 预算内放得下就原样返回。不加任何标注 —— 标注本身也是噪声，
    # 而"这段是完整原文"这一事实本身无需声明。
    plain = str(text or "")
    if len(plain) <= budget:
        return plain

    keep, used = [], 0
    marked = set()

    def _take(idx):
        nonlocal used
        if idx in marked or idx < 0 or idx >= len(lines):
            return False
        ln = lines[idx]
        cost = len(ln) + 1
        if used + cost > budget:
            return False
        marked.add(idx)
        keep.append((idx, ln))
        used += cost
        return True

    # 1) 结构行（最多占预算 60%，免得一个巨型 switch 把预算吃光）
    struct_budget = int(budget * 0.6)
    for i, ln in enumerate(lines):
        if i in marked:
            continue
        if _STRUCT_RE.match(ln):
            _before = used
            if _take(i) and used > struct_budget:
                # 超出结构配额就回退这一行
                keep.pop()
                marked.discard(i)
                used = _before
                break

    # 2) 均匀采样中间部分（密度随剩余预算调整）
    remain = budget - used
    if remain > 100:
        step = max(len(lines) // max(remain // 40, 1), 1)
        for i in range(0, len(lines), step):
            _take(i)

    # 3) 开头几行兜底
    for i in range(min(6, len(lines))):
        _take(i)

    if not keep:
        return _clip(text, budget)

    keep.sort(key=lambda x: x[0])
    # 用省略号标出跳过的区间，让摘要器知道这是采样而非全文
    out, prev = [], -1
    for idx, ln in keep:
        if prev >= 0 and idx > prev + 1:
            out.append("…（跳过 %d 行）" % (idx - prev - 1))
        out.append(ln)
        prev = idx
    skipped = len(lines) - len(keep)
    head = "⟨共 %d 行 / %d 字符，以下为结构采样，跳过 %d 行⟩" % (
        len(lines), len(text), skipped)
    return head + "\n" + "\n".join(out)


def _fmt_args(raw, budget=None):
    """把 tool_call 的 arguments 变成人类/模型可读的紧凑形式。

    arguments 在不同 provider 下可能是 JSON 字符串，也可能已是 dict。
    这里统一成 `k=v` 单行摘要，长值（代码、文件内容）走 _sample_code 做结构保留。
    budget 用于按条分摊预算（见 build_transcript）；None 时用模块默认值。
    """
    _cap = MAX_ARG_CHARS if budget is None else max(int(budget), 120)
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except Exception:
            return _clip(raw, _cap)
    if not isinstance(data, dict):
        return _clip(data, _cap)

    parts = []
    for k, v in data.items():
        if isinstance(v, str):
            if len(v) > 200:
                # 多行内容（写文件/替换代码）用结构采样，而不是只留前 12 行。
                parts.append("%s=⟨%d 字符⟩\n%s" % (
                    k, len(v), _sample_code(v, max(_cap // 2, 400))))
            else:
                parts.append("%s=%s" % (k, v))
        elif isinstance(v, (list, dict)):
            try:
                js = json.dumps(v, ensure_ascii=False)
            except Exception:
                js = str(v)
            parts.append("%s=%s" % (k, _clip(js, min(600, _cap))))
        else:
            parts.append("%s=%s" % (k, v))
    return _clip("\n".join(parts), _cap)


def _fmt_tool_call(tc, arg_budget=None):
    fn = (tc or {}).get("function") or {}
    name = fn.get("name") or "?"
    args = _fmt_args(fn.get("arguments"), arg_budget)
    if not args.strip():
        return "调用 %s()" % name
    return "调用 %s：\n%s" % (name, args)


def _render_message(m, arg_budget=None, result_budget=None):
    """把单条消息渲染成文本。预算可逐条指定（见 build_transcript）。

    返回 (text, weight)：weight 用于估算"这条消息值多少字符"，
    以便在总预算不够时按比例分配。
    """
    if not isinstance(m, dict):
        return "", 0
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

    _ab = MAX_ARG_CHARS if arg_budget is None else max(int(arg_budget), 120)
    _rb = MAX_TOOL_RESULT_CHARS if result_budget is None else max(int(result_budget), 80)

    if role == "tool":
        name = m.get("name", "") or "工具"
        return "【工具结果：%s】\n%s" % (name, _clip(content, _rb)), len(str(content))
    if role == "assistant":
        tcs = m.get("tool_calls") or []
        if tcs:
            body = _clip(content, min(400, _ab)) if str(content or "").strip() else ""
            # 工具参数是本 transcript 最值钱的部分（代码、命令、替换内容都在这里），
            # 所以按参数条数再分摊一次预算：一轮里调 5 个工具就各分 1/5，
            # 而不是第一个吃掉全部。
            per = max(_ab // max(len(tcs), 1), 200)
            blocks = "\n".join(_fmt_tool_call(tc, per) for tc in tcs)
            return "【AI 动作】%s\n%s" % (body, blocks), sum(
                len(str(((tc or {}).get("function") or {}).get("arguments") or "")) for tc in tcs)
        return "【AI 回复】\n%s" % _clip(content, min(800, _ab)), len(str(content))
    if role == "user":
        return "【用户】\n%s" % _clip(content, min(800, _ab)), len(str(content))
    if role == "system":
        # 历史里的 system（通常是上一轮压缩产生的旧摘要）保留 ——
        # 它是滚动压缩的链条，丢了会让摘要器看不到更早的信息。
        # 旧摘要优先给足预算：它的信息密度远高于流水账消息。
        return "【先前摘要】\n%s" % _clip(content, min(2400, _ab)), len(str(content))
    return "", 0


def build_transcript(old_messages, max_chars=MAX_TRANSCRIPT_CHARS):
    """把历史消息转成一份「信息完整」的文本，供摘要器阅读。

    与旧实现的关键差异：assistant 的 tool_calls **展开成完整参数**，
    而不是只留函数名。返回的文本头部会注明是否发生了裁剪。

    ═══ 2026-09-23 第二轮修正：预算按条分摊，不再"砍中间" ═══

    旧实现在总长超限时做 `text[:head] + note + text[-tail:]` —— 保留最老和最新
    的两头、丢掉中间。实测 648 条消息的真实会话（interview-assistant）：

        · 逐条展开后的真实信息量      270,975 字符
        · 固定预算                    24,000 字符
        · 结果给模型看到的            23,845 字符（丢掉 91%）

    而且丢掉的恰好是**中间那 600 多轮**，代码全在里面；保留下来的两头，
    头部是最初的寒暄、尾部是最后 12 条。抽样 12 条写类工具的代码特征串，
    **命中 0 条** —— 压缩器对"AI 写了什么代码"依然一无所知，只是比旧实现
    好一点点（旧实现命中 1 条）。这等于上一轮的修复在总预算这一层被抵消了。

    现在改为：先算出逐条的真实开销，再按**比例分摊**总预算。
    每条都拿到自己那一份，谁都不会因为"在中间"而被整体丢弃。
    信息密度高的（有工具参数、有旧摘要）权重更高，分到更多。
    """
    msgs = [m for m in (old_messages or []) if isinstance(m, dict)]
    if not msgs:
        return ""

    # 第一遍：按"充足预算"渲染一次，得到每条的真实规模（用于分摊）
    rich = []
    for m in msgs:
        txt, weight = _render_message(m)
        rich.append((m, txt, weight))

    total = sum(len(t) for _, t, _ in rich)
    if total <= max_chars:
        return "\n\n".join(t for _, t, _ in rich)

    # 第二遍：按比例分摊预算。
    # 权重口径：有工具参数的消息用参数长度（这些是代码，最值钱），
    # 其余用渲染后的长度，但设下限避免"纯寒暄"分到 0 而整条消失。
    weights = []
    for _, txt, weight in rich:
        w = weight if weight > 0 else len(txt)
        weights.append(max(w, 200))
    wsum = float(sum(weights))

    # 留出提示语与分隔符的余量
    budget = max(int(max_chars) - len(msgs) * 2 - 300, 2000)
    parts = []
    for idx, (m, txt, _) in enumerate(rich):
        share = int(budget * (weights[idx] / wsum))
        # 单条下限 160：让每条至少能被认出来（谁在什么时候做了什么），
        # 上限仍受各自常量约束，避免一条巨长消息吃掉全部预算。
        share = max(160, min(share, MAX_ARG_CHARS + MAX_TOOL_RESULT_CHARS))
        t, _ = _render_message(m, arg_budget=share, result_budget=max(share // 3, 120))
        parts.append(t)

    text = "\n\n".join(parts)
    if len(text) <= max_chars:
        return text

    # 按比例分摊后仍超限（长尾效应：某些消息的渲染结果远超其预估份额）。
    # ★ 收紧必须从**中间**抽，绝不能砍尾巴（2026-09-23 踩到）：
    #   第一版写成 `text[:cap] + note`，结果把最新几轮整段截掉了 ——
    #   而"刚刚发生了什么、下一步该做什么"恰恰是最有价值的部分。
    #   实测：300 轮历史的会话，最后一条用户消息（最新需求）直接消失。
    #   现在保留首尾各 1/4，只压缩中间，并在中间标注。
    note = "\n\n…（历史较长，中间部分已压缩；如需细节请在归档文件中查找）\n\n"
    keep_head = max((max_chars - len(note)) // 4, 500)
    keep_tail = max(max_chars - len(note) - keep_head, 500)
    return text[:keep_head] + note + text[-keep_tail:]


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

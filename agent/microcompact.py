"""微压缩（Microcompact）—— 上下文压缩的**第 0 级**，本地、零 API 成本。

═══ 为什么需要它（2026-09-23）═══

对标 Claude Code 的压缩流水线，它把 **Microcompact** 放在最前面，理由是：

    这是"所有压缩的第一道防线"，**不需要调用模型**（因此零成本、零延迟），
    做两件事：① 折叠**连续的相同工具结果**；② 截断过长的工具输出。

本项目此前只有四级"重"压缩（老化 / 移除 / AI 摘要 / 转存），全部在
**已经超预算之后**才启动，而且第 3 级会真发一次 LLM 调用（烧钱）。
缺的正是这道"便宜的前置防线"。

═══ 本模块只做"折叠连续相同结果"这件事 ═══

为什么不把"截断长输出"也放进来：那件事已由
`loop.truncate_tool_output`（单条入口）+ 第 4 级转存（压缩入口）覆盖，
重复实现会形成两个真源（项目铁律：同一逻辑只留一个真源）。

而"折叠连续相同结果"是**本项目完全没有的能力**，且价值明确：

    模型在真实长任务里有一个高发行为 —— **同一条命令反复重试**。
    代码里已有"重复调用熔断"（连续 ≥3 次同 tool+args 就截短输出并提示换策略），
    但那是在**执行侧**拦截；已经被写进上下文的那些重复结果**没人管**。
    实测场景（见 _repeated_error_guard 的注释）：模型用同一条失败的 PowerShell
    命令连续重试 8 轮，每轮塞 8KB **几乎相同**的错误进上下文。
    这类内容不折叠，模型就是在自己积累的噪音里打转 ——
    Anthropic 说的 "Context Collapse 是 Agent 系统最普遍的失败模式"。

═══ 关键设计一：什么算"连续" ═══

真实对话的结构**不是** `tool, tool, tool`，而是：

    assistant(tool_calls) → tool → assistant(tool_calls) → tool → …

也就是说，两次工具结果之间**必然**夹着一条 assistant 消息（它是 tool_calls 的载体，
`content` 通常为空）。第一版实现把这些 assistant 当作"分隔"、一遇到就断链，
结果**一条都折不掉**（实测：5 条相同错误，saved = 0）。

所以"连续"的判定是：**两次工具结果之间只允许有"纯 tool_calls 载体的 assistant"**
（content 为空/极短且带 tool_calls）。一旦中间出现**有实质文本的 assistant**、
或 user 消息（用户插话、插话补充），比较链立即断开 ——
那说明模型/用户确实做了别的事，不是无脑重试。

═══ 与"重复调用熔断"的分工（2026-09-23 端到端实测确认）═══

执行侧已有熔断：连续 ≥3 次同 tool+args 时会把输出截短并提示换策略。
端到端实测（`tests/_test_microcompact_e2e.py`，mock 模型强制重复 4 次）：

    第 1 次 Bash → 输出 8039 字符（完整进上下文）
    第 2 次 Bash → 输出 8039 字符（完整进上下文）
    ── 此时第 0 级触发：折叠连续重复，省下约 1929 token ──
    第 3 次 Bash → 熔断触发，输出被截到 470 字符
    第 4 次 Bash → 熔断触发，输出 470 字符

两者是**互补的两道防线**，不是重复劳动：
  · 熔断在第 3 次之后才生效，**前两次的大输出依然真实占用上下文**——
    而第 0 级正是在这个窗口里把第 2 条折掉（第 1 条保留）。
  · 熔断改的是"未来的输出"，第 0 级清的是"已经积压在历史里的输出"。
  · 所以不要因为"有熔断了"就以为不需要第 0 级。

═══ 关键设计二：为什么是"连续"而不是"全局去重" ═══

绝不做全局去重（把第 3 轮和第 40 轮的相同输出合成一条）。理由：
  · 相邻重复几乎必然是"重试/轮询没进展"，折叠它语义清晰、信息损失极小；
  · 全局去重会让**时间线错乱** —— 模型看到"第 3 轮查了 X"，但它其实发生在第 40 轮，
    会做出与真实执行顺序不符的判断（改了文件却以为还没改）。
  · 折叠后保留**首次那一条**（最早出现、上下文最完整的位置），
    后面的替换成一句指路，不丢"这件事发生过"的事实。
"""

import hashlib


# 判定"相同"时比较的字符数：取开头一段做指纹。
# 为什么不用全文哈希：大输出（几十万字符）算全哈希本身就有成本，
# 而"开头相同"对"同一条命令重试"这个场景已经足够（错误信息开头几乎必然一致）。
# 为什么至少 400 字符：太短的（如 `ok`、`Done`）本来就不占空间，不值得比较。
_FINGERPRINT_CHARS = 400

# 折叠占位符里保留多少原始内容（让模型知道"这是同一条的重复"而非凭空消失）
_PEEK_CHARS = 200

_SENTINEL = "[重复输出已折叠：与上一条相同]"

# assistant 消息被当成"纯 tool_calls 载体"（不打断比较链）时，
# 其 content 允许的最大长度。带实质文本的 assistant 说明模型在做别的事 → 断链。
_CARRIER_MAX_CHARS = 60


def _is_carrier(m):
    """这条消息是不是"纯 tool_calls 载体"（不构成语义分隔）？

    真实结构 assistant(tool_calls) → tool → assistant(tool_calls) → tool 中，
    中间那条 assistant 的 content 通常是空串，只起"挂 tool_calls"的作用。
    把它当作分隔会让折叠**完全不生效**（第一版实测：5 条相同错误 saved=0）。
    """
    if m.get("role") != "assistant":
        return False
    if not m.get("tool_calls"):
        return False
    c = m.get("content")
    if c is None:
        return True
    if isinstance(c, str):
        return len(c.strip()) <= _CARRIER_MAX_CHARS
    return False


def _fingerprint(m):
    """给一条工具消息算"内容指纹"。返回 None 表示不参与折叠。"""
    c = m.get("content")
    if not isinstance(c, str):
        return None
    if len(c) < _FINGERPRINT_CHARS:
        # 太短的本来就不占空间；而且短内容重复（如 "ok"）折叠意义不大
        return None
    # 已经处理过的（老化/转存/截断/已折叠）不再参与，避免叠加提示词
    if any(c.startswith(p) for p in ("[输出已老化", "[输出已转存",
                                     "[输出为控制上下文已截断", _SENTINEL)):
        return None
    head = c[:_FINGERPRINT_CHARS]
    return hashlib.sha1(head.encode("utf-8", "replace")).hexdigest()


def microcompact(messages, active_tool_ids=None):
    """折叠**连续**相同（或高度同前缀）的工具结果。返回省下的字符数。

    只在**相邻**的 tool 消息间比较；中间隔着 assistant / user 消息就断开比较链
    （说明模型确实做了别的事，不是无脑重试）。

    active_tool_ids: 与活跃文件相关的 tool_call_id —— 这些即使重复也不折叠。
                     为什么：模型正在编辑某文件时，"刚读到的内容"是它的工作依据，
                     折叠掉会让它失去"我看到的就是这个"的确定感。

    幂等：已折叠过的消息带哨兵前缀，再次调用不会再动它（_fingerprint 返回 None）。
    """
    if not messages:
        return 0
    protected = set(active_tool_ids or ())
    saved = 0
    prev_fp = None
    prev_idx = None

    for i, m in enumerate(messages):
        role = m.get("role")
        if role != "tool":
            # 纯 tool_calls 载体的 assistant 不打断比较链；其余（有实质文本的
            # assistant / user 插话 / system）一律断链 —— 说明发生过别的事。
            if _is_carrier(m):
                continue
            prev_fp = None
            prev_idx = None
            continue
        if protected and m.get("tool_call_id") in protected:
            prev_fp = None
            prev_idx = None
            continue
        fp = _fingerprint(m)
        if fp is None:
            prev_fp = None
            prev_idx = None
            continue
        if fp == prev_fp and prev_idx is not None:
            c = m["content"]
            key = messages[prev_idx].get("tool_call_id") or ("第 %d 条" % (prev_idx + 1))
            new = (f"{_SENTINEL}\n"
                   f"（内容与前面的工具结果一致，为省上下文不再重复；"
                   f"完整原文见 tool_call_id={key} 那一条）\n"
                   f"（如确需重看，请重新调用该工具，或换一个更窄的范围/更有效的命令。）\n"
                   f"── 前 {_PEEK_CHARS} 字符 ──\n"
                   f"{c[:_PEEK_CHARS]}")
            saved += max(0, len(c) - len(new))
            m["content"] = new
            # ★ 折叠后**保持基准不变**（prev_idx 仍指向首次那条**原样**消息）。
            #   这样连续 N 条相同会依次与首条比较、全部被折叠（N-1 条）。
            #   ⚠️ 曾经在这里写 `prev_fp = None` 想"防止同一条反复折叠"——
            #   那是过度修正且逻辑推错：prev_idx 本来就只指向保留下来的原样消息，
            #   不存在"折在同一条上"。清空基准反而让第 3 条变成新基准，
            #   于是出现"折、放、折、放"的交替模式（实测 5 条只折掉 2 条）。
            #   也不要改成 `prev_idx = i`：被折叠的那条 content 已带哨兵、
            #   指纹已变，会让下一条的 fp 对不上，同样只折一半。
            continue
        prev_fp = fp
        prev_idx = i

    return saved

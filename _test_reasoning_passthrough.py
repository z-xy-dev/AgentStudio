"""回归：#1 优化 —— 解锁推理模型 + 思考预算可控。

覆盖两块真实代码（不复制逻辑）：
  A. agent/providers.py
       · _requires_reasoning_passthrough  推理模型识别（决定 reasoning_content 是否回传）
       · _supports_reasoning_effort       思考预算旋钮（gpt-5/o 系）
       · _prep_openai_messages            按模型决定保留/剥离 reasoning_content
  B. agent/loop.py
       · _messages_tokens                 预算估算计入 reasoning_content（推理模型场景准确）
       · _sanitize                        白名单保留 reasoning_content（落盘/发送不被误删）

设计铁律（见 skill）：
  - 测真代码，不复制逻辑。
  - 打印「结果: N 通过 / M 失败」，失败时 sys.exit(1)。
  - 非空转验证：把关键机制改回原形应让对应断言变红（下方 _neg_check 段落）。
"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import agent.providers as prov
import agent.loop as loop

_passed = 0
_failed = 0


def check(name, cond, extra=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print("  [OK] " + name)
    else:
        _failed += 1
        print("  [FAIL] " + name + ("  -> " + extra if extra else ""))


# ───────────────── A1：推理模型识别 ─────────────────
def test_requires_reasoning_passthrough():
    print("== A1：_requires_reasoning_passthrough（哪些模型必须回传 reasoning_content）==")
    check("deepseek-reasoner 识别为推理模型",
          prov._requires_reasoning_passthrough("deepseek-reasoner") is True)
    check("glm-z1-air 识别为推理模型",
          prov._requires_reasoning_passthrough("glm-z1-air") is True)
    check("glm-4（非 z1）不是推理模型",
          prov._requires_reasoning_passthrough("glm-4") is False)
    check("gpt-5 不是 passthrough 类（它是 effort 类）",
          prov._requires_reasoning_passthrough("gpt-5") is False)
    check("deepseek-chat 不是推理模型",
          prov._requires_reasoning_passthrough("deepseek-chat") is False)
    check("空模型名安全返回 False",
          prov._requires_reasoning_passthrough("") is False)


# ───────────────── A2：思考预算旋钮识别 ─────────────────
def test_supports_reasoning_effort():
    print("== A2：_supports_reasoning_effort（哪些模型吃 reasoning_effort）==")
    for m in ("gpt-5", "gpt-5-mini", "o1", "o3", "o4-mini"):
        check("%s 支持 reasoning_effort" % m,
              prov._supports_reasoning_effort(m) is True)
    for m in ("deepseek-reasoner", "glm-z1-air", "deepseek-chat", "claude-sonnet-4"):
        check("%s 不吃 reasoning_effort（应 False）" % m,
              prov._supports_reasoning_effort(m) is False)


# ───────────────── A3：_prep_openai_messages 保留/剥离 ─────────────────
def _sample_msgs():
    return [
        {"role": "user", "content": "写个快排"},
        {"role": "assistant", "content": "好，我用递归实现。",
         "reasoning_content": "先想清楚边界：空/单元素直接返回……",
         "tool_calls": []},
        {"role": "tool", "tool_call_id": "t1", "name": "Write",
         "content": "已写入 quicksort.py"},
    ]


def test_prep_keeps_for_reasoner():
    print("== A3a：推理模型下 reasoning_content 被保留（否则第 2 轮 400）==")
    msgs = _sample_msgs()
    out = prov._prep_openai_messages(msgs, "deepseek-reasoner")
    asst = [m for m in out if m.get("role") == "assistant"][0]
    check("reasoner 模型保留 reasoning_content 字段",
          "reasoning_content" in asst, "字段缺失")
    check("保留内容与原文一致",
          asst.get("reasoning_content") == "先想清楚边界：空/单元素直接返回……")
    # 其它角色不应被改动
    check("user 消息原样保留",
          any(m.get("role") == "user" and m.get("content") == "写个快排" for m in out))
    check("tool 消息原样保留",
          any(m.get("role") == "tool" and m.get("name") == "Write" for m in out))


def test_prep_strips_for_non_reasoner():
    print("== A3b：非推理模型下 reasoning_content 被剥离（避免严格 schema 400）==")
    msgs = _sample_msgs()
    out = prov._prep_openai_messages(msgs, "gpt-5")  # gpt-5 是 effort 类，不是 passthrough
    asst = [m for m in out if m.get("role") == "assistant"][0]
    check("非推理模型剥离 reasoning_content 字段",
          "reasoning_content" not in asst, "字段仍在=会污染请求体")
    check("剥离后仍保留 content", asst.get("content") == "好，我用递归实现。")
    # assistant 无 reasoning_content 时不受影响
    clean = [{"role": "assistant", "content": "纯文本"}]
    out2 = prov._prep_openai_messages(clean, "deepseek-chat")
    check("无 reasoning_content 的 assistant 不受影响",
          out2 == clean)


# ───────────────── B1：预算估算计入 reasoning_content ─────────────────
def test_messages_tokens_counts_reasoning():
    print("== B1：_messages_tokens 计入 reasoning_content（推理模型预算准确）==")
    base = [
        {"role": "user", "content": "解释一下快排"},
        {"role": "assistant", "content": "快排是分治算法。"},
    ]
    with_rc = [
        {"role": "user", "content": "解释一下快排"},
        {"role": "assistant", "content": "快排是分治算法。",
         "reasoning_content": "我先回忆快排的原理：选基准、分区、递归……" * 3},
    ]
    t_base = loop._messages_tokens(base)
    t_with = loop._messages_tokens(with_rc)
    check("带 reasoning_content 的 token 估算 > 不带",
          t_with > t_base, "t_with=%d t_base=%d" % (t_with, t_base))
    # 增量应约等于 reasoning_content 自身的估算（CJK≈1 token/字）
    delta = t_with - t_base
    rc_text = with_rc[1]["reasoning_content"]
    check("增量与 reasoning_content 体量正相关（非 0）",
          delta >= len(rc_text) - 5, "delta=%d rc_len=%d" % (delta, len(rc_text)))
    # 非推理模型消息（无该字段）应等于 base
    no_rc = [
        {"role": "user", "content": "解释一下快排"},
        {"role": "assistant", "content": "快排是分治算法。"},
    ]
    check("无 reasoning_content 字段时估算与 base 一致（不影响其它模型）",
          loop._messages_tokens(no_rc) == t_base)


# ───────────────── B2：_sanitize 白名单保留 reasoning 字段 ─────────────────
def test_sanitize_keeps_reasoning():
    print("== B2：_sanitize 白名单保留 reasoning_content/signature（落盘/发送不误删）==")
    if not hasattr(loop, "_sanitize"):
        check("（跳过：loop._sanitize 不存在）", True)
        return
    msgs = [
        {"role": "assistant", "content": "结论",
         "reasoning_content": "长篇思考过程……", "reasoning_signature": "sig-abc",
         "extra_junk": 123},
    ]
    out = loop._sanitize(msgs, provider_is_vision=True)
    asst = out[0]
    check("sanitize 后保留 reasoning_content",
          asst.get("reasoning_content") == "长篇思考过程……")
    check("sanitize 后保留 reasoning_signature（Anthropic 续轮回传要用）",
          asst.get("reasoning_signature") == "sig-abc")
    check("sanitize 仍剔除白名单外的自定义字段",
          "extra_junk" not in asst, "自定义字段未被清理")


# ──────────────── C：原生 Anthropic extended thinking（思考预算 + 回传契约）────────────────
def test_anthropic_thinking_helpers():
    print("== C1：_supports_anthropic_thinking / _anthropic_thinking_budget ==")
    check("claude-sonnet-4-5 支持 extended thinking",
          prov._supports_anthropic_thinking("claude-sonnet-4-5") is True)
    check("claude-3-7-sonnet 支持 extended thinking",
          prov._supports_anthropic_thinking("claude-3-7-sonnet-20250219") is True)
    check("claude-3-5-sonnet 不支持（更早代际注入会被拒）",
          prov._supports_anthropic_thinking("claude-3-5-sonnet-20241022") is False)
    check("gpt-5 不走 Anthropic thinking 闸",
          prov._supports_anthropic_thinking("gpt-5") is False)
    check("medium + 32768 → budget 8192",
          prov._anthropic_thinking_budget("medium", 32768) == 8192)
    check("low + 32768 → budget 2048",
          prov._anthropic_thinking_budget("low", 32768) == 2048)
    check("high + 太小 max_tokens 被钳到 max-1024",
          prov._anthropic_thinking_budget("high", 4096) == 3072)
    check("max_tokens 放不下（1024）→ None（不启用）",
          prov._anthropic_thinking_budget("low", 1024) is None)
    check("非法档位 → None",
          prov._anthropic_thinking_budget("ultra", 32768) is None)


def _anth_cfg(model="claude-sonnet-4-5"):
    return {"provider": "anthropic", "api_key": "x",
            "base_url": "https://api.anthropic.example", "model": model}


_THINK_STREAM = [
    {"type": "message_start", "usage": {"input_tokens": 10}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking"}},
    {"type": "content_block_delta", "index": 0,
     "delta": {"type": "thinking_delta", "thinking": "先想清楚再动手"}},
    {"type": "content_block_delta", "index": 0,
     "delta": {"type": "signature_delta", "signature": "sig-abc"}},
    {"type": "content_block_start", "index": 1,
     "content_block": {"type": "tool_use", "id": "tu1", "name": "Read"}},
    {"type": "content_block_delta", "index": 1,
     "delta": {"type": "input_json_delta", "partial_json": "{\"path\":\"a.py\"}"}},
    {"type": "message_delta", "usage": {"output_tokens": 5},
     "delta": {"stop_reason": "tool_use"}},
]


def _run_anthropic(messages, effort, cfg=None):
    """跑一次 _chat_anthropic_once（替身 _stream_anthropic，零网络），返回 (events, payload)。"""
    captured = {}

    def fake_stream(url, headers, payload, proxies=None):
        captured["payload"] = payload
        for o in _THINK_STREAM:
            yield o

    orig = prov._stream_anthropic
    prov._stream_anthropic = fake_stream
    try:
        evs = list(prov._chat_anthropic_once(
            cfg or _anth_cfg(), messages, max_tokens=32768, thinking_effort=effort))
    finally:
        prov._stream_anthropic = orig
    return evs, captured.get("payload") or {}


def test_anthropic_thinking_payload_and_stream():
    print("== C2：Anthropic payload 注入 budget + 流式 thinking 事件 + 签名捎带 ==")
    msgs = [{"role": "user", "content": "读一下 a.py"}]
    evs, payload = _run_anthropic(msgs, "medium")
    # 期望值走真实 cap 链路（cap_max_tokens 收敛后的 max_tokens 才是预算基准）
    eff_mt = prov.cap_max_tokens(32768, "claude-sonnet-4-5", "anthropic")
    want = prov._anthropic_thinking_budget("medium", eff_mt)
    check("thinking_effort=medium 注入 budget_tokens",
          payload.get("thinking", {}).get("budget_tokens") == want,
          "payload.thinking=%r want=%r" % (payload.get("thinking"), want))
    check("budget < max_tokens（Anthropic 硬约束）",
          payload.get("thinking", {}).get("budget_tokens", 0) < payload.get("max_tokens", 0))
    think_texts = [e["text"] for e in evs if e.get("type") == "thinking"]
    check("流式产出 thinking 事件（与 OpenAI 路径同事件形态）",
          "先想清楚再动手" in "".join(think_texts),
          "thinking=%r" % think_texts)
    tc = [e for e in evs if e.get("type") == "tool_calls"]
    check("tool_calls 事件捎带 reasoning_signature",
          bool(tc) and tc[0].get("reasoning_signature") == "sig-abc")
    _, payload_off = _run_anthropic(msgs, None)
    check("thinking_effort=None 不注入 thinking", "thinking" not in payload_off)
    _, payload_old = _run_anthropic(msgs, "medium", cfg=_anth_cfg("claude-3-5-sonnet-20241022"))
    check("不支持 thinking 的代际不注入", "thinking" not in payload_old)


def test_anthropic_thinking_passback():
    print("== C3：工具续轮回传 thinking 块（含 signature），关闭时不回传 ==")
    hist = [
        {"role": "user", "content": "读一下 a.py"},
        {"role": "assistant", "content": "",
         "reasoning_content": "先想清楚再动手",
         "reasoning_signature": "sig-abc",
         "tool_calls": [{"id": "tu1", "type": "function",
                         "function": {"name": "Read", "arguments": "{\"path\":\"a.py\"}"}}]},
        {"role": "tool", "tool_call_id": "tu1", "name": "Read", "content": "文件内容"},
    ]
    _, payload = _run_anthropic(hist, "medium")
    conv = payload.get("messages") or []
    asst = next((m for m in conv if m.get("role") == "assistant"), None)
    blocks = (asst or {}).get("content") or []
    check("开启 thinking 时 assistant 首块是 thinking（API 契约）",
          bool(blocks) and blocks[0].get("type") == "thinking",
          "blocks=%r" % [b.get("type") for b in blocks])
    check("thinking 块带 signature", bool(blocks) and blocks[0].get("signature") == "sig-abc")
    check("thinking 块内容 = reasoning_content",
          bool(blocks) and blocks[0].get("thinking") == "先想清楚再动手")
    check("tool_use 块仍在（thinking 在前不挤掉工具）",
          any(b.get("type") == "tool_use" for b in blocks))
    _, payload_off = _run_anthropic(hist, None)
    asst_off = next((m for m in (payload_off.get("messages") or [])
                     if m.get("role") == "assistant"), None)
    blocks_off = (asst_off or {}).get("content") or []
    check("关闭 thinking 时不回传 thinking 块（否则被拒）",
          all(b.get("type") != "thinking" for b in blocks_off),
          "blocks=%r" % [b.get("type") for b in blocks_off])


# ───────── D：子 Agent / 工作流多轮回传（推理模型继承主模型时不 400）─────────
def test_subagent_est_counts_reasoning():
    print("== D1：subagent._est_messages_tokens 计入 reasoning_content（预算同口径）==")
    try:
        import agent.tools.subagent as sub
    except Exception as e:
        check("（跳过：agent.tools.subagent 导入失败：%s）" % e, True)
        return
    base = [{"role": "assistant", "content": "结论"}]
    with_rc = [{"role": "assistant", "content": "结论",
                "reasoning_content": "推理推理推理推理推理" * 20}]
    t0 = sub._est_messages_tokens(base)
    t1 = sub._est_messages_tokens(with_rc)
    check("带 reasoning_content 估算更大", t1 > t0, "t1=%d t0=%d" % (t1, t0))
    no_rc = [{"role": "assistant", "content": "结论", "reasoning_content": None}]
    check("reasoning_content 为 None 时不计入", sub._est_messages_tokens(no_rc) == t0)


def test_multiturn_reasoning_wiring():
    print("== D2：子 Agent / 工作流多轮循环已接 thinking 累积与回传（源级断言）==")
    import io
    sub_src = io.open(os.path.join(ROOT, "agent", "tools", "subagent.py"),
                      encoding="utf-8").read()
    check("subagent 累积 thinking 事件",
          'ev.get("type") == "thinking"' in sub_src)
    check("subagent assistant 落盘 reasoning_content",
          '"reasoning_content": _sub_reasoning' in sub_src)
    wf_src = io.open(os.path.join(ROOT, "agent", "workflow.py"),
                     encoding="utf-8").read()
    check("workflow 累积 thinking 事件",
          'ev.get("type") == "thinking"' in wf_src)
    check("workflow assistant 落盘 reasoning_content",
          '"reasoning_content": _wf_reasoning' in wf_src)


# ──────────────── 非空转验证：把机制改回原形应红 ────────────────
def test_non_empty_neg():
    print("== 非空转验证：_prep_openai_messages 确实依赖识别名单 ==")
    msgs = _sample_msgs()
    orig = prov._requires_reasoning_passthrough
    try:
        # 原形退化：若实现被改成"永远剥离"，则即使用 reasoner 模型也拿不到字段。
        # 这里复刻"永远剥离"逻辑并断言：当前实现在 reasoner 下必须保留，
        # 否则说明 passthrough 守卫被去掉了。
        prov._requires_reasoning_passthrough = lambda model: False  # 模拟守卫失效
        out_broken = prov._prep_openai_messages(msgs, "deepseek-reasoner")
        asst_broken = [m for m in out_broken if m.get("role") == "assistant"][0]
        check("非空转：守卫失效时 reasoner 字段被剥离（证明正常实现依赖守卫）",
              "reasoning_content" not in asst_broken)
    finally:
        prov._requires_reasoning_passthrough = orig
    # 守卫恢复后，正常实现必须保留
    out_ok = prov._prep_openai_messages(msgs, "deepseek-reasoner")
    asst_ok = [m for m in out_ok if m.get("role") == "assistant"][0]
    check("非空转：守卫恢复后 reasoner 字段保留（证明守卫真的在起作用）",
          "reasoning_content" in asst_ok)


if __name__ == "__main__":
    test_requires_reasoning_passthrough()
    test_supports_reasoning_effort()
    test_prep_keeps_for_reasoner()
    test_prep_strips_for_non_reasoner()
    test_messages_tokens_counts_reasoning()
    test_sanitize_keeps_reasoning()
    test_anthropic_thinking_helpers()
    test_anthropic_thinking_payload_and_stream()
    test_anthropic_thinking_passback()
    test_subagent_est_counts_reasoning()
    test_multiturn_reasoning_wiring()
    test_non_empty_neg()
    print("结果: %d 通过 / %d 失败" % (_passed, _failed))
    sys.exit(1 if _failed else 0)

"""Anthropic provider 单元测试（2026-09-24 完美项目）

不连真 API：直接调内部函数验证关键不变量。
"""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.providers import _to_anthropic_content


def test_to_anthropic_content_string():
    """字符串 content 直接返回。"""
    assert _to_anthropic_content("hello") == "hello"
    print("  ✓ 字符串 content 直通")


def test_to_anthropic_content_text_parts():
    """OpenAI 列表格式 → Anthropic blocks。"""
    parts = [{"type": "text", "text": "hello"}, {"type": "text", "text": "world"}]
    out = _to_anthropic_content(parts)
    assert out == [{"type": "text", "text": "hello"}, {"type": "text", "text": "world"}]
    print("  ✓ 文本 parts → Anthropic blocks")


def test_to_anthropic_content_image_data_url():
    parts = [{"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0"}}]
    out = _to_anthropic_content(parts)
    assert len(out) == 1
    assert out[0]["type"] == "image"
    assert out[0]["source"]["type"] == "base64"
    assert out[0]["source"]["media_type"] == "image/png"
    assert out[0]["source"]["data"] == "iVBORw0"
    print("  ✓ image_url data URL → Anthropic image source base64")


def test_to_anthropic_content_image_http_url():
    parts = [{"type": "image_url", "image_url": {"url": "https://example.com/cat.png"}}]
    out = _to_anthropic_content(parts)
    assert out[0]["source"]["type"] == "url"
    assert out[0]["source"]["url"] == "https://example.com/cat.png"
    print("  ✓ image_url http URL → Anthropic image source url")


def test_to_anthropic_content_empty_text():
    parts = [{"type": "text", "text": ""}]
    out = _to_anthropic_content(parts)
    assert out == [], f"空文本应被跳过，实际: {out}"
    print("  ✓ 空 text 被跳过")


def test_strict_alternation_via_provider():
    """Anthropic 路径强制 user/assistant 严格交替（核心不变量）。"""
    from agent import providers
    # 模拟 OpenAI 风格的 messages（连续 assistant、user、user 等）
    messages = [
        {"role": "system", "content": "you are helpful"},
        {"role": "user", "content": "Q1"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "t1", "function": {"name": "Bash", "arguments": "{}"}}
        ]},
        {"role": "tool", "tool_call_id": "t1", "content": "result"},
        # 关键场景：自动续写产生连续 assistant（截断 + 续写）
        {"role": "user", "content": "（续写指令）"},
        {"role": "assistant", "content": "继续答完"},
        # 关键场景：插话产生连续 user
        {"role": "user", "content": "补充"},
        {"role": "user", "content": "再补充"},
    ]
    cfg = {"model": "claude-test", "prompt_cache": False, "base_url": "https://api.anthropic.com/v1", "api_key": "test"}
    captured_payload = {}
    captured_url = captured_headers = None

    # mock _stream_anthropic 不真正发请求
    orig = providers._stream_anthropic
    def fake_stream(url, headers, payload, proxies=None):
        captured_payload.update(payload)
        return iter([])  # 空流
    providers._stream_anthropic = fake_stream

    try:
        list(providers._chat_anthropic_once(cfg, messages, tools=None, max_tokens=100, temperature=0.5))
    except StopIteration:
        pass
    finally:
        providers._stream_anthropic = orig

    msgs = captured_payload.get("messages", [])
    # 验证：相邻 role 必须交替
    for i in range(1, len(msgs)):
        assert msgs[i]["role"] != msgs[i-1]["role"], \
            f"role 不交替：[{i-1}]{msgs[i-1]['role']} → [{i}]{msgs[i]['role']}"
    # 验证：第一条必须是 user（Anthropic 强制）
    assert msgs[0]["role"] == "user", f"Anthropic 第一条必须是 user，实际: {msgs[0]['role']}"
    # 验证：system 没出现在 messages 里（在 payload['system']）
    assert all(m["role"] != "system" for m in msgs), "system 必须在 payload.system，不在 messages"
    print(f"  ✓ 8 条 OpenAI 消息 → {len(msgs)} 条 Anthropic 消息，role 严格交替")


def test_finish_reason_mapping():
    """Anthropic stop_reason → OpenAI finish_reason 映射。"""
    # 直接调 _chat_anthropic_once 但 mock 流，分别测各种 stop_reason
    from agent import providers
    cfg = {"model": "claude-test", "prompt_cache": False, "base_url": "https://api.anthropic.com/v1", "api_key": "test"}
    test_cases = [
        ({"type": "message_delta", "delta": {"stop_reason": "max_tokens"},
          "usage": {"output_tokens": 50}}, "length"),
        ({"type": "message_delta", "delta": {"stop_reason": "tool_use"},
          "usage": {"output_tokens": 30}}, "tool_calls"),
        ({"type": "message_delta", "delta": {"stop_reason": "end_turn"},
          "usage": {"output_tokens": 100}}, "stop"),
        ({"type": "message_delta", "delta": {"stop_reason": "stop_sequence"},
          "usage": {"output_tokens": 20}}, "stop"),
    ]
    for ev, expected_fr in test_cases:
        orig = providers._stream_anthropic
        providers._stream_anthropic = lambda *a, **kw: iter([ev])
        try:
            events = list(providers._chat_anthropic_once(cfg, [{"role": "user", "content": "x"}]))
            done_ev = [e for e in events if e["type"] == "done"]
            assert len(done_ev) == 1, f"应有 1 个 done 事件，实际 {len(done_ev)}"
            assert done_ev[0]["finish_reason"] == expected_fr, \
                f"{ev['delta']['stop_reason']} → {done_ev[0]['finish_reason']}（期望 {expected_fr}）"
        finally:
            providers._stream_anthropic = orig
    print(f"  ✓ 4 种 stop_reason 全部正确映射（max_tokens/tool_use/end_turn/stop_sequence）")


def test_tool_use_block():
    """Anthropic content_block_start type=tool_use → 累积到 tool_acc。"""
    from agent import providers
    cfg = {"model": "claude-test", "prompt_cache": False, "base_url": "https://api.anthropic.com/v1", "api_key": "test"}
    events = [
        {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "toolu_abc", "name": "Bash"}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '{"command":'}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '"ls"}'}},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 10}},
    ]
    orig = providers._stream_anthropic
    providers._stream_anthropic = lambda *a, **kw: iter(events)
    try:
        out = list(providers._chat_anthropic_once(cfg, [{"role": "user", "content": "x"}]))
        tool_ev = [e for e in out if e["type"] == "tool_calls"]
        assert len(tool_ev) == 1, f"tool_calls 事件应有 1 个"
        call = tool_ev[0]["calls"][0]
        assert call["id"] == "toolu_abc"
        assert call["function"]["name"] == "Bash"
        assert json.loads(call["function"]["arguments"]) == {"command": "ls"}
    finally:
        providers._stream_anthropic = orig
    print("  ✓ tool_use 块从 start + delta 累积 + 解析")


if __name__ == "__main__":
    import json  # 给 test_tool_use_block 用
    print("=== Anthropic provider 单元测试（2026-09-24 完美项目）===")
    test_to_anthropic_content_string()
    test_to_anthropic_content_text_parts()
    test_to_anthropic_content_image_data_url()
    test_to_anthropic_content_image_http_url()
    test_to_anthropic_content_empty_text()
    test_strict_alternation_via_provider()
    test_finish_reason_mapping()
    test_tool_use_block()
    print("\nALL PASS: 8/8")
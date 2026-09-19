# -*- coding: utf-8 -*-
"""回归：DeepSeek 流式 wire format 下 finish_reason 必须被捕获（截图④截断不续写的根因）。

探针实证（2026-09-19，直连 api.deepseek.com）：
  DeepSeek 与 OpenAI 官方不同——没有独立的空 choices usage chunk，而是把 usage
  塞进带 finish_reason 的最后一个 chunk，且该 chunk delta 里还带最后一段 content：
    正常结束: ... chunk#20 finish_reason='stop'    usage=YES delta_keys=['content']
    强制截断: ... chunk#12 finish_reason='length'  usage=YES delta_keys=['content']
  旧代码在 usage 分支里 continue，导致三重丢失：
    1) finish_reason 永远 None → loop 的 max_tokens 截断自动续写永久失效；
    2) 最后一段 content 丢失；
    3) （usage 本身有提取，不丢）
  OpenAI 官方形态（独立 usage chunk，choices: []）必须不受影响。

全部走 fake stream（monkeypatch providers._stream_openai），不打真 API。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agent import providers  # noqa: E402

_FAILS = []


def check(desc, cond, detail=None):
    tag = "PASS" if cond else "FAIL"
    print(f"[{tag}] {desc}" + (f"  -> {detail}" if (not cond and detail is not None) else ""))
    if not cond:
        _FAILS.append(desc)


CFG = {"provider": "openai-compatible", "api_key": "x", "base_url": "http://localhost:9",
       "model": "deepseek-chat", "id": "ds"}
MSGS = [{"role": "user", "content": "hi"}]
_orig = providers._stream_openai


def run_with(fake):
    providers._stream_openai = fake
    try:
        return list(providers.chat(CFG, MSGS, max_tokens=100, temperature=0.3))
    finally:
        providers._stream_openai = _orig


def ev(evs, t):
    return [e for e in evs if e["type"] == t]


print("== 1. DeepSeek 正常结束：usage 与 finish_reason='stop' 同 chunk，delta 还带尾段 ==")
ds_stop = [
    {"choices": [{"delta": {"role": "assistant", "content": "你好"}, "finish_reason": None}]},
    {"choices": [{"delta": {"content": "，我是助手"}, "finish_reason": None}]},
    # ★ 探针实证的最后 chunk 形态：finish_reason + usage + 尾段 content 三合一
    {"choices": [{"delta": {"content": "。"}, "finish_reason": "stop"}],
     "usage": {"prompt_tokens": 10, "completion_tokens": 18, "total_tokens": 28,
               "prompt_cache_hit_tokens": 0}},
]
evs = run_with(lambda *a, **k: iter(ds_stop))
check("done.finish_reason == 'stop'（旧代码恒 None）",
      ev(evs, "done") and ev(evs, "done")[0]["finish_reason"] == "stop", ev(evs, "done"))
check("尾段 content 不丢（三合一 chunk 的 delta 也要产出）",
      "".join(e.get("text", "") for e in ev(evs, "text")) == "你好，我是助手。",
      "".join(e.get("text", "") for e in ev(evs, "text")))
check("usage 仍正常透传", ev(evs, "usage") and ev(evs, "usage")[0]["usage"]["total_tokens"] == 28)

print("== 2. DeepSeek 强制截断：finish_reason='length'（截图④场景的续写开关） ==")
ds_length = [
    {"choices": [{"delta": {"content": "3. 高风险的"}, "finish_reason": None}]},
    {"choices": [{"delta": {"content": "变更..."}, "finish_reason": "length"}],
     "usage": {"prompt_tokens": 1000, "completion_tokens": 4096, "total_tokens": 5096,
               "prompt_cache_hit_tokens": 800}},
]
evs = run_with(lambda *a, **k: iter(ds_length))
check("done.finish_reason == 'length'（loop 据此自动续写）",
      ev(evs, "done") and ev(evs, "done")[0]["finish_reason"] == "length", ev(evs, "done"))
check("截断处最后一段文本不丢",
      "".join(e.get("text", "") for e in ev(evs, "text")) == "3. 高风险的变更...",
      "".join(e.get("text", "") for e in ev(evs, "text")))
check("usage 透传含缓存命中", ev(evs, "usage") and ev(evs, "usage")[0]["usage"]["prompt_cache_hit_tokens"] == 800)

print("== 3. OpenAI 官方形态回归：独立 usage chunk（choices: []）==")


def fake_openai_style(url, headers, payload, proxy=None):
    yield {"choices": [{"delta": {"content": "abc"}, "finish_reason": None}]}
    yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
    yield {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}}


evs = run_with(fake_openai_style)
check("finish_reason 仍来自前一个 chunk", ev(evs, "done")[0]["finish_reason"] == "stop")
check("usage 仍透传", ev(evs, "usage")[0]["usage"]["total_tokens"] == 8)
check("choices:[] 不产生多余文本", "".join(e.get("text", "") for e in ev(evs, "text")) == "abc")

print("== 4. DeepSeek 工具调用收尾：finish_reason='tool_calls' + usage 同 chunk ==")
ds_tool = [
    {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1",
                                            "function": {"name": "Read", "arguments": "{\"path\":"}}]},
                  "finish_reason": None}]},
    {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "\"a\"}"}}]},
                  "finish_reason": "tool_calls"}],
     "usage": {"prompt_tokens": 9, "completion_tokens": 7, "total_tokens": 16}},
]
evs = run_with(lambda *a, **k: iter(ds_tool))
tc = ev(evs, "tool_calls")
check("tool_calls 正常聚合", tc and tc[0]["calls"][0]["function"]["name"] == "Read"
      and tc[0]["calls"][0]["function"]["arguments"] == '{"path":"a"}', tc)
check("done.finish_reason == 'tool_calls'",
      ev(evs, "done") and ev(evs, "done")[0]["finish_reason"] == "tool_calls", ev(evs, "done"))

print("== 5. 源码留痕：旧的 usage 分支 continue 已移除 ==")
src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "agent", "providers.py"), encoding="utf-8").read()
old_lit = '"prompt_cache_hit_tokens": int(u.get("prompt_cache_hit_tokens", 0) or 0),\n' \
          '                }\n                continue'
check("usage 块后不再直接 continue", old_lit not in src)
check("留痕注释在位", "故意不 continue" in src and "finish_reason 永远 None" in src)

print()
if _FAILS:
    print(f"FAILED: {len(_FAILS)} 项 -> {_FAILS}")
    sys.exit(1)
print("ALL-PASS 12/12")

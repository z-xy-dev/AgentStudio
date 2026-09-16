# -*- coding: utf-8 -*-
"""冒烟测试：stub 掉模型网络调用，验证 run_agent 主链路（含此前 UnboundLocalError 的位置）。"""
import os
import sys

# 本文件在 scripts/ 下，项目根是它的上一级（仓库可被 clone 到任意路径）
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent import loop
from agent import providers


def fake_chat(cfg, messages, tools=None, max_tokens=8192, temperature=0.7):
    yield {"type": "text", "text": "smoke-ok"}
    yield {"type": "usage", "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
    yield {"type": "done", "finish_reason": "stop"}


providers.chat = fake_chat

config = {
    "main": {"provider": "deepseek", "api_key": "x", "base_url": "http://localhost:9",
             "model": "m", "id": "deepseek"},
    "agent": {"max_turns": 3, "max_tokens": 1024, "auto_context": False,
              "max_context_tokens": 90000},
    "helper": {"provider": "openai-compatible", "api_key": "x",
               "base_url": "http://localhost:9", "model": "helper", "id": "helper"},
}

events = []
produced = loop.run_agent(
    {"content": "测试", "images": []},
    [],
    ROOT,
    config,
    events.append,
    lambda name, args: True,
    abort_check=None,
    conv_id="",
)

types_seen = [e["type"] for e in events]
tu = [e for e in events if e["type"] == "turn_usage"]
print("events:", types_seen)
print("turn_usage:", tu)
assert "error" not in types_seen, "SMOKE_FAIL: error event -> " + str(events)
assert any(e["type"] == "done" for e in events), "SMOKE_FAIL: no done"
assert tu and tu[0]["prompt_tokens"] == 100, "SMOKE_FAIL: turn_usage wrong"
assert any(m.get("role") == "assistant" and m.get("content") == "smoke-ok" for m in produced), "SMOKE_FAIL: no assistant msg"
print("SMOKE_OK")

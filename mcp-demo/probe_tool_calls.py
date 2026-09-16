# -*- coding: utf-8 -*-
"""直接探测：providers.chat 带 read 工具时，DeepSeek 到底回不回 tool_calls。"""
import io
import json
import sys

sys.path.insert(0, r"C:\Users\ZXY\Desktop\AgentStudio")
from agent import providers as _prov
from agent.tools import get_all_tool_schemas

cfg = json.load(io.open(r"C:\Users\ZXY\Desktop\AgentStudio\config.json", encoding="utf-8-sig"))
main = cfg["main"]
print("模型:", main.get("model"), main.get("provider"))

tools = [t for t in get_all_tool_schemas(
    r"C:\Users\ZXY\Desktop\interview-assistant", cfg) if t.get("category") == "read"]
print("可用 read 工具:", len(tools))

messages = [
    {"role": "system", "content": "你是工作流步骤执行者。需要了解项目时必须先调用工具读文件，"
                                  "调查完成前禁止输出总结。"},
    {"role": "user", "content": "任务：总结这个项目是做什么的。先读 README.md 再总结。"},
]
got_text, got_calls = [], []
for ev in _prov.chat(main, messages, tools=tools, max_tokens=2000, temperature=0.3):
    t = ev.get("type")
    if t == "text":
        got_text.append(ev["text"])
    elif t == "tool_calls":
        got_calls = ev.get("calls") or ev.get("tool_calls") or []
        print("收到 tool_calls:", [(c.get("name"), json.dumps(c.get("arguments"), ensure_ascii=False)[:80])
                                   for c in got_calls])
    elif t == "done":
        print("done reason:", ev.get("reason"))
print("text:", "".join(got_text)[:150])
print("tool_calls 数量:", len(got_calls))

# -*- coding: utf-8 -*-
"""端到端：模型调用 LoadTool 时不能把整轮打崩（2026-09-30 主人截图那个红叉）。

背景：LoadTool 是 AgentStudio 的懒加载元工具，走**快速路径** —— 在正常执行
路径的 `t_tool = time.time()` 之前就算耗时并 `continue`。旧代码在这里读
`t_tool` → 只要模型调一次 LoadTool，整轮 UnboundLocalError，前端只剩
工具卡片 + 红叉（既没有总结也没有可用错误信息）。

这个测试用**假模型**（不联网、不花钱、确定性）驱动**真实的** `loop.run_agent`：
  第 1 轮：模型返回一个 LoadTool 工具调用；
  第 2 轮：模型看到工具结果，正常收尾。
断言整条链路跑通、工具结果回填、trace 有真实耗时。

与 `_test_loadtool_fastpath.py` 的分工：
  · 那边是**抽块单测 + 静态不变量**（快、能抓住所有同类写法）；
  · 这边是**真循环集成**（慢一点，但证明"在真实调用链里也没事"）。
两者互补，别只留一个。

运行：python tests/_test_loadtool_e2e.py
"""
import contextlib
import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent import loop, providers                          # noqa: E402
from agent import tools as toolmod                          # noqa: E402

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")


# 与 _test_inject.py 同款最小配置（假 base_url，模型已被 fake 替换，不会真发请求）
CFG = {
    "main": {"provider": "openai-compatible", "api_key": "x",
             "base_url": "http://localhost:9", "model": "m", "id": "ds"},
    "agent": {"max_turns": 8, "max_tokens": 200, "auto_context": False,
              "max_context_tokens": 90000, "auto_code_review": False,
              "permission_mode": "auto", "usd_to_cny": 7.2},
    "helper": {"provider": "openai-compatible", "api_key": "x",
               "base_url": "http://localhost:9", "model": "h", "id": "helper"},
    "models": [{"id": "ds", "pricing": {"currency": "CNY", "input": 1.5,
                                        "output": 4.5, "unit": 1000000}}],
}


def _pick_deferred_tool():
    """挑一个"非核心、需懒加载"的工具名（这样 LoadTool 真能命中）。"""
    try:
        all_s = toolmod.get_all_tool_schemas(ROOT, CFG)
        core = toolmod.get_core_tool_schemas(ROOT, CFG)
    except Exception as e:                                   # pragma: no cover
        print("  (拿工具清单失败，退回 CodeReview: %s)" % e)
        return "CodeReview"
    core_names = {s.get("function", {}).get("name") for s in core}
    for s in all_s:
        n = s.get("function", {}).get("name")
        if n and n not in core_names and n != "LoadTool":
            return n
    return "CodeReview"


class _FakeChat:
    """第 1 轮调 LoadTool，第 2 轮正常收尾。记录每次收到的 messages。"""

    def __init__(self, tool_name):
        self.calls = []
        self.tool_name = tool_name

    def __call__(self, cfg, messages, tools=None, max_tokens=8192,
                 temperature=0.7, **kwargs):
        self.calls.append([dict(m) for m in messages])
        if len(self.calls) == 1:
            yield {"type": "tool_calls", "calls": [
                {"id": "call_LT_1", "type": "function",
                 "function": {"name": "LoadTool",
                              "arguments": json.dumps({"name": self.tool_name})}}]}
            yield {"type": "usage", "usage": {"prompt_tokens": 12,
                                              "completion_tokens": 6,
                                              "prompt_cache_hit_tokens": 0}}
        else:
            yield {"type": "text",
                   "text": "已按需加载所需工具，并完成任务。"}
            yield {"type": "usage", "usage": {"prompt_tokens": 20,
                                              "completion_tokens": 8,
                                              "prompt_cache_hit_tokens": 0}}
            yield {"type": "done", "finish_reason": "stop"}


def _run(fake):
    orig = providers.chat
    providers.chat = fake
    events = []
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            produced = loop.run_agent(
                {"content": "优化一下这个项目", "images": []}, [], ROOT, CFG,
                events.append, permission_callback=None, abort_check=None,
                conv_id="loadtool-e2e", turn_id="t-loadtool-e2e")
    finally:
        providers.chat = orig
    return produced, events


TOOL = _pick_deferred_tool()
print("== E2E：模型调用 LoadTool（懒加载 '%s'）==" % TOOL)

fc = _FakeChat(TOOL)
err = None
try:
    produced, events = _run(fc)
except Exception as e:                                       # noqa: BLE001
    err = e
    produced, events = [], []

check("★ 整轮跑通，没有 UnboundLocalError（旧代码必崩）", err is None,
      "%s: %s" % (type(err).__name__, err) if err else "")

tool_events = [e for e in events if e.get("type") == "tool"]
lt_ev = [e for e in tool_events if e.get("name") == "LoadTool"]
check("★ emit 了 LoadTool 的 tool 事件（快速路径真的走到了）",
      len(lt_ev) == 1, [e.get("name") for e in tool_events])
if lt_ev:
    check("★ LoadTool 事件状态为 done（工具确实被加载）",
          lt_ev[0].get("status") == "done", lt_ev[0].get("status"))
    check("★ tool 事件带了 tool_id（前端能对上卡片）",
          lt_ev[0].get("tool_id") == "call_LT_1", lt_ev[0].get("tool_id"))

check("★ 模型被调用了 ≥2 次（工具结果回填后又问了一次）",
      len(fc.calls) >= 2, len(fc.calls))

tool_msgs = []
for call in fc.calls:
    for m in call:
        if m.get("role") == "tool":
            tool_msgs.append(m)
check("★ 有 role=tool 的消息回填给模型", bool(tool_msgs), len(tool_msgs))
if tool_msgs:
    tm = tool_msgs[0]
    check("★ tool 消息的 tool_call_id 与请求一致",
          tm.get("tool_call_id") == "call_LT_1", tm.get("tool_call_id"))
    check("★ tool 消息正文是 LoadTool 的返回（[LoadTool] 前缀）",
          "[LoadTool]" in str(tm.get("content", "")),
          str(tm.get("content", ""))[:60])

check("★ 最终有 assistant 文本产出（不是只剩红叉）",
      any(m.get("role") == "assistant" and m.get("content") for m in produced),
      [m.get("role") for m in produced])

traces = [e for e in events if e.get("type") == "trace"]
lt_tr = [t for t in traces if t.get("trace", {}).get("tool") == "LoadTool"]
check("★ LoadTool 有 trace 记录（耗时可见）", len(lt_tr) == 1, len(traces))
if lt_tr:
    d = lt_tr[0]["trace"].get("duration")
    check("★ trace duration 是数值且 >= 0（不是崩掉/NaN）",
          isinstance(d, (int, float)) and d >= 0, d)

check("★ 没有 error 事件（整轮没被打崩）",
      not [e for e in events if e.get("type") == "error"],
      [e.get("message") for e in events if e.get("type") == "error"])

print()
total = ok + fail
print(f"===== LoadTool 端到端：{ok}/{total} 通过，{fail} 失败 =====")
if fail:
    print("!! 有失败项 —— LoadTool 快速路径仍有问题，先修再交付")
    sys.exit(1)

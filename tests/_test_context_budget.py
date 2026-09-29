# -*- coding: utf-8 -*-
"""上下文预算按模型窗口自适应 + 工具名白名单闸门（2026-09-19）。

两个改动各自解决一个实测问题：

A) 上下文预算
   旧实现把预算写死成 agent.max_context_tokens=200000，混用档位时严重错配：
   DeepSeek V4.1-Flash 的窗口实测 1,000,000，20 万预算等于白扔 80% 窗口，
   大任务频繁触发压缩、反复重读同一批文件，反而更贵。
   新实现：预算 = 当前模型窗口 × context_window_ratio(默认 0.6)，
   并对每个档位自动收紧（小窗口档绝不超窗口）。

B) 工具名白名单闸门
   实测模型把界面上的档位 label（`DeepSeek V4.1-Flash`）当成工具名填进
   function.name（工具名幻觉）。旧代码靠 execute() 末尾的 `[unknown tool: X]`，
   模型会以为自己"调了但失败"，很可能换个名字继续猜、连猜几轮白烧 token。
   新实现：在 prep 阶段就拦下，回给模型「不存在 + 候选名 + 完整可用清单」。

非空转验证：把 _resolve_context_budget 改回读 max_context_tokens 绝对值、
把 unknown_tool 闸门删掉，本文件都会变红（见文件末注释）。
"""
import io
import json
import contextlib
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent import loop  # noqa: E402
from agent import providers  # noqa: E402

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")


# ────────────────────────────────────────────────────────────
# 一个自带窗口的假 config：覆盖大/中/小三种窗口
# ────────────────────────────────────────────────────────────
def _cfg(models, active=None, agent=None):
    return {
        "main": {"provider": "deepseek", "api_key": "x",
                 "base_url": "http://localhost:9", "model": "m", "id": "usd_m"},
        "agent": agent or {},
        "models": models,
        "active_model_id": active or (models[0]["id"] if models else ""),
    }


MODELS = [
    {"id": "big", "context_window": 1000000},
    {"id": "mid", "context_window": 200000},
    {"id": "small", "context_window": 131072},
    {"id": "nowin"},  # 无窗口字段 → 走兜底
]


print("== 1. 预算 = 窗口 × 比例（核心）==")
_big = loop._resolve_context_budget({}, _cfg(MODELS, "big"), "big")
check("1M 窗口默认取 55% = 550000（short_task 默认省 token）", _big == 550000, _big)

_mid = loop._resolve_context_budget({}, _cfg(MODELS, "mid"), "mid")
check("200K 窗口 → 110000", _mid == 110000, _mid)

_small = loop._resolve_context_budget({}, _cfg(MODELS, "small"), "small")
check("131K 窗口 → 约 72089", _small == int(131072 * 0.55), _small)

print("\n== 2. ★ 绝不超窗口（预算再大也不能超） ==")
for _mid_, _win in [("big", 1000000), ("mid", 200000), ("small", 131072)]:
    for _ratio in (0.1, 0.6, 0.9):
        _b = loop._resolve_context_budget({"context_window_ratio": _ratio},
                                          _cfg(MODELS, _mid_), _mid_)
        check(f"{_mid_} ratio={_ratio} 预算({_b}) 不超窗口 {_win}", _b <= _win, _b)

print("\n== 3. ★ 旧配置里的 max_context_tokens 不得把大窗口锁死 ==")
# 这是本次最容易写错的一步：如果拿 max_context_tokens 去 min，
# 1M 窗口的档位会被旧值 200000 压回原样 → 这次优化等于白做。
_b = loop._resolve_context_budget({"max_context_tokens": 200000},
                                  _cfg(MODELS, "big"), "big")
check("显式 max_context_tokens=200000 不压低 1M 窗口的预算",
      _b == 550000, _b)

print("\n== 4. 比例可调 + 越界比例被夹 ==")
_b = loop._resolve_context_budget({"context_window_ratio": 0.8},
                                  _cfg(MODELS, "big"), "big")
check("ratio=0.8 → 800000", _b == 800000, _b)
_b = loop._resolve_context_budget({"context_window_ratio": 5.0},
                                  _cfg(MODELS, "big"), "big")
check("ratio=5.0 被夹到 0.9 → 900000", _b == 900000, _b)
_b = loop._resolve_context_budget({"context_window_ratio": 0.0},
                                  _cfg(MODELS, "big"), "big")
check("ratio=0.0 被夹到 0.1 → 100000", _b == 100000, _b)
_b = loop._resolve_context_budget({"context_window_ratio": "abc"},
                                  _cfg(MODELS, "big"), "big")
check("ratio 非数字 → 回退默认 0.55", _b == 550000, _b)

print("\n== 5. 窗口未知时的兜底（不许崩、不许返回 0） ==")
_b = loop._resolve_context_budget({}, _cfg(MODELS, "nowin"), "nowin")
check("无窗口字段 → 兜底 200K × 0.55 = 110000", _b == 110000, _b)
_b = loop._resolve_context_budget({"default_context_window": 400000},
                                  _cfg(MODELS, "nowin"), "nowin")
check("可配 default_context_window=400K → 220000", _b == 220000, _b)
_b = loop._resolve_context_budget({}, {"models": []}, "nope")
check("config 里完全没有 models → 仍返回正整数", isinstance(_b, int) and _b > 0, _b)
_b = loop._resolve_context_budget({}, None, None)
check("config=None 不抛异常", isinstance(_b, int) and _b > 0, _b)

print("\n== 6. enforce_context_budget 接受外部预算（口径统一） ==")
import inspect
_src = inspect.getsource(loop.enforce_context_budget)
check("enforce_context_budget 有 budget 形参", "budget=None" in _src)
check("enforce_context_budget 有 config 形参", "config=None" in _src)
# 传 budget=0 应短路返回、不触发压缩
_msgs = [{"role": "user", "content": "x" * 100}]
_tok, _act = loop.enforce_context_budget(_msgs, {}, None, budget=0)
check("budget=0 时短路返回空动作", _act == "" and _tok >= 0, (_tok, _act))

print("\n== 7. 工具名候选建议 ==")
_valid = {"Bash", "Read", "Edit", "Write", "Glob", "Grep", "SearchCodebase",
          "CodeReview", "SubAgent"}
check("大小写不同也能纠对（bash→Bash）",
      loop._suggest_tool_name("bash", _valid) == ["Bash"],
      loop._suggest_tool_name("bash", _valid))
check("缩写/驼峰不同也能纠对（codereview→CodeReview）",
      "CodeReview" in loop._suggest_tool_name("codereview", _valid),
      loop._suggest_tool_name("codereview", _valid))
check("★ 风马牛不相及的名字不硬猜（DeepSeek V4.1-Flash → 无候选）",
      loop._suggest_tool_name("DeepSeek V4.1-Flash", _valid) == [],
      loop._suggest_tool_name("DeepSeek V4.1-Flash", _valid))
check("完全不相干的短名不瞎猜（Zzz→无候选）",
      loop._suggest_tool_name("Zzz", _valid) == [],
      loop._suggest_tool_name("Zzz", _valid))

print("\n== 8. 纠错文案：三要素齐全 ==")
_t = loop._unknown_tool_text("Flash", _valid)
check("① 明确说工具不存在", "不存在" in _t, _t[:80])
check("② 给出候选名", "Bash" in _t, _t[:150])
check("③ 附上真实可用清单", "SearchCodebase" in _t and "SubAgent" in _t, _t[:250])
check("④ 提醒别把模型名当工具名", "模型名称" in _t or "档位" in _t, _t[:350])

print("\n== 9. ★ 端到端：不存在的工具名绝不进 execute（核心） ==")


def _run_with_tool(tool_name, tool_args):
    """用假 provider 驱动 run_agent，返回 (events, exec_calls)。"""
    state = {"n": 0}

    def fake(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
        state["n"] += 1
        if state["n"] == 1:
            yield {"type": "text", "text": "我来调用"}
            yield {"type": "tool_calls", "calls": [{
                "id": "call_x", "type": "function",
                "function": {"name": tool_name, "arguments": json.dumps(tool_args)},
            }]}
        else:
            yield {"type": "text", "text": "收到，已纠正"}
        yield {"type": "usage", "usage": {"prompt_tokens": 0, "completion_tokens": 5}}
        yield {"type": "done", "finish_reason": "stop"}

    _orig_chat = providers.chat
    providers.chat = fake
    exec_calls = []

    def _stub(name, args, ctx=None):
        exec_calls.append(name)
        return "[ok]", []

    _orig_exec = loop.toolmod.execute
    loop.toolmod.execute = _stub
    events = []
    cfg = _cfg(MODELS, "big", {"max_turns": 4, "max_tokens": 1024,
                               "auto_context": False, "auto_code_review": False,
                               "permission_mode": "ask"})
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            loop.run_agent({"content": "测试", "images": []}, [], ROOT, cfg,
                           events.append,
                           permission_callback=lambda *a, **k: True,
                           abort_check=None, conv_id="ctx-budget-test")
    finally:
        providers.chat = _orig_chat
        loop.toolmod.execute = _orig_exec
    return events, exec_calls


_events, _calls = _run_with_tool("Flash", {"command": "echo hi"})
check("★ 幻觉工具名 Flash 一次都没被执行", _calls == [], _calls)
_unknown_err = [e for e in _events
                if e.get("type") == "tool" and e.get("status") == "error"]
check("有 tool 事件被标成 error", len(_unknown_err) >= 1,
      [e.get("status") for e in _events if e.get("type") == "tool"])
check("error 文案说明了工具不存在",
      bool(_unknown_err) and "不存在" in str(_unknown_err[0].get("output", "")),
      _unknown_err[:1])
_notices = [e.get("text", "") for e in _events if e.get("type") == "notice"]
check("给用户发了拦截提示", any("不存在的工具" in t for t in _notices), _notices)
check("任务仍正常收尾（有 done）",
      any(e.get("type") == "done" for e in _events),
      [e.get("type") for e in _events])

print("\n== 10. ★ 反向：合法工具名不被误拦（别拦过头） ==")
_events2, _calls2 = _run_with_tool("Bash", {"command": "echo hi"})
check("合法工具 Bash 被正常执行", _calls2 == ["Bash"], _calls2)
_err2 = [e for e in _events2
         if e.get("type") == "tool" and e.get("status") == "error"]
check("合法工具不产生『工具不存在』error", _err2 == [], _err2[:1])
_notices2 = [e.get("text", "") for e in _events2 if e.get("type") == "notice"]
check("合法工具不产生『不存在的工具』提示",
      not any("不存在的工具" in t for t in _notices2), _notices2)

print("\n== 11. 反向：MCP 工具名（带前缀）也不能被误拦 ==")
# MCP 工具名形如 mcp__server__tool，注册表里有就应放行
_orig_schemas = loop.toolmod.get_all_tool_schemas
loop.toolmod.get_all_tool_schemas = lambda pd, cfg=None: (
    _orig_schemas(pd, cfg) + [{"type": "function", "function": {
        "name": "mcp__demo__ping", "description": "x", "parameters": {}}}])
try:
    _events3, _calls3 = _run_with_tool("mcp__demo__ping", {})
    check("注册表里的 MCP 工具名被放行", _calls3 == ["mcp__demo__ping"], _calls3)
finally:
    loop.toolmod.get_all_tool_schemas = _orig_schemas

print("\n== 11b. ★★ 反向（回归自 2026-09-19 真实踩到）：工具表变窄时绝不误拦 ==")
# 闸门曾错误地用"发给模型的那份 tool_schemas"当白名单。但那份表会因为多种
# **正常**原因变窄（轻量模型过滤 / MCP 未就绪 / schema 生成失败），
# 于是本该可用的工具被批量误拦 —— 实测把一个精简 config 下的 Plan 拦掉，
# 连带把 `_test_tool_args_parse_error.py` 打成红的。
# 现在闸门改为只认注册表里的内置工具名，与"发给模型的表"解耦。
def _run_with_schemas_override(tool_name, tool_args, fake_schemas):
    """工具表被替换成 fake_schemas 时，注册表里存在的工具仍须放行。"""
    state = {"n": 0}

    def fake(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
        state["n"] += 1
        if state["n"] == 1:
            yield {"type": "tool_calls", "calls": [{
                "id": "call_y", "type": "function",
                "function": {"name": tool_name, "arguments": json.dumps(tool_args)},
            }]}
        else:
            yield {"type": "text", "text": "ok"}
        yield {"type": "usage", "usage": {"prompt_tokens": 0, "completion_tokens": 1}}
        yield {"type": "done", "finish_reason": "stop"}

    _orig_chat = providers.chat
    _orig_schemas = loop.toolmod.get_all_tool_schemas
    providers.chat = fake
    loop.toolmod.get_all_tool_schemas = lambda pd, cfg=None: list(fake_schemas)
    calls = []

    def _stub(name, args, ctx=None):
        calls.append(name)
        return "[ok]", []

    _orig_exec = loop.toolmod.execute
    loop.toolmod.execute = _stub
    events = []
    cfg = _cfg(MODELS, "big", {"max_turns": 3, "max_tokens": 512,
                               "auto_context": False, "auto_code_review": False,
                               "permission_mode": "ask"})
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            loop.run_agent({"content": "t", "images": []}, [], ROOT, cfg,
                           events.append, permission_callback=lambda *a, **k: True,
                           abort_check=None, conv_id="ctx-budget-test-2")
    finally:
        providers.chat = _orig_chat
        loop.toolmod.get_all_tool_schemas = _orig_schemas
        loop.toolmod.execute = _orig_exec
    return events, calls


# 模拟"工具表被收窄"：只发一个无关工具，但调用的是注册表里真实存在的 Plan
_narrow = [{"type": "function", "function": {"name": "NarrowOnly",
                                             "description": "x", "parameters": {}}}]
_ev, _cl = _run_with_schemas_override("Plan", {"summary": "s", "steps": []}, _narrow)
check("★ 工具表被收窄时，注册表里的 Plan 仍被放行（不误拦）",
      _cl == ["Plan"], _cl)
_note = [e.get("text", "") for e in _ev if e.get("type") == "notice"]
check("★ 不产生『不存在的工具』误报",
      not any("不存在的工具" in t for t in _note), _note)

print("\n== 11c. 反向：mcp__ 前缀工具不参与『不存在』判定 ==")
_ev_m, _cl_m = _run_with_schemas_override("mcp__whatever__tool", {}, _narrow)
check("mcp__ 工具即使在当前表里看不到也放行（运行时才知道）",
      _cl_m == ["mcp__whatever__tool"], _cl_m)

print("\n== 12. 源码级：闸门位置必须早于权限判定（防退化） ==")
_src_loop = open(os.path.join(ROOT, "agent", "loop.py"),
                 encoding="utf-8", errors="replace").read()
_pos_gate = _src_loop.find("unknown_tool")
_pos_exec = _src_loop.find("def execute")
check("loop.py 里存在 unknown_tool 闸门标记", _pos_gate > 0, _pos_gate)
check("runner 里先判 unknown_tool 再判 parse_error（执行阶段顺序）",
      _src_loop.find("if _unknown:") < _src_loop.find("elif pe is not None:"),
      (_src_loop.find("if _unknown:"), _src_loop.find("elif pe is not None:")))
check("★ 闸门白名单取自注册表 TOOLS，不取自发给模型的 tool_schemas",
      'getattr(toolmod, "TOOLS"' in _src_loop, None)

print(f"\n结果: {ok} 通过 / {fail} 失败")
sys.exit(1 if fail else 0)

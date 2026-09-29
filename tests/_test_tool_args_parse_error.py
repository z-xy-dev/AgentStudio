# -*- coding: utf-8 -*-
"""工具参数 JSON 解析失败 → 必须【跳过执行】，绝不能用空字典继续跑。

背景（2026-09-17 用户实际踩到）：
模型输出的 Plan 参数被截断（单条 JSON 3662 字符、引号/括号不闭合）→
loop 解析失败 → 旧代码把 args 重置为 {} 但【仍然继续执行】→
_plan("", []) 走到底 → 弹出一个空的「实施计划审批」框。
试想如果是 Write/Edit 被截断，被重置成 {} 后照跑，就会写出空文件 / 错文件。

修法：解析失败时标记 parse_error → 权限判定判为 allowed=False → 执行阶段
直接以 error 状态把错误交回模型，让它修参数重试，绝不落地任何副作用。

本文件用假 provider 驱动 run_agent（不联网、不花钱），覆盖三件事：
  1) 坏参数 + 替换 execute 为记录桩：证明工具【一次都没被执行】；
  2) 坏参数 + 不替换 execute + 走「无审批通道」分支：证明真实的 _plan 也不会
     被调用、不会 emit plan_submitted（即不会弹出空计划框）——这条走的是真代码；
  3) 正向对照：合法参数照常执行，证明这个闸门没有拦过头。

非空转验证：把 loop.py 里的 parse_error 闸门打回原形后，本文件会变红
（实测：核心断言拿到 [('Plan', {})]，plan_submitted 也会冒出来）。
"""
import io
import json
import contextlib
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent import loop  # noqa: E402

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")


# 模拟"被截断"的工具参数：引号/括号都不闭合，json.loads 必炸。
BROKEN_PLAN_ARGS = (
    '{"summary": "给 Python / Java 代码执行补上与 JS 同级别的隔离", '
    '"steps": [{"id": 1, "title": "新建 pyBoot.py", "risk": "low"'
)
VALID_WRITE_ARGS = json.dumps(
    {"path": "nonexistent_probe_file_xyz.py", "content": "# probe\n"})

CFG = {
    "main": {"provider": "deepseek", "api_key": "x", "base_url": "http://localhost:9",
             "model": "m", "id": "usd_m"},
    "agent": {"max_turns": 4, "max_tokens": 1024, "auto_context": False,
              "max_context_tokens": 90000, "auto_code_review": False,
              "permission_mode": "ask", "usd_to_cny": 7.2},
    "helper": {"provider": "openai-compatible", "api_key": "x",
               "base_url": "http://localhost:9", "model": "h", "id": "helper"},
    "models": [{"id": "usd_m", "pricing": {"input": 1.0, "output": 2.0,
                                           "currency": "USD", "unit": 1000000}}],
}


def make_fake(tool_name, tool_args_raw):
    """第 1 轮吐一个指定参数的工具调用；之后只吐文本，让循环正常收尾。"""
    state = {"calls": 0}

    def fake(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
        state["calls"] += 1
        i = state["calls"]
        if i == 1:
            yield {"type": "text", "text": "我先调用工具"}
            yield {"type": "tool_calls", "calls": [{
                "id": "call_bad", "type": "function",
                "function": {"name": tool_name, "arguments": tool_args_raw},
            }]}
        else:
            yield {"type": "text", "text": "收到，已调整"}
        yield {"type": "usage", "usage": {"prompt_tokens": 0, "completion_tokens": 5}}
        yield {"type": "done", "finish_reason": "stop"}

    return fake, state


def run(tool_name, tool_args_raw, plan_callback=None, stub_execute=True):
    """驱动一轮 run_agent，返回 (events, exec_calls, plan_calls)。

    stub_execute=True 时把 toolmod.execute 换成记录桩（不ouch文件系统）。
    """
    from agent import providers
    fake, _state = make_fake(tool_name, tool_args_raw)
    providers.chat = fake

    exec_calls = []
    plan_calls = []

    def _fake_execute(name, args, ctx=None):
        exec_calls.append((name, dict(args) if isinstance(args, dict) else args))
        return f"[已执行] {name}", []

    _orig_execute = loop.toolmod.execute
    if stub_execute:
        loop.toolmod.execute = _fake_execute
    events = []
    logbuf = io.StringIO()
    try:
        with contextlib.redirect_stderr(logbuf):
            loop.run_agent(
                {"content": "测试", "images": []}, [], ROOT, CFG, events.append,
                permission_callback=lambda *a, **k: True,   # 一律批准，排除"因权限没跑"
                abort_check=None, conv_id="tool-args-parse-test",
                plan_callback=plan_callback,
            )
    finally:
        if stub_execute:
            loop.toolmod.execute = _orig_execute
    return events, exec_calls, plan_calls


print("== 1. 坏参数（截断 JSON）：工具绝不能被用空参数执行 ==")
events, exec_calls, plan_calls = run(
    "Plan", BROKEN_PLAN_ARGS, plan_callback=lambda p: True)

check("坏参数的工具一次都没被执行（核心断言）", exec_calls == [], exec_calls)

_err = [e for e in events if e.get("type") == "tool" and e.get("status") == "error"]
check("有一个 tool 事件被标成 error", len(_err) >= 1,
      [e.get("status") for e in events if e.get("type") == "tool"])
check("error 文案说清了是参数 JSON 的问题",
      bool(_err) and "参数" in str(_err[0].get("output", ""))
      and "JSON" in str(_err[0].get("output", "")), _err[:1])

_notices = [e.get("text", "") for e in events if e.get("type") == "notice"]
check("给用户发了'已跳过执行'的提示",
      any("跳过执行" in t for t in _notices), _notices)
check("提示里明确写了不会写入文件",
      any("不会写入任何文件" in t for t in _notices), _notices)
check("旧的误导文案'参数已被重置为空字典'已消失",
      not any("参数已被重置为空字典" in t for t in _notices), _notices)
check("任务正常收尾（有 done）", any(e.get("type") == "done" for e in events),
      [e.get("type") for e in events])

print("\n== 2. 真实 _plan 不会被调用：不弹空计划框（走真代码，不替换 execute）==")
# plan_callback=None → 若 _plan("", []) 真的跑到底，会 emit plan_submitted（空计划框）。
events2, _ec2, _pc2 = run("Plan", BROKEN_PLAN_ARGS, plan_callback=None,
                          stub_execute=False)
_submitted = [e for e in events2 if e.get("type") == "plan_submitted"]
check("★ 没有 emit plan_submitted（不会弹出空计划框）", _submitted == [],
      _submitted[:1])
_err2 = [e for e in events2 if e.get("type") == "tool" and e.get("status") == "error"]
check("真实的坏参数路径同样被标成 error", len(_err2) >= 1,
      [e.get("type") for e in events2])
check("仍然正常收尾（有 done）", any(e.get("type") == "done" for e in events2),
      [e.get("type") for e in events2])

print("\n== 3. 正向对照：合法参数照常执行（闸门没拦过头）==")
events3, exec_calls3, _pc3 = run("Write", VALID_WRITE_ARGS)
check("合法参数的工具被正常执行了",
      any(n == "Write" for n, _ in exec_calls3), exec_calls3)
check("传入工具的参数就是原始参数，没有被重置",
      any(n == "Write" and a.get("path") == "nonexistent_probe_file_xyz.py"
          for n, a in exec_calls3), exec_calls3)
_err3 = [e for e in events3 if e.get("type") == "tool" and e.get("status") == "error"]
check("合法参数不会产生参数格式 error", _err3 == [], _err3[:1])

print(f"\n结果: {ok} 通过 / {fail} 失败")
sys.exit(1 if fail else 0)

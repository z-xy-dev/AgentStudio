"""端到端：近似重复软熔断必须在**真实 run_agent 循环**里生效。

═══ 为什么必须端到端（2026-09-23）═══

`_test_churn_guard.py`(38 项) 证明的是"归一化与阈值逻辑对"、
"loop.py 里有那几行代码"。但项目血泪教训是：**跨组件链路的失效点恰恰在接缝处**
（上一轮 Grep 取回通道就是"函数都对、链路不通"）。所以这里用 mock provider
强制模型不断挪 offset，把整条链路跑通：

    mock 模型产出 Read(offset 递增)
      → 工具真执行
      → _churn.observe 累计
      → 第 5 次注入提醒 / 第 8 次截断
      → 通知真的从事件流里出来
"""

import os
import sys
import json
import shutil
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import agent.loop as L  # noqa: E402
from agent import churn_guard as CG  # noqa: E402

_p = 0
_f = 0


def check(name, cond, extra=""):
    global _p, _f
    if cond:
        _p += 1
        print(f"  ok   {name}")
    else:
        _f += 1
        print(f"  FAIL {name}" + (f"  → {extra}" if extra != "" else ""))


class _FakeTrace:
    def __init__(self, *a, **k):
        self.model_id = "test"
        self.status = "running"

    def set_status(self, s):
        self.status = s

    def record_model_call(self, *a, **k):
        pass

    def record_tool_call(self, *a, **k):
        pass

    def record_budget_action(self, *a, **k):
        pass


# 让假模型连续 N 次读同一个文件、每次 offset 递增 —— 精确熔断永远抓不到。
_N = 10
_TURNS_READ = _N


def _make_offset_churn_chat(state):
    def fake_chat(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
        state["turn"] += 1
        if state["turn"] > _TURNS_READ:
            yield {"type": "text", "text": "结束。"}
            yield {"type": "done", "finish_reason": "stop"}
            return
        off = state["turn"] * 40
        yield {"type": "tool_calls",
               "calls": [{"id": f"c{state['turn']}", "type": "function",
                          "function": {"name": "Read",
                                       "arguments": json.dumps(
                                           {"path": "target.py", "offset": off, "limit": 50})}}]}
        yield {"type": "done", "finish_reason": "tool_calls"}
    return fake_chat


def _run(agent_cfg, conv_id, project_dir):
    state = {"turn": 0}
    L.providers.chat = _make_offset_churn_chat(state)
    L.harness.TraceRecorder = _FakeTrace
    L.harness.call_cost_cny = lambda *a, **k: 0.0

    events = []

    def emit(e):
        events.append(e)

    config = {"main": {"id": "test", "provider": "openai-compatible", "model": "x"},
              "agent": agent_cfg}
    L.run_agent(
        new_user={"content": "反复读同一个文件的不同片段"},
        history=[],
        project_dir=project_dir,
        config=config,
        emit=emit,
        permission_callback=None,
        abort_check=None,
        conv_id=conv_id,
        plan_callback=None,
        balance_watch=None,
    )
    return events, state


_tmp = tempfile.mkdtemp(prefix="_tmp_churn_e2e_")
try:
    # 造一个够大的目标文件，让 Read 每次都真有内容返回
    with open(os.path.join(_tmp, "target.py"), "w", encoding="utf-8") as f:
        for i in range(600):
            f.write(f"def func_{i}():\n    return {i}\n")

    agent_cfg = {
        "max_context_tokens": 200000,
        "long_task_mode": False,
        "enable_auto_retrieval": False,
        "max_turns": 30,
    }

    print("[1] 端到端：mock 模型连续 10 次 Read(offset 递增) → 近似重复防线应生效")
    events, state = _run(agent_cfg, "churne2e", _tmp)

    check("mock 模型确实产出了多次调用（前提成立）", state["turn"] >= CG.WARN_AT,
          state["turn"])

    notices = [e.get("text", "") for e in events if e.get("type") == "notice"]
    all_notice = " | ".join(notices)
    check("★ 出现了「同一目标上重复/打转」的通知（防线在真实循环里生效）",
          any(("打转" in t) or ("重复" in t) for t in notices), notices[:4])

    warn_hit = any("已提醒它收敛" in t for t in notices)
    hard_hit = any("系统已熔断" in t for t in notices)
    check(f"★ 第 {CG.WARN_AT} 次的软提醒通知真的发出了", warn_hit, notices[:6])
    check(f"★ 第 {CG.HARD_AT} 次的硬熔断通知真的发出了", hard_hit, notices[:6])

    # 硬熔断必须让后续工具输出真的变短（不是只发通知）
    tool_events = [e for e in events if e.get("type") == "tool"]
    outs = [len(str(e.get("output") or "")) for e in tool_events]
    check("确实有工具输出事件", len(outs) >= 2, len(outs))
    if outs:
        # 前 4 次是完整输出，之后（尤其硬熔断后）应显著变短
        early = max(outs[:4]) if len(outs) >= 4 else max(outs)
        late = outs[-1]
        check("★ 硬熔断后输出真的被截短（不只是发通知）", late < early,
              f"early_max={early} late={late}")

finally:
    shutil.rmtree(_tmp, ignore_errors=True)


print()
print(f"{_p} passed, {_f} failed")
sys.exit(0 if _f == 0 else 1)

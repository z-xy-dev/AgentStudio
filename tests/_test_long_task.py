"""长任务不中断模式的回归测试：用 mock provider 驱动 run_agent，
验证 finish_reason=='length' 时自动续写按 max_auto_continue 上限停止，
且整轮循环不崩、不无限续写。

本机 HTTPS 被禁，无法跑真实模型，故全程 mock。
"""
import sys, os, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import agent.loop as L


class _FakeTrace:
    def __init__(self, *a, **k):
        self.model_id = "test"
        self.status = "running"
    def set_status(self, s): self.status = s
    def record_model_call(self, *a, **k): pass


def _make_fake_chat(finish_sequence):
    """finish_sequence: 每次调用返回的 finish_reason 列表（按顺序消费）。"""
    seq = list(finish_sequence)
    def fake_chat(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
        fr = seq.pop(0) if seq else "stop"
        # 模拟被截断的长回答 + 正常回答
        if fr == "length":
            yield {"type": "text", "text": "这是一段很长的回答的前半部分，" * 30}
        else:
            yield {"type": "text", "text": "最终完整回答。"}
        yield {"type": "done", "finish_reason": fr}
    return fake_chat


def _run(finish_sequence, agent_cfg):
    L.providers.chat = _make_fake_chat(finish_sequence)
    L.harness.TraceRecorder = _FakeTrace
    L.harness.call_cost_cny = lambda *a, **k: 0.0

    events = []
    def emit(e): events.append(e)

    config = {"main": {"id": "test", "provider": "openai-compatible", "model": "x"},
              "agent": agent_cfg}
    produced = L.run_agent(
        new_user={"content": "做一个很长的任务"},
        history=[],
        project_dir="C:/tmp/_lt_test",
        config=config,
        emit=emit,
        permission_callback=None,
        abort_check=None,
        conv_id="t1",
        plan_callback=None,
        balance_watch=None,
    )
    return events, produced


def _count(events, t):
    return sum(1 for e in events if e.get("type") == t)


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + extra))
    return cond


if __name__ == "__main__":
    ok = True
    # 场景1：连续 5 次被截断，但 max_auto_continue=3 → 自动续写 3 次后停（发手动继续提示）
    ev, prod = _run(["length"] * 5,
                    {"long_task_mode": True, "max_turns": 50, "max_tokens": 100,
                     "max_auto_continue": 3, "max_turns_hard": 300, "max_cost_per_run": 0})
    n_auto = _count(ev, "notice")
    # 应有 3 条"已自动续写（k/3）"通知，且最终有 1 条手动继续提示
    # ★ 精确只数 notice（不要把文本事件里的"已自动续写 X 次"误算）—— 收尾
    #   文本里也会包含这句，是给 LLM/用户读的最终总结，不属于"自动续写通知"。
    auto_continue = [e for e in ev if e.get("type") == "notice"
                     and "已自动续写（" in e.get("text", "")]
    manual = [e for e in ev if e.get("type") == "notice"
              and ("自动续写已达上限" in e.get("text", "")
                   or "你可以发送「继续」" in e.get("text", ""))]
    ok &= check("场景1 自动续写恰好 3 次", len(auto_continue) == 3, f"got {len(auto_continue)}")
    ok &= check("场景1 超限后发手动继续提示", len(manual) == 1, f"got {len(manual)}")
    ok &= check("场景1 产生 done 事件", _count(ev, "done") >= 1)

    # 场景2：关掉 long_task_mode → 第一次截断就停，发手动继续提示，不外自动续写
    ev2, _ = _run(["length", "length"],
                  {"long_task_mode": False, "max_turns": 50, "max_tokens": 100,
                   "max_auto_continue": 3, "max_turns_hard": 300, "max_cost_per_run": 0})
    auto2 = [e for e in ev2 if e.get("type") == "notice"
             and "已自动续写（" in e.get("text", "")]
    manual2 = [e for e in ev2 if e.get("type") == "notice"
               and ("自动续写已达上限" in e.get("text", "")
                    or "你可以发送「继续」" in e.get("text", ""))]
    ok &= check("场景2 关闭后不自动续写", len(auto2) == 0, f"got {len(auto2)}")
    ok &= check("场景2 关闭后发手动提示", len(manual2) == 1, f"got {len(manual2)}")

    # 场景3：正常（无截断）不触发任何续写/提示
    ev3, _ = _run(["stop"],
                  {"long_task_mode": True, "max_turns": 50, "max_tokens": 100,
                   "max_auto_continue": 3, "max_turns_hard": 300, "max_cost_per_run": 0})
    auto3 = [e for e in ev3 if e.get("type") == "notice"
             and "已自动续写（" in e.get("text", "")]
    ok &= check("场景3 正常无续写", len(auto3) == 0, f"got {len(auto3)}")

    print("RESULT:", "ALL PASS" if ok else "HAS FAIL")
    sys.exit(0 if ok else 1)

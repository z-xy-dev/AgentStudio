"""回归测试：子 Agent 必须有时间预算，超时带部分结果返回（2026-09-25 主人要求）。

背景：一个子 Agent 跑 `python _run_all_tests.py` 整整 12 分 23 秒，期间主循环
完全阻塞。可见性修好之后用户能看见"在跑什么"，但"跑多久"仍无上限 ——
一个卡住的子任务能让主任务无限期挂起。

设计取舍（为什么不是直接掐断）：
- 直接抛异常/返回空 → 前面十几轮白干，主 Agent 只看到"[子 Agent 错误]"，
  用户也不知道做到哪一步。**静默失败是最坏的一种**。
- 正确做法：跑满预算就把"已完成 N 轮 + 最后在做啥"如实交回去，
  由主 Agent 决定继续 / 换做法 / 如实告诉用户没跑完。

本测试锁死：
1. 超时机真的会触发；
2. 返回里必须明说"未完成"（不能混在"完成"里让主 Agent 误用残缺结论）；
3. 超时必须向用户发通知（不能静默）；
4. 默认 900s；配 0 = 不限时（保持旧行为，默认零影响原则）。
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import agent.providers as prov
import agent.tools.subagent as sa
import agent.tools.registry as reg


def _run_subagent(cfg, sleep_per_tool=0.0, max_tool_turns=99):
    """跑一次 _subagent：每轮都返回一个 Bash 工具调用（让它一直忙）。"""
    captured = []
    n = {"i": 0}

    def fake_chat(prov_cfg, messages, tools=None, max_tokens=0, temperature=0):
        n["i"] += 1
        if n["i"] <= max_tool_turns:
            yield {"type": "tool_calls", "calls": [
                {"id": "c%d" % n["i"], "function": {"name": "Bash",
                 "arguments": '{"command": "echo step"}'}}]}
        else:
            yield {"type": "text", "text": "全部通过"}
        yield {"type": "done", "reason": "stop"}

    def fake_exec(name, args, ctx):
        if sleep_per_tool:
            time.sleep(sleep_per_tool)
        return ("OK", None)

    old_chat, old_exec = prov.chat, reg.execute
    try:
        prov.chat, reg.execute = fake_chat, fake_exec
        out = sa._subagent(".", "跑全量回归", config=cfg,
                           emit=lambda ev: captured.append(ev))
    finally:
        prov.chat, reg.execute = old_chat, old_exec
    return out, captured


# ── 1. 超时真的会触发，且明说"未完成" ────────────────────────────────
def test_timeout_triggers_and_marks_unfinished():
    cfg = {"agent": {"subagent_time_budget_s": 1}}
    out, captured = _run_subagent(cfg, sleep_per_tool=0.7)

    assert "未完成" in out, (
        f"跑满时间预算后返回里必须明说'未完成'，否则主 Agent 会把残缺结论当完整结论用。\n"
        f"实际返回:\n{out[:400]}"
    )
    assert "时间预算" in out, f"必须说明是时间预算到了。实际:\n{out[:400]}"
    # 不能同时宣称"完成"
    assert "子任务完成" not in out, (
        f"超时返回不能出现'子任务完成'字样（会误导主 Agent）。实际:\n{out[:300]}"
    )
    print("  ✓ 超时触发并在返回里明说'未完成'（且不出现'完成'字样）")


# ── 2. 超时必须通知用户（不能静默）─────────────────────────────────────
def test_timeout_notifies_user():
    cfg = {"agent": {"subagent_time_budget_s": 1}}
    out, captured = _run_subagent(cfg, sleep_per_tool=0.7)

    notices = [e.get("text", "") for e in captured if e.get("type") == "notice"]
    hit = [t for t in notices if "时间预算" in t or "小助手" in t]
    assert hit, (
        f"超时必须发一条面向用户的通知（否则用户不知道为什么停了）。\n实际 notices: {notices}"
    )
    print(f"  ✓ 超时发了用户通知: {hit[0][:60]}")


# ── 3. 超时要说清"停在哪一步"和"已完成几轮" ────────────────────────────
def test_timeout_reports_progress():
    cfg = {"agent": {"subagent_time_budget_s": 1}}
    out, captured = _run_subagent(cfg, sleep_per_tool=0.7)

    assert "已完成" in out and "轮" in out, (
        f"超时返回必须说明已完成几轮，让主 Agent 判断进度。实际:\n{out[:400]}"
    )
    assert "最后在做" in out, (
        f"超时返回必须说明最后在做哪一步。实际:\n{out[:400]}"
    )
    print("  ✓ 超时返回含'已完成 N 轮' + '最后在做…'")


# ── 4. 配 0 = 不限时（保持旧行为）──────────────────────────────────────
def test_zero_disables_budget():
    cfg = {"agent": {"subagent_time_budget_s": 0}}
    # LLM 第 3 轮给结论，工具执行不 sleep → 远快于任何预算
    out, captured = _run_subagent(cfg, sleep_per_tool=0.0, max_tool_turns=2)
    assert "未完成" not in out, (
        f"预算配 0 应完全不限时（保持旧行为），不该报未完成。实际:\n{out[:300]}"
    )
    print("  ✓ 预算配 0 → 不限时（旧行为不变）")


# ── 5. 默认值是 900s（够跑测试套件，又能兜住失控）─────────────────────
def test_default_budget_value():
    src_path = os.path.join(ROOT, "agent", "tools", "subagent.py")
    with open(src_path, encoding="utf-8") as f:
        src = f.read()
    # 默认常量与 except 兜底都应是 900
    assert src.count("_time_budget_s = 900") >= 2, (
        "默认时间预算应为 900s（声明处 + 异常兜底处），当前源码里不足 2 处"
    )
    assert '"subagent_time_budget_s", 900' in src, (
        "config 读取的默认值也必须是 900"
    )
    print("  ✓ 默认预算 900s（声明 + 兜底 + config 默认值三处一致）")


# ── 6. 正常跑完不受影响（回归）─────────────────────────────────────────
def test_normal_completion_unaffected():
    cfg = {"agent": {"subagent_time_budget_s": 900}}
    out, captured = _run_subagent(cfg, sleep_per_tool=0.0, max_tool_turns=2)
    assert "未完成" not in out, (
        f"正常跑完不该被判超时。实际:\n{out[:300]}"
    )
    assert "子任务完成" in out, f"正常跑完应显示'子任务完成'。实际:\n{out[:300]}"
    print("  ✓ 正常跑完显示'子任务完成'，不受预算逻辑影响")


if __name__ == "__main__":
    print("=== 子 Agent 时间预算测试（2026-09-25 主人'全流程可视化'要求）===")
    test_timeout_triggers_and_marks_unfinished()
    test_timeout_notifies_user()
    test_timeout_reports_progress()
    test_zero_disables_budget()
    test_default_budget_value()
    test_normal_completion_unaffected()
    print("\nALL PASS: 6/6")

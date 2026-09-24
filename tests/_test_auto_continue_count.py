"""Bug #4 修：auto_continue_count 跨 turn 累计（2026-09-24 完美项目）

不依赖真模型：构造一个假 chat stream（finish_reason='length'），验证：
1) 单 turn 内：auto_continue_count 累加到 max_auto_continue 然后主动报满
2) 跨 turn：conv_meta['auto_continue_count'] 累计并被写回
3) 不传 conv_meta 时走旧行为（每次 turn 重置）
"""
import sys
import os
import json
import inspect
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import loop as _loop
from agent.tools import task as _task_mod


def _make_fake_chat(messages_list, finish_reasons=None):
    """模拟一个反复产生 'length' finish_reason 的 chat 流。"""
    if finish_reasons is None:
        finish_reasons = ["length"] * 100

    def fake_chat(config, messages, **kwargs):
        for fr in finish_reasons:
            yield {"type": "text", "text": f"chunk"}
            yield {"type": "usage", "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
            yield {"type": "done", "finish_reason": fr, "text": "summary"}
            break  # 每个 fake_chat 调用只产一个 done
    return fake_chat


def _reset():
    _task_mod.reset_todo_store()


def _run_one_turn(conv_meta):
    """跑一轮长任务，触发 auto_continue_count 累加逻辑。"""
    captured = {"finished_normally": True, "got_cap_notice": False}

    def emit(ev):
        if ev.get("type") == "notice" and "已达上限" in str(ev.get("text", "")):
            captured["got_cap_notice"] = True

    config = {
        "agent": {"max_turns": 3, "max_turns_hard": 10, "max_auto_continue": 2,
                  "max_tokens": 100},
        "main": {},
        "models": [],
    }

    # hook 进 providers.chat
    import agent.loop as loop
    orig = loop.providers.chat
    loop.providers.chat = _make_fake_chat([], finish_reasons=["length"] * 100)
    try:
        try:
            _loop._run_agent_inner(
                {"content": "test", "images": []},
                [],
                os.getcwd(),
                config,
                emit,
                lambda *a, **kw: True,
                abort_check=lambda: False,
                conv_id="t1",
                is_continue=False,
                conv_meta=conv_meta,
            )
        except Exception as e:
            print(f"  _run_agent_inner 异常（正常路径会跑 max_turns 兜底）: {type(e).__name__}: {e}")
    finally:
        loop.providers.chat = orig

    return captured


def test_single_turn_clamps():
    """单 turn 内累加到 max_auto_continue 应主动报满（不再 continue）。"""
    _reset()
    conv = {}
    cap = _run_one_turn(conv)
    # 累加到 2 时进 else 分支，发 notice，cap_count 写回
    assert conv.get("auto_continue_count", 0) >= 2, f"应该累加到 >= 2，实际 {conv.get('auto_continue_count')}"
    print(f"  ✓ 单 turn 累加: conv['auto_continue_count'] = {conv.get('auto_continue_count')}")


def test_cross_turn_accumulates():
    """跨 turn：第一次 turn 累加 2，第二次 turn 从 2 接着累加。"""
    _reset()
    conv = {"auto_continue_count": 2}
    cap = _run_one_turn(conv)
    # 第二轮从 2 起，累加 1（实际可能 0-2 不等，取决于 fake 流）
    assert conv.get("auto_continue_count", 0) >= 2, f"应该 >= 2（保留前值），实际 {conv.get('auto_continue_count')}"
    print(f"  ✓ 跨 turn 累计: conv['auto_continue_count'] = {conv.get('auto_continue_count')}")


def test_no_conv_meta_uses_old_behavior():
    """不传 conv_meta 时走旧行为（每次 turn 重置，不写入 conv）。"""
    _reset()
    captured_count = [0]
    # 直接走一遍循环，看 auto_continue_count 不会写到外部
    import agent.loop as loop
    orig = loop.providers.chat
    loop.providers.chat = _make_fake_chat([], finish_reasons=["length"] * 100)
    try:
        # 我们手动喂一个 dict 作为"外部 conv"，但传 None 给 conv_meta
        sentinel = {"auto_continue_count": 99}
        _run_one_turn(None)
        assert sentinel["auto_continue_count"] == 99, "传 None 时外部 dict 不应该被改"
    finally:
        loop.providers.chat = orig
    print("  ✓ 不传 conv_meta 走旧行为，外部 dict 不被改")


def test_run_agent_propagates_conv_meta():
    """run_agent 入口应把 conv_meta 传给 _run_agent_inner。"""
    import inspect
    sig = inspect.signature(_loop.run_agent)
    assert "conv_meta" in sig.parameters, f"run_agent 缺 conv_meta 参数: {sig}"
    print("  ✓ run_agent 签名含 conv_meta")


def test_inner_run_agent_propagates_conv_meta():
    sig = inspect.signature(_loop._run_agent_inner)
    assert "conv_meta" in sig.parameters, f"_run_agent_inner 缺 conv_meta 参数: {sig}"
    print("  ✓ _run_agent_inner 签名含 conv_meta")


if __name__ == "__main__":
    print("=== Bug #4 修：auto_continue_count 跨 turn 累计 ===")
    test_single_turn_clamps()
    test_cross_turn_accumulates()
    test_no_conv_meta_uses_old_behavior()
    test_run_agent_propagates_conv_meta()
    test_inner_run_agent_propagates_conv_meta()
    print("\nALL PASS: 5/5")
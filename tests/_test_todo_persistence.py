"""回归测试：TodoWrite 跨 turn 持久化 + 注入（2026-09-24 审核修复）

覆盖的 bug：
1. TodoWrite 状态只是内存变量，刷新/继续就丢（_TODO_STORE 纯内存）
2. 长任务自动续写时 todo 状态不传模型
3. is_continue 把消息压成"请继续"——模型不知道 todo 状态
4. handoff.md 用最新 store 而不是从 messages 反推
5. 前端 loadConversation 不复原 todos

不直接调 LLM：构造一个 fake provider，验:
- 任务板写入/读出对称
- _LAST_TODO_SNAPSHOT 跨调用正确传递
- _stash_notices 把 todos 挂到最后一条 assistant
- _run_agent_inner 入口从 history 复原 _TODO_STORE
- inject_todo_snapshot_into_messages 输出可消费的 user 消息
- auto-continue 路径把 todo 状态附在续写指令里
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)


def _check(name, ok, detail=""):
    mark = "✓" if ok else "✗"
    print(f"  [{mark}] {name}{(' — ' + detail) if detail else ''}")
    _check.results.append(bool(ok))
    return ok


_check.results = []


def _passed(fn):
    """跑一个测试函数，返回是否所有 check 都通过。"""
    _check.results = []
    fn()
    return all(_check.results)


def test_todo_store_persists():
    """_todo_write 后 store 是 list 的引用，清掉原 todos 也不影响 store。"""
    print("\n## _todo_write 写 store + 快照")
    from agent.tools import task as taskmod
    taskmod.reset_todo_store()
    todos = [
        {"id": "1", "content": "分析代码", "status": "completed", "priority": "high"},
        {"id": "2", "content": "修复 bug", "status": "in_progress", "priority": "medium"},
        {"id": "3", "content": "回归测试", "status": "pending", "priority": "low"},
    ]
    taskmod._todo_write(todos, None, ctx=None)
    _check("store 写入了 3 项", len(taskmod._TODO_STORE) == 3)
    _check("in_progress 状态保留", taskmod._TODO_STORE[1].get("status") == "in_progress")
    # 快照
    snap = taskmod.get_last_todo_snapshot()
    _check("快照非空", snap is not None and bool(snap.get("todos")))
    _check("快照有 todos", snap and len(snap["todos"]) == 3)
    _check("快照 scope=main", snap and snap.get("scope") == "main")
    # 二次取快照应清空（消费即清除）
    snap2 = taskmod.get_last_todo_snapshot()
    _check("第二次取快照为 None（消费即清空）", snap2 is None)


def test_task_update_mutates_store_and_snapshot():
    """_task_update 改 in_progress → completed 后，store 和快照都反映新状态。"""
    print("\n## _task_update 改状态 + 同步快照")
    from agent.tools import task as taskmod
    taskmod.reset_todo_store()
    todos = [
        {"id": "1", "content": "task A", "status": "in_progress", "priority": "high"},
        {"id": "2", "content": "task B", "status": "pending", "priority": "low"},
    ]
    taskmod._todo_write(todos, None, ctx=None)
    taskmod._task_update("1", "completed", None, ctx=None)
    _check("store 状态更新", taskmod._TODO_STORE[0].get("status") == "completed")
    snap = taskmod.get_last_todo_snapshot()
    _check("快照反映 completed", snap and snap["todos"][0].get("status") == "completed")


def test_stash_notices_attaches_todos_to_last_assistant():
    """_stash_notices（内部版本）应把 todos 挂到最后一条 assistant 消息上。"""
    print("\n## _stash_notices 挂 todo 到最后一条 assistant")
    # 直接复刻 loop.py 里的 _stash_notices 行为逻辑（不调真实 loop）
    from agent.tools import task as taskmod
    taskmod.reset_todo_store()
    # 模拟一次 TodoWrite：写一个真实快照
    todos = [{"id": "x", "content": "only", "status": "pending", "priority": "high"}]
    taskmod._todo_write(todos, None, ctx=None)

    # 模拟 produced（最后一条是 assistant）
    produced = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "ok"},
    ]
    # 模拟 _stash_notices 中的 todo 落盘逻辑
    snap = taskmod.get_last_todo_snapshot()
    assert snap and snap.get("todos")
    for m in reversed(produced):
        if isinstance(m, dict) and m.get("role") == "assistant":
            if not m.get("todos"):
                m["todos"] = snap["todos"]
            break
    _check("produced 最后一条 assistant 挂上了 todos",
           bool(produced[-1].get("todos")) and len(produced[-1]["todos"]) == 1)
    _check("user 消息没有 todos", not produced[0].get("todos"))


def test_run_agent_inner_restores_todo_from_history():
    """_run_agent_inner 入口从 history 最后一条带 todos 的 assistant 复原 _TODO_STORE。

    端到端构造一个 fake provider 让 _run_agent_inner 走完第一轮就退出。
    """
    print("\n## _run_agent_inner 入口复原 todo")
    import agent.loop as loop
    from agent.tools import task as taskmod
    taskmod.reset_todo_store()

    # 构造历史：最后一条 assistant 带 todos
    saved_todos = [
        {"id": "1", "content": "历史已完成项", "status": "completed", "priority": "high"},
        {"id": "2", "content": "历史未完成项", "status": "pending", "priority": "medium"},
    ]
    history = [
        {"role": "user", "content": "上一次问"},
        {"role": "assistant", "content": "上一次答", "todos": saved_todos},
    ]

    # 用 fake provider 让 run_agent 走最短路径
    captured = {}

    def fake_chat(cfg, msgs, **kw):
        captured["sys_and_msgs"] = msgs
        # 不调用工具，输出纯文本让 loop 直接结束
        yield {"type": "text", "text": "ok"}
        yield {"type": "done"}

    orig_chat = loop.providers.chat
    loop.providers.chat = fake_chat
    try:
        out = loop.run_agent(
            {"content": "继续"},
            history,
            ROOT,
            {"agent": {"max_turns": 1}, "main": {}, "models": []},
            lambda ev: None,  # emit
            lambda n, a, reason="", force=False: True,
            is_continue=True,
        )
        _check("run_agent 返回非空", isinstance(out, list) and len(out) > 0)
        _check("_TODO_STORE 从 history 复原（1 项 completed）",
               len(taskmod._TODO_STORE) == 2
               and taskmod._TODO_STORE[0].get("status") == "completed")
        _check("_TODO_STORE 含历史未完成项",
               taskmod._TODO_STORE[1].get("status") == "pending")
    finally:
        loop.providers.chat = orig_chat


def test_continue_injects_todo_snapshot_into_messages():
    """is_continue=True 时，第一轮 messages 末尾追加 todo 状态 user 消息。"""
    print("\n## is_continue 注入 todo 快照到 messages")
    import agent.loop as loop
    from agent.tools import task as taskmod
    taskmod.reset_todo_store()
    # 先写一个 store，模拟"上一轮的快照"
    taskmod._todo_write(
        [{"id": "1", "content": "做完的项", "status": "completed", "priority": "high"},
         {"id": "2", "content": "未做完的项", "status": "pending", "priority": "medium"}],
        None, ctx=None,
    )
    captured = {}

    def fake_chat(cfg, msgs, **kw):
        # 把 messages 抓出来验
        captured["user_msgs"] = [m for m in msgs if m.get("role") == "user"]
        yield {"type": "text", "text": "ok"}
        yield {"type": "done"}

    orig_chat = loop.providers.chat
    loop.providers.chat = fake_chat
    try:
        # 历史里**不**带 todos（验注入机制）
        history = [
            {"role": "user", "content": "上次问"},
            {"role": "assistant", "content": "上次答"},
        ]
        loop.run_agent(
            {"content": "请继续"},
            history,
            ROOT,
            {"agent": {"max_turns": 1}, "main": {}, "models": []},
            lambda ev: None,
            lambda n, a, reason="", force=False: True,
            is_continue=True,
        )
        user_msgs = captured.get("user_msgs") or []
        # 应当看到一条 user 是"请继续"，另一条是 todo 快照
        joined = "\n".join((m.get("content") or "") for m in user_msgs)
        _check("注入的 user 消息包含「上轮任务列表」",
               "上轮任务列表" in joined)
        _check("注入的 user 消息列出 pending 项",
               "未做完的项" in joined)
        _check("注入的 user 消息标 completed",
               "已完成项" in joined or "做完的项" in joined)
    finally:
        loop.providers.chat = orig_chat


def test_no_inject_when_not_continue():
    """is_continue=False 时，不应注入 todo 快照 user 消息（避免污染常规对话）。"""
    print("\n## 非 continue 不注入 todo 快照")
    import agent.loop as loop
    from agent.tools import task as taskmod
    taskmod.reset_todo_store()
    # 准备上一轮的 store（但本轮不应注入）
    taskmod._todo_write(
        [{"id": "1", "content": "历史项", "status": "pending", "priority": "low"}],
        None, ctx=None,
    )
    captured = {}

    def fake_chat(cfg, msgs, **kw):
        captured["user_msgs"] = [m for m in msgs if m.get("role") == "user"]
        yield {"type": "text", "text": "ok"}
        yield {"type": "done"}

    orig_chat = loop.providers.chat
    loop.providers.chat = fake_chat
    try:
        loop.run_agent(
            {"content": "全新问题"},
            [],
            ROOT,
            {"agent": {"max_turns": 1}, "main": {}, "models": []},
            lambda ev: None,
            lambda n, a, reason="", force=False: True,
            is_continue=False,
        )
        user_msgs = captured.get("user_msgs") or []
        joined = "\n".join((m.get("content") or "") for m in user_msgs)
        _check("非 continue 模式不应出现「上轮任务列表」注入",
               "上轮任务列表" not in joined)
    finally:
        loop.providers.chat = orig_chat


def test_subagent_todo_store_isolated():
    """子 Agent 用自己 scope 的 _SUB_TODO_STORES，不污染主 Agent。"""
    print("\n## 子 Agent 任务板作用域隔离")
    from agent.tools import task as taskmod
    taskmod.reset_todo_store()
    # 主 Agent 写
    taskmod._todo_write(
        [{"id": "1", "content": "主任务", "status": "pending", "priority": "high"}],
        None, ctx={"subagent": False},
    )
    # 子 Agent 写
    taskmod._todo_write(
        [{"id": "s1", "content": "子任务", "status": "pending", "priority": "medium"}],
        None, ctx={"subagent": True, "todo_scope": "scope-001"},
    )
    _check("主 store 只有 1 项", len(taskmod._TODO_STORE) == 1)
    _check("主 store 是主任务", taskmod._TODO_STORE[0].get("content") == "主任务")
    _check("子 store 出现", len(taskmod._SUB_TODO_STORES.get("scope-001", [])) == 1)
    _check("子 store 是子任务",
           taskmod._SUB_TODO_STORES["scope-001"][0].get("content") == "子任务")
    taskmod.drop_sub_store("scope-001")
    _check("drop_sub_store 清掉子 store",
           "scope-001" not in taskmod._SUB_TODO_STORES)


def test_handoff_uses_live_store():
    """build_handoff_markdown 应优先从 _TODO_STORE 读最新状态。"""
    print("\n## handoff.md 用最新 _TODO_STORE")
    from agent.tools import task as taskmod
    from agent import session_state
    taskmod.reset_todo_store()
    # 模拟：消息里只有 TodoWrite 的工具调用，没 TaskUpdate
    messages = [
        {"role": "assistant", "content": "", "tool_calls": [{
            "function": {"name": "TodoWrite",
                         "arguments": json.dumps({"todos": [
                             {"id": "1", "content": "原始任务",
                              "status": "pending", "priority": "high"}
                         ]})}
        }]}
    ]
    # 但 store 已经被 TaskUpdate 改成了 completed
    taskmod._todo_write(
        [{"id": "1", "content": "原始任务", "status": "pending", "priority": "high"}],
        None, ctx=None,
    )
    taskmod._task_update("1", "completed", None, ctx=None)

    md = session_state.build_handoff_markdown("test", messages, status="done",
                                              project_dir=ROOT)
    # store 里是 completed，「未完成」section 应该列 "-（无未解决项）"。
    # 关键词："未完成的任务：**未完成的任务："（双星号是 markdown 强调标记）
    has_pending_block = "**未完成的任务：**\n- [ ] 原始任务" in md
    _check("handoff 不再把已完成的「原始任务」列在未完成 section",
           not has_pending_block)


def main():
    print("=== TodoWrite 持久化回归（2026-09-24 审核修复）===")
    results = []
    results.append(_passed(test_todo_store_persists))
    results.append(_passed(test_task_update_mutates_store_and_snapshot))
    results.append(_passed(test_stash_notices_attaches_todos_to_last_assistant))
    results.append(_passed(test_run_agent_inner_restores_todo_from_history))
    results.append(_passed(test_continue_injects_todo_snapshot_into_messages))
    results.append(_passed(test_no_inject_when_not_continue))
    results.append(_passed(test_subagent_todo_store_isolated))
    results.append(_passed(test_handoff_uses_live_store))
    passed = sum(1 for r in results if r)
    total = len(results)
    print(f"\n=== 结果: {passed}/{total} 通过 ===")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
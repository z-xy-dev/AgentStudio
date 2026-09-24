"""Handoff 四段式交接测试。

验证：
1. 已完成段：从 tool_calls 提取编辑文件/命令/测试
2. 已决策段：从 decisions.json 读最近 3 条
3. 未解决段：TodoWrite pending 项 + 工具报错
4. 下一步段：最后 assistant 消息摘录
5. write_handoff 正确传递 project_dir
6. 纯寒暄轮次不写（不覆盖有价值交接）
"""
import sys, os, json, tempfile, shutil
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import session_state


def _make_project():
    d = tempfile.mkdtemp(prefix="_handoff_v2_")
    os.makedirs(os.path.join(d, ".agentstudio"), exist_ok=True)
    return d


def _msg(role, content=None, tool_calls=None):
    m = {"role": role}
    if content is not None:
        m["content"] = content
    if tool_calls:
        m["tool_calls"] = tool_calls
    return m


def _tc(name, args):
    return {"function": {"name": name, "arguments": json.dumps(args)}, "id": f"tc_{name}"}


def test_completed_section():
    """已完成段从 tool_calls 提取编辑文件/命令/测试。"""
    d = _make_project()
    try:
        msgs = [
            _msg("user", "帮我改代码"),
            _msg("assistant", "好的，我来改", tool_calls=[
                _tc("Edit", {"path": "main.py", "old_string": "x", "new_string": "y"}),
                _tc("Bash", {"command": "python test.py"}),
            ]),
            _msg("tool", "done"),
            _msg("assistant", "改完了", tool_calls=[
                _tc("RunTests", {"pattern": "test_main"}),
            ]),
            _msg("tool", "3 passed"),
            _msg("assistant", "所有测试通过"),
        ]
        md = session_state.build_handoff_markdown("帮我改代码", msgs, project_dir=d)
        assert "## 1. 已完成" in md
        assert "main.py" in md
        assert "python test.py" in md
        assert "test_main" in md.lower() or "RunTests" in md or "pattern" in md.lower()
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_decisions_section():
    """已决策段从 decisions.json 读最近 3 条。"""
    d = _make_project()
    try:
        decs = {"decisions": [
            {"title": "用 PostgreSQL", "decision": "不用 MySQL"},
            {"title": "API 用 REST", "decision": "不用 GraphQL"},
        ]}
        with open(os.path.join(d, ".agentstudio", "decisions.json"), "w") as f:
            json.dump(decs, f)
        msgs = [
            _msg("user", "改代码"),
            _msg("assistant", "done", tool_calls=[_tc("Edit", {"path": "x.py", "old_string": "a", "new_string": "b"})]),
            _msg("tool", "ok"),
            _msg("assistant", "完成"),
        ]
        md = session_state.build_handoff_markdown("改代码", msgs, project_dir=d)
        assert "## 2. 已决策" in md
        assert "PostgreSQL" in md
        assert "REST" in md
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_unresolved_section():
    """未解决段包含 pending todo + 报错。

    ★ 2026-09-24 审核修复：handoff 现在优先信任 _TODO_STORE（live store），
      而不是从 tool_calls 反推 —— 后者只能拿到 TodoWrite 那一调的值，
      TaskUpdate 改了状态后完全感知不到。所以本测试必须**先**把 todo 灌进
      live store，再调 build_handoff_markdown。
    """
    from agent.tools import task as _taskmod
    _taskmod.reset_todo_store()
    d = _make_project()
    try:
        todos = [
            {"id": "1", "content": "修 bug A", "status": "completed", "priority": "high"},
            {"id": "2", "content": "加测试 B", "status": "pending", "priority": "medium"},
            {"id": "3", "content": "更新文档", "status": "in_progress", "priority": "low"},
        ]
        # ★ 真实调用 _todo_write 把状态写进 live store —— 模拟"任务列表已建好且最新"
        _taskmod._todo_write(todos, None, ctx=None)
        msgs = [
            _msg("user", "修 bug"),
            _msg("assistant", "开始", tool_calls=[
                _tc("TodoWrite", {"todos": todos}),
            ]),
            _msg("tool", "ok"),
            _msg("assistant", "继续", tool_calls=[
                _tc("Bash", {"command": "npm test"}),
            ]),
            _msg("tool", "Error: test failed"),
            _msg("assistant", "测试失败了"),
        ]
        md = session_state.build_handoff_markdown("修 bug", msgs, project_dir=d)
        assert "## 3. 未解决" in md
        assert "加测试 B" in md
        assert "更新文档" in md
        assert "test failed" in md.lower() or "error" in md.lower()
    finally:
        _taskmod.reset_todo_store()
        shutil.rmtree(d, ignore_errors=True)


def test_next_steps_section():
    """下一步段包含最后 assistant 消息。"""
    d = _make_project()
    try:
        msgs = [
            _msg("user", "改代码"),
            _msg("assistant", "改好了", tool_calls=[_tc("Edit", {"path": "x.py", "old_string": "a", "new_string": "b"})]),
            _msg("tool", "ok"),
            _msg("assistant", "已完成修改，建议下一步加单元测试。"),
        ]
        md = session_state.build_handoff_markdown("改代码", msgs, project_dir=d)
        assert "## 4. 下一步" in md
        assert "加单元测试" in md
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_write_handoff_with_project_dir():
    """write_handoff 正确传递 project_dir，落盘文件含四段。"""
    d = _make_project()
    try:
        msgs = [
            _msg("user", "改代码"),
            _msg("assistant", "改", tool_calls=[_tc("Edit", {"path": "x.py", "old_string": "a", "new_string": "b"})]),
            _msg("tool", "ok"),
            _msg("assistant", "完成"),
        ]
        path = session_state.write_handoff(d, "改代码", msgs, status="done")
        assert path and os.path.isfile(path)
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        assert "## 1. 已完成" in content
        assert "## 2. 已决策" in content
        assert "## 3. 未解决" in content
        assert "## 4. 下一步" in content
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_skip_chitchat():
    """纯寒暄轮次不写。"""
    d = _make_project()
    try:
        msgs = [
            _msg("user", "你好"),
            _msg("assistant", "你好！有什么可以帮你的？"),
        ]
        path = session_state.write_handoff(d, "你好", msgs, status="done")
        assert path == "", "纯寒暄不应写 handoff"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_inject_on_new_session():
    """build_handoff_prompt 在有 handoff 文件时返回注入块。"""
    d = _make_project()
    try:
        # 先写一个 handoff
        msgs = [
            _msg("user", "改代码"),
            _msg("assistant", "改", tool_calls=[_tc("Edit", {"path": "x.py", "old_string": "a", "new_string": "b"})]),
            _msg("tool", "ok"),
            _msg("assistant", "完成"),
        ]
        session_state.write_handoff(d, "改代码", msgs, status="done")
        prompt = session_state.build_handoff_prompt(d)
        assert prompt, "有 handoff 文件时应返回注入块"
        assert "上次会话交接" in prompt
        assert "已完成" in prompt
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_no_inject_without_file():
    """没有 handoff 文件时返回空串。"""
    d = _make_project()
    try:
        prompt = session_state.build_handoff_prompt(d)
        assert prompt == "", "无 handoff 文件应返回空串"
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = 0
    for t in tests:
        try:
            t()
            passed += 1
            print(f"  ✓ {t.__name__}")
        except Exception as e:
            print(f"  ✗ {t.__name__}: {e}")
    print(f"\n{passed}/{len(tests)} passed")
    sys.exit(0 if passed == len(tests) else 1)

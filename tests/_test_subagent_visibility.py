"""回归测试：子 Agent 长时间运行时必须对用户可见（2026-09-24 主人反馈）。

背景（主人原话）：「软件开发的初衷是服务于客户，你这样客户体验差到极致了，
这样设计有啥用啊」—— 起因是子 Agent 跑 `python _run_all_tests.py` 整整
12 分 23 秒，期间前端**一个信号都没有**：

- 子 Agent 内部的子工具事件刻意不下发主 UI（`tool_ctx["emit"] = None`）——
  一个子任务几十次 Read/Grep，全量下发会刷爆主界面，这个取舍是对的；
- 但代价是：只发 `subagent_turn`（轮次边界）时，一次跑 12 分钟的 bash
  会让 turn 一直卡在第 1 轮，用户只看到秒数在跳，**不知道在跑什么**，
  跟卡死没区别。

修法：在闸门之后、execute 之前发一条轻量 `subagent_action`（工具名 + 一句话
摘要，不带输出内容）—— 既让用户看见"正在执行 Bash: python _run_all_tests.py"，
又不刷屏。CSS 侧补 `.subagent-spinner` / `.subagent-action`（此前前端引用了
这两个类但 CSS 里根本不存在，转圈渲染不出来 = 半成品修复）。

本测试锁死这四条链路，任何一条被改坏都应该红。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUBAGENT_PY = os.path.join(ROOT, "agent", "tools", "subagent.py")
APP_CSS = os.path.join(ROOT, "static", "css", "app.css")
APP_EVENTS_JS = os.path.join(ROOT, "static", "js", "app.events.js")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


# ──────────────────────────────────────────────────────────────
# 1. 后端：subagent_action 必须在正确的位置发出
# ──────────────────────────────────────────────────────────────

def test_subagent_action_emitted_before_execute():
    """subagent_action 必须在 execute() 之前发出。

    放在 execute 之后就失去意义了：长命令要跑十几分钟，
    必须**跑之前**就先告诉用户在做什么。
    """
    src = _read(SUBAGENT_PY)
    m_exec = re.search(r"result,\s*_\s*=\s*execute\(tc_name", src)
    assert m_exec, "未找到子 Agent 的工具执行点 execute(tc_name, ...)"

    # 找 execute 之前最近一次 subagent_action 的 emit
    before = src[:m_exec.start()]
    m_emit = None
    for m in re.finditer(r"emit\(\{\s*\"type\":\s*\"subagent_action\"", before):
        m_emit = m
    assert m_emit, (
        "子 Agent 执行工具前必须 emit 一条 subagent_action。"
        "否则长任务期间前端看不到'在跑什么' —— 主人 2026-09-24 反馈的正是这个问题。"
    )
    print("  ✓ subagent_action 在 execute() 之前发出")


def test_subagent_action_after_tool_gate():
    """subagent_action 必须在工具名闸门**之后**——被拒绝的工具不算'在做的事'。

    闸门拒绝的工具根本不会执行，若在闸门前发信号，用户会看到
    '正在执行 Write' 而实际它被只读角色拦掉了。
    """
    src = _read(SUBAGENT_PY)
    # 闸门判断：if _gate_on and tc_name not in _allowed_names
    m_gate = re.search(r"if\s+_gate_on\s+and\s+tc_name\s+not\s+in\s+_allowed_names", src)
    assert m_gate, "未找到子 Agent 的工具名闸门"
    m_exec = re.search(r"result,\s*_\s*=\s*execute\(tc_name", src)
    assert m_exec, "未找到 execute 调用"

    seg = src[m_gate.end():m_exec.start()]
    assert "subagent_action" in seg, (
        "subagent_action 必须落在闸门之后、execute 之前。"
        "闸门前的工具可能压根不会执行，报出去就是假信号。"
    )
    print("  ✓ subagent_action 落在闸门之后、execute 之前")


def test_action_detail_helper_exists():
    """_action_detail 必须存在且被 emit 用到（不能直接把原始参数丢给前端）。"""
    src = _read(SUBAGENT_PY)
    assert "def _action_detail(" in src, "缺少 _action_detail 摘要函数"
    m = re.search(
        r"emit\(\{\s*\"type\":\s*\"subagent_action\".*?\"detail\":\s*_action_detail\(tc_name,\s*tc_args\)",
        src,
        re.S,
    )
    assert m, "subagent_action 的 detail 必须由 _action_detail(tc_name, tc_args) 生成"
    print("  ✓ subagent_action 的 detail 走 _action_detail 摘要")


def test_action_detail_extracts_commands():
    """_action_detail 对各类工具抽得出人能看懂的一句话。"""
    sys.path.insert(0, ROOT)
    try:
        from agent.tools.subagent import _action_detail
    except Exception as e:
        raise AssertionError(f"无法导入 _action_detail: {e}")

    cases = [
        ("Bash", {"command": "python _run_all_tests.py"}, "python _run_all_tests.py"),
        ("Read", {"path": "src/app.ts"}, "src/app.ts"),
        ("Edit", {"path": "a/b.py"}, "a/b.py"),
        ("Grep", {"pattern": "def foo"}, "def foo"),
        ("SearchCodebase", {"query": "上下文预算"}, "上下文预算"),
        ("WebSearch", {"query": "最佳實踐"}, "最佳實踐"),
    ]
    for name, args, expect in cases:
        got = _action_detail(name, args)
        assert got == expect, f"_action_detail({name}, {args}) = {got!r}, 期望 {expect!r}"

    # 展示层绝不能因为异常拖垮工具执行
    assert _action_detail("Bash", None) == ""
    assert _action_detail("Bash", {"command": None}) == ""
    assert _action_detail("WeirdTool", {"x": 1}) == ""
    print("  ✓ _action_detail 对 6 类工具抽摘要正确，异常输入返回空串")


# ──────────────────────────────────────────────────────────────
# 2. CSS：前端引用的类必须真的存在（此前是半成品：类存在但 CSS 没有）
# ──────────────────────────────────────────────────────────────

def test_css_has_subagent_spinner_and_action():
    """.subagent-spinner / .subagent-action / .tool-running 必须在 CSS 里有定义。

    2026-09-24 修的时候前端已经写了这些类名，但 app.css 里一个都没有 →
    转圈渲染成空白，卡片看起来还是死的。**引用了但没定义 = 假修复。**
    """
    css = _read(APP_CSS)
    for cls in (".subagent-spinner", ".subagent-action", ".tool-block.tool-running",
                ".tool-subagent-running"):
        assert cls in css, (
            f"app.css 缺少 {cls} 的定义。前端 HTML 里用了这个类但没样式 → "
            f"转圈/动作行渲染不出来，用户依然以为卡死。"
        )
    # spinner 必须真的会转（有 animation）
    m = re.search(r"\.subagent-spinner\s*\{[^}]*animation:\s*spin", css)
    assert m, ".subagent-spinner 必须带 spin 动画，否则是静止的圈（看不出在跑）"
    print("  ✓ CSS 定义了 spinner/动作行/running 态，且 spinner 带 spin 动画")


# ──────────────────────────────────────────────────────────────
# 3. 前端：必须接住 subagent_action 并展示
# ──────────────────────────────────────────────────────────────

def test_frontend_handles_subagent_action():
    """app.events.js 必须有 case 'subagent_action' 并更新 state._subagent.action。"""
    js = _read(APP_EVENTS_JS)
    i = js.find("case 'subagent_action':")
    assert i >= 0, (
        "前端未处理 subagent_action 事件 —— 后端发了也没人接，用户依旧看不见。"
    )
    # ★ 按**分支边界**截取（到下一个 break;），不要用固定字符数窗口。
    #   之前写 {0,600} 的正则，后来在该分支加了人话翻译块（注释+逻辑变长），
    #   赋值语句落到窗口外 → 测试假红，而代码其实是对的。
    #   "断言绑死字符数"是隐性债务，改注释/加逻辑都会误伤。
    j = js.find("\n      break;", i)
    block = js[i:(j if j > 0 else i + 3000)]
    assert "state._subagent.action =" in block, (
        "subagent_action 分支必须把内容写进 state._subagent.action"
        "（后面状态栏/卡片都读它）。分支内容:\n" + block[:600]
    )
    print("  ✓ 前端接住 subagent_action 并写入 state._subagent.action")


def test_status_prefers_current_action_over_task():
    """状态栏有'当前动作'时必须优先显示它，而不是重复任务摘要。

    任务摘要（如'跑全量回归'）在整个 12 分钟里不变；
    当前动作（'Bash：python _run_all_tests.py'）才是真实进展。
    """
    js = _read(APP_EVENTS_JS)
    m = re.search(r"function updateSubagentStatus\(\)[\s\S]{0,700}?const what = ([^\n]+)", js)
    assert m, "未找到 updateSubagentStatus 里的 what 计算"
    expr = m.group(1)
    assert "sa.action" in expr, (
        f"状态栏优先显示的内容必须包含 sa.action（当前真实进展）。当前表达式: {expr}"
    )
    print("  ✓ 状态栏优先显示当前动作（sa.action），无动作时才退回任务摘要")


def test_running_card_renders_action_line():
    """跑中卡片必须渲染 .subagent-action 行，否则气泡里看不到在跑什么。"""
    js = _read(APP_EVENTS_JS)
    m = re.search(r"function renderRunningSubagentCard\(t\)[\s\S]{0,900}", js)
    assert m, "未找到 renderRunningSubagentCard"
    body = m.group(0)
    assert "subagent-action" in body, (
        "跑中卡片必须输出 .subagent-action 行 —— 用户看气泡主要看这里。"
    )
    assert "subagent-spinner" in body, "跑中卡片必须带转圈（静态图标看不出在跑）"
    print("  ✓ 跑中卡片含 spinner + 当前动作行")


def test_e2e_subagent_action_really_emitted():
    """端到端真跑一次 _subagent，确认 subagent_action 真的从 emit 出来。

    静态扫描只能证明"源码里写了 emit"，证明不了"跑起来真会发"——
    桩掉 LLM 与工具执行后真调一次，是最直接的链路验证。
    """
    import json as _json

    sys.path.insert(0, ROOT)
    try:
        import agent.providers as prov
        import agent.tools.subagent as sa
        import agent.tools.registry as reg
    except Exception as e:
        raise AssertionError(f"无法导入 subagent 相关模块: {e}")

    captured = []
    n = {"i": 0}

    def fake_chat(cfg, messages, tools=None, max_tokens=0, temperature=0):
        n["i"] += 1
        if n["i"] == 1:
            yield {"type": "tool_calls", "calls": [
                {"id": "c1", "function": {"name": "Bash",
                 "arguments": _json.dumps({"command": "python _run_all_tests.py"})}}]}
        else:
            yield {"type": "text", "text": "全部通过"}
        yield {"type": "done", "reason": "stop"}

    old_chat, old_exec = prov.chat, reg.execute
    try:
        prov.chat = fake_chat
        reg.execute = lambda name, args, ctx: ("OK-OUTPUT", None)
        sa._subagent(".", "跑全量回归", config={}, emit=lambda ev: captured.append(ev))
    finally:
        prov.chat, reg.execute = old_chat, old_exec   # 必须还原，别污染同批其他测试

    types = [e.get("type") for e in captured]
    assert "subagent_start" in types, f"缺少 subagent_start，实际: {types}"
    acts = [e for e in captured if e.get("type") == "subagent_action"]
    assert acts, (
        f"端到端跑完没有 subagent_action —— 用户依旧看不到子 Agent 在跑什么。实际事件: {types}"
    )
    a = acts[0]
    assert a.get("name") == "Bash", f"工具名应为 Bash，实际 {a.get('name')!r}"
    assert a.get("detail") == "python _run_all_tests.py", (
        f"detail 应为命令本身，实际 {a.get('detail')!r}"
    )
    # 顺序：action 必须在 end 之前、start 之后
    assert types.index("subagent_action") > types.index("subagent_start")
    assert types.index("subagent_action") < types.index("subagent_end")
    print(f"  ✓ 端到端事件序列: {' → '.join(types)}")


if __name__ == "__main__":
    print("=== 子 Agent 长任务可见性测试（2026-09-24 主人'体验差到极致'反馈）===")
    test_subagent_action_emitted_before_execute()
    test_subagent_action_after_tool_gate()
    test_action_detail_helper_exists()
    test_action_detail_extracts_commands()
    test_css_has_subagent_spinner_and_action()
    test_frontend_handles_subagent_action()
    test_status_prefers_current_action_over_task()
    test_running_card_renders_action_line()
    test_e2e_subagent_action_really_emitted()
    print("\nALL PASS: 9/9")

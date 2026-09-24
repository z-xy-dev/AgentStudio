"""回归测试：markdown 渲染结果必须被 .msg-content 容器包裹。

背景（2026-09-24 主人截图反馈）：assistant 消息里被工具调用切分开的中间段（breaks > 0）
包在 .flow-text div 里，但**没**带 .msg-content 类 → CSS 选择器 `.msg-content .md-table` 等
全部不命中 → 表格没边框、列表没样式、代码块没样式。user 消息渲染路径也漏了。

本测试：扫描所有 renderMarkdown(...) 的写入点，断言其包裹/写入元素必须含 msg-content 类。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_JS_DIR = os.path.join(ROOT, "static", "js")


def _read(name):
    with open(os.path.join(APP_JS_DIR, name), encoding="utf-8") as f:
        return f.read()


def _all_render_markdown_callsites():
    """扫描两个 JS 文件，返回所有 renderMarkdown(...) 的调用上下文（前后 200 字符）。"""
    blob = ""
    for fn in ("app.events.js", "app.render.js"):
        with open(os.path.join(APP_JS_DIR, fn), encoding="utf-8") as f:
            blob += "\n#FILE=" + fn + "\n" + f.read()
    # 找所有调用点 + 上下文
    pat = re.compile(r"renderMarkdown\(")
    out = []
    for m in pat.finditer(blob):
        start = max(0, m.start() - 250)
        ctx = blob[start:m.end() + 30]
        out.append(ctx)
    return out


def test_renderMarkdown_callers_all_wrap_msg_content():
    """所有 renderMarkdown(...) 的写入点，输出元素必须含 .msg-content 祖先。"""
    sites = _all_render_markdown_callsites()
    assert len(sites) >= 4, f"renderMarkdown 调用点太少（{len(sites)}），可能扫描失败"

    bad = []
    for s in sites:
        # 三种合法包裹方式：
        # A) `<div class="...msg-content...">` + renderMarkdown(...)         ← 静态类
        # B) `<div class="msg-content..." + (xxx ? ' is-streaming' : '')>`  ← 拼接类
        # C) `xxx.innerHTML = renderMarkdown(...)` 写入到 .msg-content 元素 ← 流式更新
        # D) `content.className = '...msg-content...'; ... content.innerHTML = renderMarkdown(...)` ← user 消息
        has_static_wrap = re.search(
            r'<div\s+class="[^"]*\bmsg-content\b[^"]*"[^>]*>\s*[\'"]\s*\+\s*renderMarkdown\(',
            s,
        )
        has_dynamic_wrap = re.search(
            r'<div\s+class="[^"]*\bmsg-content\b[^"]*"\s*\+\s*\(',  # 拼接
            s,
        )
        has_inner_html_into_msg_content = (
            "querySelector('.msg-content')" in s
            and "renderMarkdown(content)" in s
        )
        has_className_with_msg_content = (
            re.search(r"\.className\s*=\s*['\"][^'\"]*\bmsg-content\b[^'\"]*['\"]", s)
            and re.search(r"\.innerHTML\s*=\s*renderMarkdown\(", s)
        )
        if not (
            has_static_wrap
            or has_dynamic_wrap
            or has_inner_html_into_msg_content
            or has_className_with_msg_content
        ):
            bad.append(s[-200:])

    assert not bad, (
        "发现 renderMarkdown 调用点未包在 .msg-content 祖先里：\n"
        + "\n---\n".join(bad)
    )
    print(f"  ✓ {len(sites)} 处 renderMarkdown 调用点全部包在 .msg-content 祖先里")


def test_user_message_bubble_has_msg_content():
    """user 消息容器必须是 bubble-content + msg-content 双类。"""
    render_js = _read("app.render.js")

    # 找 user 消息分支：`if (msg.role === 'user') { ... }` 后的 content.className 行
    # 不能误匹配三元表达式 `(msg.role === 'user' ? 'user' : ...)`
    # 距离 600+ 字符，放宽到 1500
    pat = re.compile(
        r"if\s*\(\s*msg\.role\s*===\s*['\"]user['\"][^)]*\)\s*\{[\s\S]{0,1500}?content\.className\s*=\s*['\"]([^'\"]+)['\"]",
    )
    m = pat.search(render_js)
    assert m, "未找到 user 消息分支的 content.className 赋值"
    classes = m.group(1).split()
    assert "msg-content" in classes, (
        f"user 消息 content 容器必须含 msg-content 类（当前 classes: {classes}）。"
        f"否则 user 输入的 markdown 元素没样式。"
    )
    assert "bubble-content" in classes, (
        f"user 消息 content 容器仍要保留 bubble-content 类（其他逻辑依赖）。当前: {classes}"
    )
    print(f"  ✓ user 消息容器类: {classes}")


def test_flow_text_segment_wraps_msg_content():
    """buildNarrationFlow 中间段（被工具切开的那部分）必须同时含 flow-text + msg-content。

    这是主人 2026-09-24 截图反馈的根因：有工具调用的对话轮次里，breaks > 0，
    中间段包在 .flow-text div 里，但 CSS 没给 .flow-text 写样式 → 表格没边框。
    """
    events_js = _read("app.events.js")
    # 找 buildNarrationFlow 里 flow-text + renderMarkdown 的模式
    # 支持两种风格：'flow-text' 或 'flow-text msg-content'（前后都有 '）
    pat = re.compile(
        r"<div\s+class=\"([^\"]*flow-text[^\"]*)\"\s*>\s*['\"]\s*\+\s*renderMarkdown\(",
    )
    m = pat.search(events_js)
    assert m, "未找到 buildNarrationFlow 的中间段渲染 div"
    cls = m.group(1).split()
    assert "msg-content" in cls, (
        f"buildNarrationFlow 中间段必须含 msg-content 类（当前 classes: {cls}）。"
        f"否则 breaks > 0 路径的 markdown 元素全没样式——"
        f"这正是主人 2026-09-24 截图反馈的根因。"
    )
    print(f"  ✓ buildNarrationFlow 中间段类: {cls}")


if __name__ == "__main__":
    print("=== markdown 渲染容器 .msg-content 收口测试（2026-09-24 完美项目 + 主人截图反馈）===")
    test_renderMarkdown_callers_all_wrap_msg_content()
    test_user_message_bubble_has_msg_content()
    test_flow_text_segment_wraps_msg_content()
    print("\nALL PASS: 3/3")
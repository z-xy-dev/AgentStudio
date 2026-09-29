# -*- coding: utf-8 -*-
"""任务列表渲染回归 —— 防"一排空白任务行"（用户原话："我的任务列表呢"）。

真实事故（2026-09-29，会话 bf645de3afda）：
模型调 TodoWrite 时把任务描述写在 `title` 而不是 `content`：
    {"id":"t1","title":"P0-2 OutboxRelay 拆事务…","status":"in_progress"}
后端 `_normalize_todos` 只读 content → 全部洗成 ""，且**不给任何 warning**。
前端两个渲染点（右侧浮动面板 app.plan.js / 气泡内联 app.events.js）
也都只读 `t.content` → 渲染出 7 行"有拖拽手柄和状态圆点、没有文字"的空白行。
用户看到的就是"任务列表没了"。

本测试覆盖三条防线：
  1. 后端 _normalize_todos 的 content 别名兜底 + warning；
  2. 后端不得破坏正常输入（不能为了兜底改坏正确数据）；
  3. 前端两个渲染点必须都有 content 缺失兜底、且空列表时要清空 innerHTML。

跑法：
  python tests/_test_todo_content_alias.py
"""
import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_ok = 0
_bad = 0
_fails = []


def check(name, cond, detail=""):
    global _ok, _bad
    if cond:
        _ok += 1
        print("  [ok] %s" % name)
    else:
        _bad += 1
        _fails.append(name)
        print("  [FAIL] %s   %s" % (name, detail))


print("=" * 66)
print("任务列表渲染：content 别名兜底 + 空列表清理")
print("=" * 66)

# ---------------- 1. 后端逻辑 ----------------
try:
    from agent.tools import task as T
except Exception as e:                                            # noqa: BLE001
    print("!! 无法导入 agent.tools.task: %s" % e)
    sys.exit(1)

print()
print("[后端] _normalize_todos")

# 真实事故输入：模型传 title 不传 content
norm, warns = T._normalize_todos([
    {"id": "t1", "title": "P0-2 OutboxRelay 拆事务", "status": "in_progress"},
    {"id": "t2", "title": "P0-3 并行化", "status": "pending"},
])
check("只给 title 时 content 被兜住（不再全空）",
      all(t["content"] for t in norm),
      "实际: %r" % [t["content"] for t in norm])
check("兜住的同时给出纠正 warning（让模型知道写错字段）",
      any("title" in w for w in warns),
      "warnings=%r" % warns)
check("status / id 等其它字段不受影响",
      norm[0]["status"] == "in_progress" and norm[0]["id"] == "t1",
      "实际: %r" % norm[0])

# 正常输入不能被改坏
n2, w2 = T._normalize_todos([{"id": "a", "content": "正常描述", "status": "pending"}])
check("正常 content 原样保留", n2[0]["content"] == "正常描述", "实际 %r" % n2[0]["content"])
check("正常输入不产生多余 warning", not w2, "warnings=%r" % w2)

# content 是空白 + title 有值
n3, w3 = T._normalize_todos([{"id": "c", "content": "   ", "title": "真描述", "status": "pending"}])
check("content 为空白时用 title 接上", n3[0]["content"] == "真描述",
      "实际 %r" % n3[0]["content"])

# 两边都没有：必须明确警告，不能静默
n4, w4 = T._normalize_todos([{"id": "d", "status": "pending"}])
check("两边都缺时给出明确 warning（不静默空白）",
      any("没有任务描述" in w for w in w4), "warnings=%r" % w4)

# 别名优先级
n5, _ = T._normalize_todos([{"id": "e", "name": "次要", "title": "主要", "status": "pending"}])
check("别名优先级 title > name", n5[0]["content"] == "主要", "实际 %r" % n5[0]["content"])

# 兜底不能破坏依赖分析
an = T._todo_ready([
    {"id": "x", "title": "先做", "status": "completed"},
    {"id": "y", "title": "后做", "depends_on": ["x"], "status": "pending"},
])
check("别名兜底后 depends_on / DAG 分析仍正确", an["ready"] == ["y"],
      "ready=%r blocked=%r" % (an["ready"], an["blocked"]))


# ---------------- 2. 前端渲染点 ----------------
def read(p):
    return io.open(os.path.join(ROOT, p), encoding="utf-8").read()


print()
print("[前端] 两个渲染点")

plan_js = read("static/js/app.plan.js")
events_js = read("static/js/app.events.js")

# 右侧浮动面板：空列表必须同时清 innerHTML
m = re.search(r"function renderTodos\(\) \{(.*?)\n\}", plan_js, re.S)
check("抠到 renderTodos", bool(m))
if m:
    body = m.group(1)
    hide = re.search(r"el\.todoPanel\.hidden = true;(.*?)return;", body, re.S)
    check("空列表分支里 hidden=true 的同时清空了 innerHTML",
          bool(hide) and "innerHTML" in hide.group(1),
          "残留 innerHTML 会在面板被重新显示时露出过期任务行")

check("浮动面板渲染有 content 缺失兜底（读 title/task/name）",
      "t.content || t.title" in plan_js,
      "只读 t.content 会让空 content 渲染成空白行")
check("浮动面板有「没有描述」占位文案", "todo-content-empty" in plan_js)

check("内联任务卡渲染有 content 缺失兜底",
      "t.content || t.title" in events_js,
      "app.events.js 的内联渲染同样只读 content")
check("内联渲染有「没有描述」占位文案", "todo-content-empty" in events_js)

# 反转断言：确保没有人又写回裸的 escapeHtml(t.content || '')
bare = re.findall(r"escapeHtml\(t\.content \|\| ''\)", plan_js + events_js)
check("没有残留「裸读 content」的渲染写法", not bare,
      "发现 %d 处 escapeHtml(t.content || '')" % len(bare))


# ---------------- 3. tool schema ----------------
print()
print("[schema] TodoWrite 声明 content 必填")
reg = read("agent/tools/registry.py")
seg = reg[reg.index('"name": "TodoWrite"'):]
seg = seg[:seg.index('"category"')]
check("schema 里 content 有说明", '"content"' in seg)
check("schema required 含 content", '"required": ["id", "content", "status", "priority"]' in seg)
check("schema 同时接受 title（避免模型传 title 被判非法）", '"title"' in seg)


# ---------------- 4. CSS ----------------
print()
print("[CSS] 占位文案样式存在")
css = read("static/css/app.css")
check("app.css 定义了 .todo-content-empty", ".todo-content-empty" in css)

print()
if _fails:
    print("失败项：")
    for f in _fails:
        print("   - %s" % f)
print("结果: %d 通过 / %d 失败" % (_ok, _bad))
sys.exit(1 if _bad else 0)

# -*- coding: utf-8 -*-
"""回归：后台任务运行期间的活动必须实时可见（2026-09-19 截图⑤"又停了"）。

事故：用户开后台模式发"继续"，任务跑了 8 分钟（服务日志 44 轮全在执行、
finish_reason=stop 正常收尾），但 UI 纹丝不动、任务列表 0/5 冻结、通知零条、
会话落盘停在发消息时刻——用户认为"又停了"。收尾自动审查再吃 86 秒
（成功的审查不进服务日志），落盘和 background_done 全堵在审查后面。

根因：server.py bemit() 只把事件攒进 bg_buf（注释自己写明"仅收尾判定产出用"），
运行期间前端零感知；前端 /api/notifications 只处理 background_done。

修复：
  服务端 bemit 实时转发 notice/todo_update/tool/error 到 notify_all
  （带 background/conversation_id/task_id 标记；tool 剥离 output 大载荷）。
  前端 app.events.js 新增 handleBackgroundEvent：notice→toast、
  todo_update→任务面板实时刷新、tool→状态栏、error→toast。
  background_done 补状态栏清理。

静态断言（源码留痕），与既有测试风格一致。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_FAILS = []


def check(desc, cond, detail=None):
    tag = "PASS" if cond else "FAIL"
    print(f"[{tag}] {desc}" + (f"  -> {detail}" if (not cond and detail is not None) else ""))
    if not cond:
        _FAILS.append(desc)


srv = "".join(open(p, encoding="utf-8").read().replace("@bp.route", "@app.route") for p in ([os.path.join(ROOT, "server.py")] + sorted(__import__("glob").glob(os.path.join(ROOT, "webapp", "*.py")))))
js = open(os.path.join(ROOT, "static", "js", "app.events.js"), encoding="utf-8").read()

print("== 1. server.py bemit 实时转发 ==")
check("bemit 含 notify_all 转发调用", "notify_all(fwd)" in srv)
check("转发白名单含 notice/todo_update/error/tool",
      '_t in ("notice", "todo_update", "error", "tool")' in srv)
check("转发事件带 background 标记", '"background": True' in srv)
check("转发事件带 conversation_id/task_id 供前端归属",
      '"conversation_id": conv["id"]' in srv and '"task_id": task_id' in srv)
check("tool 转发剥离 output（只带 name/status/input/tool_id）",
      '"output"' not in srv[srv.index("elif _t == \"tool\""):srv.index("with _LOCK")])
check("转发失败不影响任务（try/except 包裹）",
      "pass  # 转发失败绝不影响任务本身" in srv)
check("bg_buf 原逻辑保留（收尾判产出依赖它）",
      "bg_buf 仅用于收尾时判定是否有产出" in srv and "bg_buf.append(ev)" in srv)

print("== 2. app.events.js 前端处理 ==")
check("通知通道分发 background 事件到 handleBackgroundEvent",
      "ev.background) handleBackgroundEvent(ev)" in js)
check("handleBackgroundEvent 函数存在", "function handleBackgroundEvent(ev) {" in js)
check("todo_update 实时刷新任务面板", "state.todos = ev.todos" in js and "renderTodos()" in js)
check("notice 走 toast（不碰 chat 流气泡）",
      "showToast(" in js[js.index("function handleBackgroundEvent"):js.index("function handleBackgroundDone")])
check("tool 事件只动状态栏（不弹 toast 防刷屏）",
      "formatToolStatus(ev)" in js)
check("error 必须吭声", "后台任务出错" in js)
check("background_done 清理'后台运行中'状态栏",
      "后台任务已完成" in js)
check("非当前会话的任务不动本地状态（isCurrent 守卫）",
      "const isCurrent = !ev.conversation_id || ev.conversation_id === state.convId;" in js)

print("== 3. 语法检查 ==")
import py_compile
try:
    py_compile.compile(os.path.join(ROOT, "server.py"), doraise=True)
    check("server.py 编译通过", True)
except Exception as e:
    check("server.py 编译通过", False, str(e)[:200])

print()
if _FAILS:
    print(f"FAILED: {len(_FAILS)} 项 -> {_FAILS}")
    sys.exit(1)
print("ALL-PASS 15/15")

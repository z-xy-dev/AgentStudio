# -*- coding: utf-8 -*-
"""自定义斜杠命令自动补全 —— 源码断言（防回归）。
背景：自定义命令存 /api/slash-commands，但输入框补全曾只用 app.js 里写死的
SLASH_COMMANDS，自定义命令永远补全不出来。
修复：app.js 启动时拉取自定义命令并与内置合并（allSlashCommands，重名内置优先）；
panels.js 保存/删除后派发 slash-commands-changed 事件刷新（不用 window 全局——
narr_flow 测试的函数抽取器会吞顶层代码，window 赋值在 Node 裸环境会炸）。"""
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ok = fail = 0

def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS " + name)
    else:
        fail += 1
        print("  [FAIL] " + name + ("   " + str(extra) if extra else ""))

from _appsrc import get_app_source
app_src = get_app_source()
pnl_src = io.open(os.path.join(ROOT, "static", "js", "panels.js"), encoding="utf-8").read()
srv_src = "".join(io.open(p, encoding="utf-8").read().replace("@bp.route", "@app.route") for p in ([os.path.join(ROOT, "server.py")] + sorted(__import__("glob").glob(os.path.join(ROOT, "webapp", "*.py")))))

print("== 1. 后端接口存在 ==")
check("server.py 有 /api/slash-commands 路由", "/api/slash-commands" in srv_src)

print("== 2. app.js 补全合并自定义命令 ==")
check("有自定义命令加载器", "function loadCustomSlashCommands" in app_src and "let CUSTOM_SLASH" in app_src)
check("加载器请求 /api/slash-commands", "fetch('/api/slash-commands')" in app_src)
check("补全过滤用合并列表而非裸 SLASH_COMMANDS", "allSlashCommands().filter" in app_src)
check("合并函数做重名去重", "function allSlashCommands" in app_src and "seen.has(c.cmd)" in app_src)
check("init 时加载一次", app_src.count("loadCustomSlashCommands();") == 1)
check("监听 slash-commands-changed 事件", "document.addEventListener('slash-commands-changed', loadCustomSlashCommands)" in app_src)
check("不使用 window 全局赋值（Node 裸环境会炸 narr_flow 测试）", "window.loadCustomSlashCommands" not in app_src)

print("== 3. panels.js 增删改后派发刷新事件 ==")
check("保存成功后派发事件", "closeModal('slashModal')" in pnl_src and
      pnl_src.count("document.dispatchEvent(new CustomEvent('slash-commands-changed'))") == 2)
check("删除后也派发事件（在 loadSlashCommands() 之后）",
      "loadSlashCommands(); document.dispatchEvent(new CustomEvent('slash-commands-changed'))" in pnl_src)
check("不依赖 window 全局", "window.loadCustomSlashCommands" not in pnl_src)

print("\n结果: %d 通过 / %d 失败" % (ok, fail))
sys.exit(1 if fail else 0)

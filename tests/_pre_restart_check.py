# -*- coding: utf-8 -*-
"""重启前强制检查（2026-09-19 事故固化）：

事故：为上线修复重启 8999 前漏查活跃任务，把用户跑到 7/8 的任务拦腰斩断
（会话 17:05:33 落盘的最终报告写到一半即是被杀现场）。

用法：重启 8999 之前必须先跑本脚本——
    python tests/_pre_restart_check.py
退出码 0 = 无活跃任务，可以重启；退出码 1 = 有任务在跑，禁止重启。
（退出码 2 = 服务不可达，重启是合理的——服务已经死了。）
"""
import json
import sys
import urllib.request

op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    r = op.open("http://127.0.0.1:8999/api/conversations", timeout=8)
    d = json.loads(r.read().decode("utf-8"))
except Exception as e:
    print(f"SERVICE-UNREACHABLE ({type(e).__name__})——服务已死，可以重启。")
    sys.exit(2)

convs = d.get("conversations") or d.get("data") or d
if isinstance(convs, dict):
    convs = list(convs.values())
running = [c.get("id") for c in convs if isinstance(c, dict)
           and any(c.get(k) in (True, "running", "busy") for k in
                   ("running", "status", "busy", "active"))]
if running:
    print(f"BLOCK-RESTART: 有 {len(running)} 个任务正在跑 {running}——"
          "重启会拦腰斩断！等任务完成或让用户确认后再重启。")
    sys.exit(1)
print(f"OK-TO-RESTART: {len(convs)} 个会话全部空闲，可以安全重启。")
sys.exit(0)

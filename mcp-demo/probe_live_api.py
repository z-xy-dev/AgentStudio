# -*- coding: utf-8 -*-
"""直接调正在运行的 AgentStudio 服务的 MCP tools 接口，量耗时。"""
import io
import json
import time
import urllib.request

# 强制直连，绕开系统代理（本机 v2rayN 会挡 localhost）
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
urllib.request.install_opener(opener)

URL = ("http://localhost:8999/api/mcp/servers/agentstudio-demo/tools"
       "?project_dir=C:/Users/ZXY/Desktop/interview-assistant")

for i in range(2):
    t0 = time.time()
    try:
        with opener.open(URL, timeout=30) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            dt = time.time() - t0
            print(f"第{i+1}次: HTTP {resp.status} 耗时 {dt:.1f}s")
            print("  body:", body[:300])
    except Exception as e:
        dt = time.time() - t0
        print(f"第{i+1}次: 异常 耗时 {dt:.1f}s -> {e!r}")

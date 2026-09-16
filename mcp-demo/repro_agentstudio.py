# -*- coding: utf-8 -*-
"""复现 AgentStudio 的 MCP 连接：用它的 MCPServerClient 连 demo server。"""
import sys
import os

sys.path.insert(0, r"C:\Users\ZXY\Desktop\AgentStudio")
from agent.mcp_client import MCPServerClient

client = MCPServerClient(
    "agentstudio-demo",
    command=r"C:\Users\ZXY\.workbuddy\binaries\python\versions\3.13.12\python.exe",
    args=[r"C:\Users\ZXY\Desktop\AgentStudio\mcp-demo\server.py"],
    cwd=r"C:\Users\ZXY\Desktop",
    transport="stdio",
)
ok, msg = client.start()
print("start:", ok, msg)
print("alive:", client.is_alive())

tools = client.list_tools()
print("list_tools 返回类型:", type(tools).__name__, "数量:", len(tools))
for t in tools:
    print("  -", t.get("name"), "|", t.get("description", "")[:30])

if tools:
    r = client.call_tool("roll_dice", {"sides": 20, "count": 2})
    print("call_tool:", r)

# 看看子进程的 stderr 里有没有报错
if client.proc and client.proc.stderr:
    client.proc.terminate()
    try:
        err = client.proc.stderr.read()
        print("子进程 stderr:", repr(err[:500]))
    except Exception as e:
        print("stderr 读取失败:", e)

# -*- coding: utf-8 -*-
"""模拟 MCP 客户端，对 demo server 做一次端到端握手 + 工具调用测试。"""
import json
import subprocess
import sys

SERVER = r"C:\Users\ZXY\Desktop\AgentStudio\mcp-demo\server.py"

proc = subprocess.Popen(
    [sys.executable, SERVER],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.DEVNULL,
    text=True,
    encoding="utf-8",
)


def send(msg):
    proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
    proc.stdin.flush()


def recv():
    while True:
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("server closed unexpectedly")
        line = line.strip()
        if line:
            return json.loads(line)


def rpc(method, params=None, msg_id=1):
    send({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}})
    return recv()


passed, failed = 0, 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  [PASS] {name}")
    else:
        failed += 1
        print(f"  [FAIL] {name}  {detail}")


# 1) initialize 握手
resp = rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}}, 1)
info = resp.get("result", {}).get("serverInfo", {})
check("initialize 握手", resp.get("result", {}).get("protocolVersion") == "2024-11-05"
      and info.get("name") == "agentstudio-demo-server", json.dumps(resp, ensure_ascii=False))
print(f"         serverInfo = {info}")

# 2) initialized 通知（无需响应）
send({"jsonrpc": "2.0", "method": "notifications/initialized"})

# 3) tools/list
resp = rpc("tools/list", {}, 2)
names = [t["name"] for t in resp.get("result", {}).get("tools", [])]
check("tools/list 返回 3 个工具", set(names) == {"roll_dice", "get_fortune", "get_time"},
      str(names))
print(f"         tools = {names}")

# 4) tools/call 逐个验证
resp = rpc("tools/call", {"name": "roll_dice",
                          "arguments": {"sides": 20, "count": 3}}, 3)
text = resp["result"]["content"][0]["text"]
check("roll_dice(sides=20,count=3)", "总点数" in text, text)
print(f"         -> {text}")

resp = rpc("tools/call", {"name": "roll_dice", "arguments": {"sides": 6, "count": 1}}, 4)
text = resp["result"]["content"][0]["text"]
check("roll_dice 默认单颗", "点" in text, text)
print(f"         -> {text}")

resp = rpc("tools/call", {"name": "get_fortune", "arguments": {}}, 5)
text = resp["result"]["content"][0]["text"]
check("get_fortune 返回运势", "运势" in text, text)
print(f"         -> {text}")

resp = rpc("tools/call", {"name": "get_time", "arguments": {}}, 6)
text = resp["result"]["content"][0]["text"]
check("get_time 返回时间", "当前时间" in text, text)
print(f"         -> {text}")

# 5) 未知工具应返回 isError
resp = rpc("tools/call", {"name": "no_such_tool", "arguments": {}}, 7)
check("未知工具返回 isError", resp.get("result", {}).get("isError") is True)

proc.stdin.close()
proc.wait(timeout=5)

print(f"\n结果: {passed} 通过, {failed} 失败")
sys.exit(1 if failed else 0)

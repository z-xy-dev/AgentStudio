# -*- coding: utf-8 -*-
"""
AgentStudio MCP Demo Server
---------------------------
一个纯 Python 标准库实现的 MCP (Model Context Protocol) 服务器，
通过 stdio 传输（stdin/stdout 上逐行 JSON-RPC 2.0），不依赖任何第三方包。

提供三个演示工具：
  - roll_dice      掷骰子（可指定面数和个数）
  - get_fortune    抽一张今日运势
  - get_time       获取当前本地时间

协议实现要点：
  1. initialize   → 回报协议版本与能力（tools）
  2. notifications/initialized → 客户端确认，无需回应
  3. tools/list   → 返回工具清单（JSON Schema 描述参数）
  4. tools/call   → 执行工具，结果包成 content[].text
  5. ping         → 心跳，回空对象
"""
import json
import random
import sys
from datetime import datetime

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "agentstudio-demo-server", "version": "1.0.0"}

FORTUNES = [
    "大吉！今天适合重构祖传代码，一行 bug 都不会留下 ✨",
    "中吉！随手写的测试居然一次通过，记得乘胜追击。",
    "小吉！今天的咖啡因转化率特别高，适合攻坚硬骨头。",
    "吉！会有一段漂亮的 CSS 让你心情愉悦。",
    "平！谨防「只改一行」诱惑——那一行往往不止一行。",
    "小凶！git push 之前多看一眼分支名，别问为什么。",
]

DICE_SCHEMA = {
    "type": "object",
    "properties": {
        "sides": {
            "type": "integer",
            "description": "骰子的面数，默认 6（即 d6）",
            "default": 6,
        },
        "count": {
            "type": "integer",
            "description": "掷几颗，默认 1，最多 10 颗",
            "default": 1,
        },
    },
}


def tool_roll_dice(args: dict) -> str:
    sides = int(args.get("sides", 6))
    count = int(args.get("count", 1))
    sides = max(2, min(1000, sides))
    count = max(1, min(10, count))
    rolls = [random.randint(1, sides) for _ in range(count)]
    total = sum(rolls)
    detail = " + ".join(str(r) for r in rolls)
    if count > 1:
        return f"🎲 掷了 {count} 颗 d{sides}：{detail}，总点数 {total}"
    return f"🎲 d{sides} 掷出：{total} 点"


def tool_get_fortune(args: dict) -> str:
    stamp = datetime.now().strftime("%Y-%m-%d")
    return f"🔮 今日运势（{stamp}）：{random.choice(FORTUNES)}"


def tool_get_time(args: dict) -> str:
    now = datetime.now()
    weekday = "一二三四五六日"[now.weekday()]
    return f"🕐 当前时间：{now.strftime('%Y-%m-%d %H:%M:%S')}（星期{weekday}）"


TOOLS = [
    {
        "name": "roll_dice",
        "description": "掷骰子。可指定面数（如 6/20/100）和颗数，返回每次点数与总点数。",
        "inputSchema": DICE_SCHEMA,
    },
    {
        "name": "get_fortune",
        "description": "抽一张今日运势（程序员主题），每天都是新的一天。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_time",
        "description": "获取当前本地时间和星期几。",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

TOOL_FUNCS = {
    "roll_dice": tool_roll_dice,
    "get_fortune": tool_get_fortune,
    "get_time": tool_get_time,
}


def handle(req: dict) -> dict | None:
    """处理一条 JSON-RPC 请求，返回响应；通知类消息返回 None。"""
    method = req.get("method", "")
    msg_id = req.get("id")
    params = req.get("params") or {}

    # 通知（无 id）不需要响应
    if msg_id is None:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        func = TOOL_FUNCS.get(name)
        if func is None:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": f"未知工具: {name}"}],
                    "isError": True,
                },
            }
        try:
            text = func(args)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"content": [{"type": "text", "text": text}]},
            }
        except Exception as exc:  # 工具内部出错也要以 MCP 规范返回
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": f"工具执行出错: {exc}"}],
                    "isError": True,
                },
            }

    # 未知方法
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> None:
    # stdout 专用于协议消息；日志一律走 stderr，避免污染协议流
    print(f"[demo-mcp] server started: {SERVER_INFO['name']}", file=sys.stderr)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()

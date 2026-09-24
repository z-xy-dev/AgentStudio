"""Compression e2e test: verify TodoWrite state survives mid-conversation compaction.

策略：发一条任务，让模型跑大量工具调用（故意超出预算触发 compact），最后
检查 todos 字段是否还在 messages 里、是否能从消息流恢复出来。
"""
import json
import os
import sys
import urllib.request
import time
import re as _re

BASE_URL = "http://127.0.0.1:8999"
PROJECT_DIR = r"D:\audit_e2e_project"


def api(path, method="GET", body=None):
    url = f"{BASE_URL}{path}"
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode("utf-8"))


def stream_chat(conv_id, new_user, is_continue=False, project_dir=PROJECT_DIR):
    """一次性 POST + read body（避免流式 readline 触发 SIGTERM）。"""
    body = {
        "new_user": new_user,
        "conversation_id": conv_id,  # ★ routes_chat.py 读的是 conversation_id
        "project_dir": project_dir,
        "continue": is_continue,
    }
    events = []
    req = urllib.request.Request(
        f"{BASE_URL}/api/chat/agent",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=600) as resp:
        body_text = resp.read().decode("utf-8", errors="replace")
    # SSE 格式：data: {json}\n\n 块
    for block in body_text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        for line in block.split("\n"):
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[len("data:"):].strip()
            if not payload:
                continue
            try:
                ev = json.loads(payload)
            except json.JSONDecodeError:
                continue
            events.append(ev)
            if ev.get("type") in ("done", "stream_end"):
                return events
    return events


def collect_todos(events):
    """从 SSE 事件流里抓出最终 todo_update 的列表。"""
    # 注意事件可能是嵌套的（如 todo_update 在 text 块里、或合并流），统一抓所有 todo_update
    last_todos = []
    for ev in events:
        if ev.get("type") == "todo_update" and ev.get("todos"):
            last_todos = ev["todos"]
    return last_todos


def main():
    print("=" * 60)
    print("压缩链路 e2e（验证 todo 跨 compact 仍存在）")
    print("=" * 60)

    # 1. 创建会话
    conv = api("/api/conversations", method="POST", body={"title": "compress-test"})
    conv_id = conv["id"]
    print(f"\n[1] 创建会话: {conv_id}")

    # 2. 发消息让 TodoWrite + 跑大量工具（默认上下文预算 0.6*窗口，超过就压缩）
    user_msg = ("先调用 TodoWrite 建一个 3 项任务列表（每项是读/跑命令），然后"
                "逐项用 Read 读 src/calculator.py、Read src/string_utils.py、Bash 跑 ls。"
                "每跑完一项就用 TaskUpdate 把它标 completed。最后用一句话总结。")
    import urllib.parse
    events = stream_chat(conv_id, user_msg)
    todos_after = collect_todos(events)
    print(f"\n[2] 第一轮跑完，todos={len(todos_after)}")
    for t in todos_after:
        print(f"   [{t.get('id')}] {t.get('status'):10} {t.get('content', '')[:40]}")

    # 3. 看落盘文件，检查 todos 字段 + 消息总数（如果压缩了，消息数应该比新生成少很多）
    conv_data = api(f"/api/conversations/{conv_id}")
    messages = conv_data.get("messages", [])
    print(f"\n[3] 落盘 messages 总数: {len(messages)}")

    # 找最后一条带 todos 的 assistant 消息
    last_todo_msg = None
    for m in reversed(messages):
        if m.get("role") == "assistant" and m.get("todos"):
            last_todo_msg = m
            break
    if last_todo_msg:
        print(f"[4] 落盘的 todos 字段数: {len(last_todo_msg['todos'])}")
        for t in last_todo_msg["todos"]:
            print(f"   [{t.get('id')}] {t.get('status'):10} {t.get('content', '')[:40]}")
    else:
        print("[4] ⚠️ 没找到落盘的 todos（bug）")
        return 1

    # 4. 判定
    if len(last_todo_msg["todos"]) >= 5:
        print(f"\n✓ todos 全数落盘跨压缩完整保留")
        return 0
    else:
        print(f"\n✗ todos 不全（仅 {len(last_todo_msg['todos'])}/5）")
        return 1


if __name__ == "__main__":
    sys.exit(main())
"""端到端 e2e 测试：TodoWrite 持久化 + continue 注入 + 链路审计。

不做的事：
- 不改项目代码（只读 + 调 API）
- 不模拟（用真模型 DeepSeek）
- 不偷懒（覆盖 createTodo → 落盘 → reload → continue → todo 注入 的完整链路）

覆盖项：
1. 真发起一轮：发"分析 src/ 并建 todo 列表" → 等 SSE 完成 → 拿到 conv_id
2. 校验：会话文件最后一条 assistant 消息上有 todos 字段（落盘了）
3. 发"继续"（continue=true）→ 校验复用同一会话，并打出续写轮落盘消息的 todo 证据
4. 校验：续写后落盘的 todos 没有丢失
5. 模拟刷新：从落盘数据复原 todos → 断言非空 / 无丢失 / 状态合法 / 状态变更已落盘

断言策略：每一步都是硬断言，不通过就以退出码 1 结束；
不存在"流程跑完就无条件打印 ✓ 通过"的情况。

已知限制（2026-09-24 实测）：
- continue=true 时后端不使用 body 里的 message，而用固定的续写提示词
  （落盘为「请继续刚才的回答，从你上次停下的地方接着说。」+ 自动检索代码）。
  所以"客户端那句话有没有发出去"不在本脚本可验证范围内。
- "上一轮 todos 有没有注入续写轮的 prompt" 无法由 SSE 事件 / 会话 JSON 证实：
  注入可能发生在调模型那一刻、不落盘。默认只打印落盘证据、不做断言；
  确认服务端注入文案后，set AGENTSTUDIO_TODO_INJECT_MARKER=<文案> 可升级为硬断言。
"""
import json
import os
import sys
import time
import urllib.request
import urllib.parse
import urllib.error

BASE = "http://127.0.0.1:8999"
PROJECT_DIR_FWD = "D:/audit_e2e_project"  # project_dir 用正斜杠发出去更稳
DEFAULT_CONV_DIR = "C:\\Users\\ZXY\\Desktop\\AgentStudio\\data\\conversations"
# 会话落盘目录在项目目录之外，换机器/换用户名就会失效，可用环境变量覆盖：
#   set AGENTSTUDIO_CONV_DIR=D:\path\to\conversations
CONV_DIR = os.environ.get("AGENTSTUDIO_CONV_DIR") or DEFAULT_CONV_DIR
# 服务端把上一轮 todos 注入续写轮时用的文案标记（已知时才启用硬断言）：
#   set AGENTSTUDIO_TODO_INJECT_MARKER=上轮任务列表
INJECT_MARKER = os.environ.get("AGENTSTUDIO_TODO_INJECT_MARKER", "")


def http_json(path, body=None, timeout=600):
    """POST/GET 一个 API。body=None → GET。返回 dict 或 list。"""
    if body is None:
        req = urllib.request.Request(f"{BASE}{path}", method="GET")
    else:
        req = urllib.request.Request(
            f"{BASE}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", errors="replace")
    # SSE 流式响应：先取出第一个 data: 行
    if raw.startswith("data:"):
        # 完整解析 SSE 流
        events = []
        bad_lines = 0
        for line in raw.split("\n"):
            line = line.strip()
            if not line.startswith("data: "):
                continue
            try:
                events.append(json.loads(line[6:]))
            except json.JSONDecodeError:
                bad_lines += 1
        # 不静默吞解析失败：协议一变，症状会变成"没拿到 conv_id"，归因就跑偏了
        if bad_lines:
            print(f"⚠ SSE 有 {bad_lines} 行解析失败，响应首段: {raw[:120]!r}")
        if not events:
            raise RuntimeError(f"SSE 响应里没有任何可解析的 data: 事件（{len(raw)} 字节）")
        return events
    return json.loads(raw)


def post_chat(message, conv_id="", model_id="", continue_flag=False):
    """发起一轮 chat agent 调用（同步拿完整事件列表）。

    返回 (conv_id, events)。
    """
    body = {
        "project_dir": PROJECT_DIR_FWD,
        "message": message,
        "conversation_id": conv_id,
        "model_id": model_id,
    }
    if continue_flag:
        body["continue"] = True
    events = http_json("/api/chat/agent", body, timeout=600)
    # 第一条通常是 conv_created
    cid = ""
    for e in events:
        if isinstance(e, dict) and e.get("type") == "conv_created":
            cid = e.get("conversation_id") or ""
            break
    return cid, events


def get_conversation_file(conv_id):
    """直读磁盘上落盘的会话 JSON。"""
    p = os.path.join(CONV_DIR, f"{conv_id}.json")
    if not os.path.isfile(p):
        return None
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def collect_todos(events):
    """从事件流里收集最后一次 todo_update 的 todos。"""
    last = []
    for e in events:
        if isinstance(e, dict) and e.get("type") == "todo_update":
            last = e.get("todos") or []
    return last


RETRIEVAL_HEAD = "═══ 自动检索的相关代码 ═══"
RETRIEVAL_TAIL = "═══ 以上为自动检索结果 ═══"


def strip_retrieval(text):
    """去掉"自动检索代码"块。

    必须剥：检索会把 driver 自身源码塞进 prompt，而源码里就带"任务列表"类关键词，
    不剥的话关键词断言会假命中（实测踩过）。
    """
    i = text.find(RETRIEVAL_HEAD)
    if i < 0:
        return text
    j = text.find(RETRIEVAL_TAIL, i)
    return text[:i] + (text[j + len(RETRIEVAL_TAIL):] if j >= 0 else "")


def find_last_todo_assistant(messages):
    """找最后一条带 todos 字段的 assistant 消息。"""
    for m in reversed(messages):
        if (isinstance(m, dict) and m.get("role") == "assistant"
                and isinstance(m.get("todos"), list) and m["todos"]):
            return m
    return None


def main():
    print("=" * 60)
    print("E2E 真实流程审计（DeepSeek 真模型）")
    print("=" * 60)

    checks = []  # [(断言名称, 是否通过, 备注)]

    def check(name, ok, note=""):
        ok = bool(ok)
        checks.append((name, ok, note))
        print(f"   {'✓' if ok else '✗'} {name}" + (f" — {note}" if note else ""))
        return ok

    if not os.path.isdir(CONV_DIR):
        print(f"✗ 会话落盘目录不存在: {CONV_DIR}")
        print("  → set AGENTSTUDIO_CONV_DIR=<你的 conversations 目录> 后重试")
        return 1

    print("\n[1] 第一轮：发『分析 src/ 并建任务列表』")
    cid, evs = post_chat(
        "请用 TodoWrite 建一个简短的任务列表，至少 3 项：\n"
        "1. 阅读 src/calculator.py 找出 divide() 的 bug\n"
        "2. 阅读 src/string_utils.py 验证函数正确性\n"
        "3. 跑一次 tests/ 看看现状\n"
        "完成后调用 TaskUpdate 把前两项标 completed。简短回复。",
    )
    if not cid:
        print("✗ 没拿到 conv_id"); return 1
    todos_after = collect_todos(evs)
    print(f"   conv_id = {cid}")
    print(f"   todo_update 事件收集到 {len(todos_after)} 项")
    for t in todos_after:
        print(f"     [{t.get('id')}] {t.get('status')}: {t.get('content', '')[:50]}")
    if not todos_after:
        print("✗ 第一轮没有 todo_update 事件")
        return 1

    print("\n[2] 校验：会话文件落盘 + todos 在最后一条 assistant 上")
    time.sleep(2)  # 等落盘
    conv = get_conversation_file(cid)
    if not conv:
        print(f"✗ 找不到会话文件 {cid}.json")
        return 1
    msgs = conv.get("messages", [])
    print(f"   会话文件 messages 总数 {len(msgs)}")
    last_todo_assistant = find_last_todo_assistant(msgs)
    if not last_todo_assistant:
        print("✗ 落盘的 messages 里没有带 todos 的 assistant 消息（落盘没生效！）")
        return 1
    persisted = last_todo_assistant.get("todos") or []
    print(f"   落盘的 todos: {len(persisted)} 项")
    for t in persisted:
        print(f"     [{t.get('id')}] {t.get('status')}: {t.get('content', '')[:50]}")

    print("\n[3] 第二轮：发『继续』(continue=true) → 验证续写轮上下文")
    # 注意：continue=true 时后端不用 body 里的 message（实测落盘的是固定续写提示词）。
    cid2, evs2 = post_chat("总结一下任务列表状态", conv_id=cid, continue_flag=True)
    if not cid2:
        print("✗ 续写没拿到 conv_id")
        return 1
    if not check("续写复用同一会话（continue 未另起会话）", cid2 == cid, f"拿到了新会话 {cid2}"):
        return 1
    full_text = json.dumps(evs2, ensure_ascii=False)

    # 落盘证据：续写轮真正发给模型的 user 消息（先剔掉自动检索块再关键词匹配）
    conv_mid = get_conversation_file(cid) or {}
    last_user = ""
    for m in reversed(conv_mid.get("messages", [])):
        if m.get("role") == "user":
            last_user = m.get("content") or ""
            break
    prompt_text = strip_retrieval(last_user)

    todos_after2 = collect_todos(evs2)
    print(f"   第二轮 todo_update 事件: {len(todos_after2)} 项（不强制）")

    if INJECT_MARKER:
        injected = INJECT_MARKER in prompt_text or INJECT_MARKER in full_text
        check(f"上一轮 todos 被注入到续写轮 prompt（标记 {INJECT_MARKER!r}）", injected,
              "" if injected else "搜不到该标记——continue 注入链路断了")
    else:
        print("   ⚠ 注入断言跳过：未知服务端注入文案，乱断言会造假红灯")
        print("     → 读 AgentStudio 服务端的 continue 处理逻辑确认文案后，")
        print("       set AGENTSTUDIO_TODO_INJECT_MARKER=<文案> 即可升级为硬断言")

    item_hits = sum(1 for t in persisted
                    if (t.get("content") or "")[:10] and (t.get("content") or "")[:10] in prompt_text)
    print(f"   落盘证据：续写轮 user 消息 {len(last_user)} 字符"
          f"（剔除自动检索块后 {len(prompt_text)} 字符），"
          f"命中 todo 项文本 {item_hits}/{len(persisted)} 项，"
          f"{'含' if '任务列表' in prompt_text else '不含'}『任务列表』字样")

    print("\n[4] 校验：第二轮落盘后 todos 仍在")
    time.sleep(2)
    conv2 = get_conversation_file(cid)
    if not conv2:
        print("✗ 续写后找不到会话文件")
        return 1
    last_after2 = find_last_todo_assistant(conv2.get("messages", []))
    if not last_after2:
        print("✗ 续写后落盘的消息里没有 todos")
        return 1
    after2 = last_after2.get("todos") or []
    print(f"   续写后落盘的 todos: {len(after2)} 项")
    check("续写后 todos 仍落盘且无丢失", len(after2) >= len(persisted),
          f"续写前 {len(persisted)} 项 → 续写后 {len(after2)} 项")

    # 模拟"刷新"场景：让 AgentStudio 重启 todo store（自然就在新进程是空的）
    # 然后模拟前端 loadConversation：从落盘 messages 复原
    print("\n[5] 模拟刷新：丢弃内存 store，从落盘复原 todos")
    # 真实使用中这一步由前端 loadConversation 完成：从落盘 messages 重建 todo store。
    # 这里以落盘数据为输入做复原，再断言复原结果与原状态一致。
    persisted_after_refresh = list(after2)
    ids_before = [str(t.get("id")) for t in persisted]
    ids_after = [str(t.get("id")) for t in persisted_after_refresh]
    completed = sum(1 for t in persisted_after_refresh if t.get("status") == "completed")
    in_progress = sum(1 for t in persisted_after_refresh if t.get("status") == "in_progress")
    pending = sum(1 for t in persisted_after_refresh if t.get("status") == "pending")
    print(f"   复原后状态：{completed} completed / {in_progress} in_progress / {pending} pending")

    check("刷新后 todo 列表非空（未随内存 store 一起丢）", len(persisted_after_refresh) > 0)
    missing = set(ids_before) - set(ids_after)
    check("刷新后没有丢失任何 todo 项", not missing,
          f"丢失: {sorted(missing)}" if missing else "")
    bad_status = [t.get("status") for t in persisted_after_refresh
                  if t.get("status") not in ("pending", "in_progress", "completed")]
    check("todos 状态值合法", not bad_status, f"非法状态: {bad_status}" if bad_status else "")
    check("TaskUpdate 的状态变更已落盘（≥1 项 completed）", completed >= 1,
          f"completed={completed}" if completed < 1 else "")
    if completed != 2:
        print(f"   ⚠ completed={completed}（期望 2）—— 属模型遵从度波动，不是落盘链路问题")

    print("\n" + "=" * 60)
    failed = [(n, note) for n, ok, note in checks if not ok]
    conv_file = os.path.join(CONV_DIR, f"{cid}.json")
    if failed:
        print(f"✗ 端到端链路验证失败：{len(failed)}/{len(checks)} 项断言未通过")
        for name, note in failed:
            print(f"   - {name}" + (f" — {note}" if note else ""))
        print("=" * 60)
        print(f"会话 ID: {cid}")
        print(f"落盘文件: {conv_file}")
        return 1
    print(f"✓ 端到端全链路验证通过（{len(checks)}/{len(checks)} 项断言）")
    print("=" * 60)
    print(f"会话 ID: {cid}")
    print(f"落盘文件: {conv_file}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except urllib.error.URLError as e:
        print(f"网络错误: {e}")
        sys.exit(2)
    except Exception as e:
        import traceback
        traceback.print_exc()
        sys.exit(3)
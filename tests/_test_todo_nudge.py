#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""长任务中 todo 长期不动 → 双向提醒（回归测试）。

背景（2026-09-19 用户截图问"怎么不执行"）：
    无人值守长任务连跑 107 轮工具（日志实证：第 56→107 轮连续执行、
    无人值守自动接受每个 diff），但模型**一次都没调 TaskUpdate**——
    任务面板 0/9 纹丝不动，用户从最直观的进度信号得出"它没在执行"
    的错误结论。实际一直在跑（snapshot/split_css/preview 全在执行）。

修法：每 12 轮在轮次边界检查一次——仍有 pending/in_progress 任务时：
    ① 给模型注入一条轻提醒（user 消息，最多 3 次，防上下文污染）；
    ② 给用户发一条「⏳ 仍在执行中（第 N 轮，最近：工具 动作）」notice，
      作为任务面板不动时的活动证据；
    todo 全部完成后自动静音。

本测试从 loop.py 原样提取该逻辑块，在受控命名空间里逐场景执行。
"""
import io
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LOOP = os.path.join(ROOT, "agent", "loop.py")

PASS = 0
FAIL = 0
FAILED_NAMES = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok]   %s" % name)
    else:
        FAIL += 1
        FAILED_NAMES.append(name)
        print("  [FAIL] %s  %s" % (name, detail))


SRC = io.open(LOOP, encoding="utf-8").read()

# ── 提取轮次边界插入的逻辑块 ──
_a = SRC.index("# ── todo 长期不动时的双向提醒")
_b = SRC.index('_log(f"=== 第 {turn} 轮开始 ===")', _a)
BLOCK = "\n".join(l[8:] if l.startswith("        ") else l
                  for l in SRC[_a:_b].splitlines())


def run_block(turn, todos, last_action, nudge_count):
    """在受控环境里执行一次提醒块，返回 (messages, notices, new_count, logs)。"""
    toolmod = types.SimpleNamespace(_TODO_STORE=todos)
    messages, emitted, logs = [], [], []
    ns = {
        "turn": turn,
        "toolmod": toolmod,
        "messages": messages,
        "emit": lambda ev: emitted.append(ev),
        "_log": lambda s: logs.append(s),
        "_last_tool_action": last_action,
        "_todo_nudge_count": nudge_count,
    }
    exec(compile(BLOCK, LOOP, "exec"), ns)
    notices = [e.get("text", "") for e in emitted if e.get("type") == "notice"]
    return messages, notices, ns["_todo_nudge_count"], logs


def todo(i, status):
    return {"id": i, "status": status}


def main():
    print("\n场景 1：todo 全 pending，第 12 轮 → 注入提醒 + 用户 notice")
    msgs, notes, cnt, _ = run_block(
        12, [todo(1, "pending"), todo(2, "pending"), todo(3, "pending")],
        "Edit src/App.css", 0)
    check("给模型注入 1 条提醒", len(msgs) == 1 and msgs[0]["role"] == "user",
          repr(msgs)[:150])
    check("提醒含 TaskUpdate 指令", "TaskUpdate" in (msgs[0]["content"] if msgs else ""))
    check("提醒含进度 0/3", "0/3" in (msgs[0]["content"] if msgs else ""))
    check("给用户发仍在执行 notice", any("仍在执行中" in n for n in notes),
          repr(notes)[:150])
    check("notice 含最近工具动作", any("Edit src/App.css" in n for n in notes))
    check("notice 含轮次", any("第 12 轮" in n for n in notes))
    check("计数推进", cnt == 1)

    print("\n场景 2：连续触发（24 轮）→ 再提醒一次")
    msgs, notes, cnt, _ = run_block(
        24, [todo(1, "pending"), todo(2, "in_progress")],
        "Bash npx tsc", 1)
    check("第二次仍注入", len(msgs) == 1 and cnt == 2)

    print("\n场景 3：已提醒 3 次 → 只发 notice，不再污染上下文")
    msgs, notes, cnt, _ = run_block(
        48, [todo(1, "pending")], "Read a.ts", 3)
    check("不再注入模型消息", len(msgs) == 0)
    check("用户 notice 仍在", any("仍在执行中" in n for n in notes))
    check("计数封顶", cnt == 3)

    print("\n场景 4：todo 全部完成 → 完全静音")
    msgs, notes, cnt, _ = run_block(
        12, [todo(1, "completed"), todo(2, "completed")],
        "Edit x.ts", 0)
    check("无注入", len(msgs) == 0)
    check("无 notice", not any("仍在执行中" in n for n in notes), repr(notes)[:120])

    print("\n场景 5：非 12 倍数轮 → 不触发")
    msgs, notes, cnt, _ = run_block(
        13, [todo(1, "pending")], "Edit x.ts", 0)
    check("无注入", len(msgs) == 0)
    check("无 notice", not notes)

    print("\n场景 6：源码留痕（防止被顺手移除）")
    check("初始化变量存在", "_last_tool_action = \"\"" in SRC
          and "_todo_nudge_count = 0" in SRC)
    check("工具执行处记录最近动作",
          '_a.get("path") or _a.get("command")' in SRC)
    check("提醒块挂在轮次边界（在插话之前）",
          SRC.index("todo 长期不动时的双向提醒")
          < SRC.index("插话（追加对话）：取走用户在任务执行中补充的信息"))

    print("\n===== %d passed, %d failed =====" % (PASS, FAIL))
    if FAILED_NAMES:
        print("failed:", "; ".join(FAILED_NAMES))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""收尾拦截：任务没做完不许停（回归测试）。

背景（2026-09-25 主人要求"保证执行完所有任务才能停止"）：
    `finish_reason=stop` 时旧逻辑**只处理了"回答被截断要续写"**，对
    「模型准备收尾、但 todo 还挂着 pending/in_progress」完全没校验 ——
    AI 自己觉得可以了就停，只在收尾后发一条"可发送『继续』"的 notice，
    把"接着做"的负担丢给用户。主人反馈的"没完成任务就停了"就在这里。

修法（阶梯，且必须有退出条件）：
    模型要收尾 + 仍有未完成项 → 给**一次**自纠机会：
      ① 还没做完 → 立刻继续调工具做完；
      ② 其实已完成 → 调 TaskUpdate 标 completed（或说明为何取消）再总结。
    第二次仍要停则放行（绝不能无限循环），但照旧通知用户。

★ 本测试最要紧的一条是"只给一次"：若这道闸没有退出条件，模型反复
  输出总结就会永远卡在收尾前 —— 那比"没做完就停"更糟。

本测试从 loop.py 原样提取该逻辑块，在受控命名空间里逐场景执行。
"""
import io
import os
import sys
import textwrap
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

_a = SRC.index("# ★ 收尾拦截（2026-09-25")
_b = SRC.index("# ★ 模型返回文字≠任务全做完", _a)
BLOCK = textwrap.dedent(SRC[_a:_b])
# 块末尾的 continue 无法在 exec 的裸命名空间里用 —— 包一层 for 让它是合法循环体；
# 同时在 continue 前插一个探针，用来断言"确实请求了再来一轮"。
BLOCK = BLOCK.replace("continue", "_hit(); continue")
WRAPPED = "for _once in (1,):\n" + textwrap.indent(BLOCK, "    ")


def run_block(turn_finish_reason, nudged, todos):
    """执行一次收尾拦截块，返回 (messages, notices, nudged_after, did_continue)。"""
    ns = {
        "turn_finish_reason": turn_finish_reason,
        "_todo_wrapup_nudged": nudged,
        "toolmod": types.SimpleNamespace(_TODO_STORE=todos),
        "messages": [],
        "emitted": [],
        "logs": [],
        "emit": lambda ev: ns["emitted"].append(ev),
        "_log": lambda s: ns["logs"].append(s),
        "_hit": lambda: ns.setdefault("hits", []).append(1),
    }
    exec(compile(WRAPPED, LOOP, "exec"), ns)
    notices = [e.get("text", "") for e in ns["emitted"] if e.get("type") == "notice"]
    return ns["messages"], notices, ns["_todo_wrapup_nudged"], bool(ns.get("hits"))


def todo(i, status, content=None):
    return {"id": i, "status": status, "content": content or ("做事 %s" % i)}


def main():
    print("\n场景 1：要收尾 + 还有 3 项未完成 → 给一次自纠机会（不让他停）")
    msgs, notes, nudged, cont = run_block("stop", False,
                                          [todo(1, "pending"), todo(2, "in_progress"),
                                           todo(3, "pending")])
    check("注入 1 条 user 提醒", len(msgs) == 1 and msgs[0]["role"] == "user", repr(msgs)[:150])
    check("请求了再来一轮（continue）", cont)
    check("提醒里带未完成条数 3", "3 项未完成" in (msgs[0]["content"] if msgs else ""),
          repr(msgs)[:200])
    check("提醒里带任务内容", "做事 1" in (msgs[0]["content"] if msgs else ""))
    check("提醒要求调 TaskUpdate 标 completed",
          "TaskUpdate" in (msgs[0]["content"] if msgs else "")
          and "completed" in (msgs[0]["content"] if msgs else ""))
    check("提醒禁止用文字解释代替行动",
          "不要用文字解释代替行动" in (msgs[0]["content"] if msgs else ""))
    check("给用户发 notice（出错必须吭声）", any("未完成" in n for n in notes), repr(notes)[:150])
    check("标记已用过这一次机会", nudged is True)

    print("\n场景 2：第二次仍要停 → 必须放行（★没有这条就会无限循环）")
    msgs, notes, nudged, cont = run_block("stop", True, [todo(1, "pending")])
    check("不再注入模型消息", len(msgs) == 0, repr(msgs)[:120])
    check("不再请求继续（否则模型会卡死在收尾前）", not cont)
    check("不再重复发 notice", not any("未完成" in n for n in notes))

    print("\n场景 3：todo 全部完成 → 不该打扰")
    msgs, notes, nudged, cont = run_block("stop", False,
                                          [todo(1, "completed"), todo(2, "completed")])
    check("无注入", len(msgs) == 0)
    check("无 notice", not any("未完成" in n for n in notes))
    check("未消耗自纠机会", nudged is False)
    check("不请求继续", not cont)

    print("\n场景 4：finish_reason=length（回答被截断）→ 交给续写逻辑，不插手")
    msgs, notes, nudged, cont = run_block("length", False, [todo(1, "pending")])
    check("不注入（避免与自动续写打架）", len(msgs) == 0, repr(msgs)[:120])
    check("不请求继续", not cont)

    print("\n场景 5：健壮性")
    msgs, notes, nudged, cont = run_block("stop", False, None)
    check("todo 为 None 不炸", True)
    msgs, notes, nudged, cont = run_block("stop", False, [{"id": 1}])
    check("todo 缺 status 字段不炸", True)
    msgs, notes, nudged, cont = run_block("stop", False, ["not-a-dict"])
    check("todo 元素非 dict 不炸（且不误触发）", not cont, repr(msgs)[:120])

    print("\n场景 6：源码级")
    check("标志位在循环外初始化（否则每轮重置=闸失效）",
          SRC.index("    _todo_wrapup_nudged = False") < SRC.index("    while turn < max_turns:"))
    check("拦截在收尾通知之前（先给机会，再通知）",
          SRC.index("# ★ 收尾拦截（2026-09-25")
          < SRC.index("# ★ 模型返回文字≠任务全做完"))
    check("有且只有一处 continue（多了说明退出条件被稀释）",
          BLOCK.count("_hit(); continue") == 1)

    print("\n===== %d passed, %d failed =====" % (PASS, FAIL))
    if FAILED_NAMES:
        print("failed:", "; ".join(FAILED_NAMES))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

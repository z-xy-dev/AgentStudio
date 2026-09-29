"""AgentStudio agent tools - task."""
import os
import re
import json
import subprocess
import glob as globlib
import time
import tempfile
import threading
import queue
import uuid
import sys
import difflib
from collections import OrderedDict

from .. import providers
from ..ignore import load_ignore
from .helpers import (
    _tool_log,
    _smart_decode,
    _strip_ansi,
    _extract_preview_url,
)
# ────────────────────── 任务依赖图（DAG）──────────────────────
#
# 背景：TodoWrite 原本是一张**平铺列表**，模型看不出哪些任务互不依赖，
# 于是再并行的活也是一个一个串行做。而 workflow.py 里早就有一套可用的
# DAG 引擎（_detect_cycle / _topo_layers），只是从来没接到任务列表上。
# 这里不另写一套：直接复用，并把"哪些已解除阻塞、可并行下发"翻译成
# 模型每次触碰任务列表都能看到的一句话。
#
# 刻意**不做**调度器：workflow.run_workflow 已经负责"按层并行跑"，
# 主循环 execute_tools_parallel 也能并发执行同一轮里的多个 SubAgent。
# 缺的一直不是调度能力，而是模型不知道该并发哪些。

def _analyze_dag(steps):
    """对 [{"id":..,"depends_on":[..]}] 做环检测 + 拓扑分层。

    复用 workflow 的实现（唯一真源）。返回 {"cycle": str, "layers": [[id,..],..]}。
    cycle 非空表示成环，此时 layers 是不完整的（环上的节点不会出现）。
    """
    steps = steps or []
    if not steps:
        return {"cycle": "", "layers": []}
    try:
        from .. import workflow as _wf
        cycle = _wf._detect_cycle(steps) or ""
        layers = _wf._topo_layers(steps) or []
    except Exception as e:  # 依赖分析不能拖垮主流程
        return {"cycle": "依赖分析失败：%s: %s" % (type(e).__name__, e), "layers": []}
    return {"cycle": cycle, "layers": layers}


def _normalize_todos(todos):
    """把模型给的 todo 列表洗成可判依赖的形状。返回 (normalized, warnings)。

    三件必须做的事，缺一件后面的 DAG 计算就会炸或失真：
      1. id 缺失/重复 —— 重复 id 会让依赖指向错人；
      2. depends_on 可能是字符串而不是数组（模型常这么给）；
      3. 悬空依赖（指向不存在的 id）—— _detect_cycle 里会直接 KeyError。
    清洗掉的每一项都记进 warnings，让模型知道自己的输入被改了什么。
    """
    out, warnings = [], []
    seen = set()
    for i, t in enumerate(todos or []):
        if not isinstance(t, dict):
            warnings.append("第 %d 项不是对象，已忽略" % (i + 1))
            continue
        tid = str(t.get("id") or ("task-%d" % (i + 1)))
        if tid in seen:
            warnings.append("任务 ID 重复：%s（同名后续项已忽略）" % tid)
            continue
        seen.add(tid)

        deps_raw = t.get("depends_on") or []
        if isinstance(deps_raw, str):
            deps_raw = [deps_raw]
        deps = []
        for d in deps_raw or []:
            ds = str(d)
            if ds == tid:
                warnings.append("任务 %s 依赖自己，已忽略" % tid)
                continue
            if ds not in deps:
                deps.append(ds)

        item = dict(t)
        item["id"] = tid
        # ★ 2026-09-29 修：模型常把任务描述写在 `title` 而不是 `content`
        #   （`Plan` 工具用的就是 title，schema 里也是 title，串到 TodoWrite 太自然了）。
        #   旧代码只读 content，于是 title 被整个丢掉 —— 前端渲染出**一排空白任务行**
        #   （有拖拽手柄和状态圆点、没有文字），用户看到的就是"我的任务列表呢"。
        #   实测会话 bf645de3afda：模型传了 7 个带 title 的任务，content 全是 ""。
        #   这里做别名兜底，并记 warning 让模型知道输入被规整过。
        _raw_content = t.get("content")
        if _raw_content is None or str(_raw_content).strip() == "":
            _alias = None
            for _k in ("title", "task", "name", "desc", "description", "text"):
                _v = t.get(_k)
                if isinstance(_v, str) and _v.strip():
                    _alias = (_k, _v.strip())
                    break
            if _alias:
                item["content"] = _alias[1]
                warnings.append(
                    "任务 %s 缺少 content，已用其 %s 字段代替（请务必把描述写在 content 里）"
                    % (tid, _alias[0])
                )
            else:
                item["content"] = ""
                warnings.append("任务 %s 没有任务描述（content 为空）" % tid)
        else:
            item["content"] = str(_raw_content)
        item["status"] = t.get("status") or "pending"
        item["priority"] = t.get("priority") or "medium"
        item["depends_on"] = deps
        out.append(item)

    ids = {t["id"] for t in out}
    for t in out:
        kept = []
        for d in t["depends_on"]:
            if d in ids:
                kept.append(d)
            else:
                warnings.append("任务 %s 依赖了不存在的任务 %s，已忽略该依赖" % (t["id"], d))
        t["depends_on"] = kept
    return out, warnings


def _todo_ready(todos):
    """算「现在能开工什么」。返回 dict。

    ready   —— 待执行且依赖全部 completed 的任务 id（同一批可并行）
    blocked —— 待执行但有依赖没完成，waiting_on 列出还差谁
    """
    norm, warnings = _normalize_todos(todos)
    dag = _analyze_dag([{"id": t["id"], "depends_on": list(t["depends_on"])} for t in norm])
    status = {t["id"]: t.get("status") or "pending" for t in norm}

    ready, blocked = [], []
    for t in norm:
        tid = t["id"]
        if status.get(tid) != "pending":
            continue
        unmet = sorted(d for d in t["depends_on"] if status.get(d) != "completed")
        if unmet:
            blocked.append({"id": tid, "waiting_on": unmet})
        else:
            ready.append(tid)

    return {
        "todos": norm,
        "warnings": warnings,
        "cycle": dag["cycle"],
        "layers": dag["layers"],
        "ready": ready,
        "blocked": blocked,
    }


def _ready_hint(analysis, max_ready=8, max_blocked=6):
    """把可开工/阻塞翻译成模型看得懂的一句话（纯函数）。"""
    by_id = {t["id"]: t for t in (analysis.get("todos") or [])}
    lines = []
    if analysis.get("cycle"):
        lines.append("⚠️ 依赖成环，无法拓扑分层：%s（成环的任务永远不会被判定为可开工）"
                     % analysis["cycle"])

    ready = analysis.get("ready") or []
    blocked = analysis.get("blocked") or []

    def _label(tid):
        c = (by_id.get(tid, {}).get("content") or "").strip()
        return "%s %s" % (tid, c[:20]) if c else str(tid)

    if ready:
        shown = "、".join(_label(i) for i in ready[:max_ready])
        more = " 等 %d 个" % (len(ready) - max_ready) if len(ready) > max_ready else ""
        if len(ready) > 1:
            lines.append("▶ 可立即开工（这 %d 个互不依赖，**可在同一轮里并行下发**）：%s%s"
                         % (len(ready), shown, more))
        else:
            lines.append("▶ 可立即开工：%s" % shown)
    elif not blocked:
        lines.append("▶ 没有待执行的任务")

    if blocked:
        shown = "、".join("%s（等 %s）" % (b["id"], "、".join(b["waiting_on"]))
                         for b in blocked[:max_blocked])
        more = " 等 %d 个" % (len(blocked) - max_blocked) if len(blocked) > max_blocked else ""
        lines.append("⛓ 被阻塞：%s%s" % (shown, more))
    return "\n".join(lines)


def _store_for(ctx=None):
    """按作用域取任务板。

    ★ 为什么要分作用域：子 Agent 跑在同进程里，`_TODO_STORE` 是模块级全局。
      以前子 Agent 调一次 TodoWrite 就把主 Agent 的任务列表**整个冲掉**，
      而它的 emit 是 None（刻意不外发工具事件），界面根本不刷新 ——
      主 Agent 再 TaskUpdate 只会得到"未找到 ID=x"。长项目越用 SubAgent 越致命。

    ★ 为什么不做"共享一块板"：主循环 execute_tools_parallel 会并发跑多个
      SubAgent，共享可变列表就是竞态。隔离 + 结束时把结果写回文本，
      既不会互相踩，主 Agent 也看得到子 Agent 做了什么。
    """
    if not ctx or not ctx.get("subagent"):
        return _TODO_STORE
    scope = str(ctx.get("todo_scope") or "sub")
    return _SUB_TODO_STORES.setdefault(scope, [])


def _todo_write(todos, emit, ctx=None):
    """TodoWrite tool: create/update a task list shown in the UI.

    支持 depends_on 声明依赖；工具会回告哪些任务已解除阻塞、可并行。
    子 Agent 作用域下写自己的板，不碰主 Agent 的列表。
    """
    store = _store_for(ctx)
    analysis = _todo_ready(todos)
    norm = analysis["todos"]
    store[:] = norm  # sync to store so TaskUpdate can modify individual items
    # ★ 落盘用：把当前 store 副本单独挂到全局（最后一份 _todo_write / _task_update
    #   的快照），run_agent 收尾时由 _stash_todos 挂到最后一条 assistant 消息上
    #   随盘存 —— 修了「任务列表只是内存变量、刷新/继续就丢」的核心缺陷。
    try:
        _is_sub = bool(ctx and ctx.get("subagent"))
        _scope = ("sub:" + str(ctx.get("todo_scope") or "")) if _is_sub else "main"
        _LAST_TODO_SNAPSHOT["todos"] = list(norm)
        _LAST_TODO_SNAPSHOT["ts"] = time.time()
        _LAST_TODO_SNAPSHOT["scope"] = _scope
    except Exception:
        pass
    if emit:
        emit({"type": "todo_update", "todos": norm})
    completed = sum(1 for t in norm if t.get("status") == "completed")
    in_progress = sum(1 for t in norm if t.get("status") == "in_progress")
    pending = sum(1 for t in norm if t.get("status") == "pending")
    msg = (f"[TodoWrite] 任务列表已更新："
           f"{completed}/{len(norm)} 完成，{in_progress} 进行中，{pending} 待执行")
    hint = _ready_hint(analysis)
    if hint:
        msg += "\n" + hint
    if analysis["warnings"]:
        msg += "\n⚠️ 输入已修正：" + "；".join(analysis["warnings"][:5])
    return msg

# In-process task store for TaskUpdate (lightweight single-task status updates)
# 主 Agent 的任务板。loop.py 直接读它做"收尾时自动标记完成"，形状不能变。
_TODO_STORE = []
# 子 Agent 的独立任务板：scope -> list。_subagent 每次派发生成唯一 scope，
# 结束时清掉，避免长会话里越积越多。
_SUB_TODO_STORES = {}
# ★ 2026-09-24 审核修复：跨 turn 持久化 todo 状态用。
#   _todo_write / _task_update 时把"当前 store 快照"写到这里，
#   run_agent 收尾时由 _stash_todos 挂到最后一条 assistant 消息上随盘存。
#   修了「任务列表只是内存变量、刷新/继续就丢」的核心缺陷。
_LAST_TODO_SNAPSHOT = {"todos": [], "ts": 0.0, "scope": ""}


def drop_sub_store(scope):
    """子 Agent 结束/中断后释放它的任务板。"""
    if scope:
        _SUB_TODO_STORES.pop(str(scope), None)


def get_last_todo_snapshot():
    """读取"最近一次 TodoWrite/TaskUpdate 时的 store 快照"（并清掉，
    避免被下一次 run_agent 误用为"上次任务列表"）。

    用途：run_agent 收尾时挂到最后一条 assistant 消息上随盘存。
    返回 dict，结构 {"todos": [...], "ts": float, "scope": "main"|"sub:..."}.
    没有就返回 None（不是空 dict —— 调用方据此区分"没建过 todo 列表"与
    "建过但全清空了"）。
    """
    try:
        snap = dict(_LAST_TODO_SNAPSHOT)
        # 用完即清：下一次 run_agent 不该被这次的快照污染
        _LAST_TODO_SNAPSHOT["todos"] = []
        _LAST_TODO_SNAPSHOT["ts"] = 0.0
        _LAST_TODO_SNAPSHOT["scope"] = ""
        if not snap.get("todos"):
            return None
        return snap
    except Exception:
        return None


def reset_todo_store():
    """测试 / 重置用：清空主任务板与所有子任务板，避免上一个 run 残留污染下一轮。

    注意：仅在 _run_agent_inner 入口或测试中调用——日常业务不要碰，否则会把
    中间状态搞丢。
    """
    try:
        _TODO_STORE.clear()
        _SUB_TODO_STORES.clear()
        _LAST_TODO_SNAPSHOT["todos"] = []
        _LAST_TODO_SNAPSHOT["ts"] = 0.0
        _LAST_TODO_SNAPSHOT["scope"] = ""
    except Exception:
        pass


def inject_todo_snapshot_into_messages(messages, scope="main"):
    """把上次会话的 todo 快照注入新一轮 messages，让模型一上来就看到
    「上轮做了什么、还差什么」，而不是从对话里猜。

    scope="main" 注入主 Agent 的快照；scope="sub:xxx" 注入子 Agent 的。
    主 Agent 入口总是用 "main"（子 Agent 自己会被 inject_poll_todos 调）。
    """
    try:
        snap = get_last_todo_snapshot()
        if not snap:
            return False
        todos = snap.get("todos") or []
        if not todos:
            return False
        # 紧凑格式：每行一项，重点是 status + content + 依赖
        lines = ["【上轮任务列表（已自动恢复，请基于此继续）】"]
        for t in todos:
            st = t.get("status") or "pending"
            icon = {"completed": "✓", "in_progress": "▶", "pending": "○"}.get(st, "·")
            content = (t.get("content") or "").strip()[:80]
            tid = t.get("id") or ""
            deps = t.get("depends_on") or []
            dep_str = f" [依赖 {','.join(deps)}]" if deps else ""
            inter = " [中断]" if t.get("_interrupted") else ""
            lines.append(f"  {icon} [{tid}] {content}{dep_str}{inter}")
        completed = sum(1 for t in todos if t.get("status") == "completed")
        pending = [t for t in todos if t.get("status") in ("pending", "in_progress")]
        pending_str = "、".join((t.get("content") or "?")[:24] for t in pending[:5])
        if pending:
            pending_str += f" 等 {len(pending)} 项" if len(pending) > 5 else ""
            lines.append(f"\n当前进度：{completed}/{len(todos)} 完成，待办：{pending_str}")
            lines.append("请优先完成上述未完成项；如果你认为它们已不再相关，"
                         "用 TaskUpdate 把它们标为 completed 或重新规划任务列表。")
        messages.append({"role": "user", "content": "\n".join(lines)})
        return True
    except Exception:
        return False


def _task_update(task_id, status, emit, ctx=None):
    """TaskUpdate tool: update a single task's status by ID.

    Much cheaper than TodoWrite (no need to re-send the full list).
    Modifies the in-place store and emits todo_update with the full list.

    附带依赖守卫：把还没满足依赖的任务标成 completed / in_progress 会让
    依赖图失真（下游会以为可以开工了）。这里**不硬拦**（模型有时确实提前
    做完了），但必须吭声，并回告更新后的可开工集合。
    """
    store = _store_for(ctx)
    if not store:
        # No tasks created yet — nothing to update
        return f"[TaskUpdate] 错误：没有活跃的任务列表（需要先调用 TodoWrite）"
    # Find and update the task
    updated = False
    hit = None
    for t in store:
        if t.get("id") == str(task_id) or t.get("id") == task_id:
            t["status"] = status
            hit = t
            updated = True
            break
    if not updated:
        return f"[TaskUpdate] 警告：未找到 ID={task_id} 的任务"

    guard = ""
    if hit is not None and status in ("completed", "in_progress"):
        st = {x.get("id"): (x.get("status") or "pending") for x in store}
        unmet = sorted(d for d in (hit.get("depends_on") or []) if st.get(d) != "completed")
        if unmet:
            guard = ("\n⚠️ 依赖未满足：任务 %s 依赖 %s 还没标记 completed，"
                     "现在就标 %s 会让下游误以为可以开工。"
                     "如果确实提前做完了，请先把依赖任务补标为 completed。"
                     % (hit["id"], "、".join(unmet), status))

    # ★ 同 _todo_write：把当前 store 写一份到 _LAST_TODO_SNAPSHOT，
    #   收尾时随最后一条 assistant 落盘。
    try:
        _is_sub = bool(ctx and ctx.get("subagent"))
        _scope = ("sub:" + str(ctx.get("todo_scope") or "")) if _is_sub else "main"
        _LAST_TODO_SNAPSHOT["todos"] = list(store)
        _LAST_TODO_SNAPSHOT["ts"] = time.time()
        _LAST_TODO_SNAPSHOT["scope"] = _scope
    except Exception:
        pass

    if emit:
        emit({"type": "todo_update", "todos": list(store)})
    completed = sum(1 for t in store if t.get("status") == "completed")
    msg = f"[TaskUpdate] 任务 {task_id}: {status} ({completed}/{len(store)} 完成)"
    hint = _ready_hint(_todo_ready(store))
    if hint:
        msg += "\n" + hint
    return msg + guard

def _plan(summary, steps, emit, abort_check, plan_callback=None):
    """Plan tool: submit a plan for user approval. Blocks until user decides.

    Enhanced with: dependency graph analysis, total time estimate,
    risk summary, parallel group detection, and structured step data.
    """
    # Normalize steps: ensure each has expected fields
    normalized_steps = []
    total_estimate = 0
    risk_counts = {"low": 0, "medium": 0, "high": 0}
    total_files = set()

    for i, s in enumerate(steps):
        step_id = s.get("id") or f"step-{i+1}"
        title = s.get("title", f"步骤 {i+1}")
        detail = s.get("detail", "")
        files = s.get("files", []) or []
        depends_on = s.get("depends_on", []) or []
        estimated_minutes = s.get("estimated_minutes") or 0
        risk = s.get("risk", "medium")
        if risk not in ("low", "medium", "high"):
            risk = "medium"

        normalized_steps.append({
            "id": step_id,
            "title": title,
            "detail": detail,
            "files": files,
            "depends_on": depends_on,
            "estimated_minutes": estimated_minutes,
            "risk": risk,
            "status": "pending",
        })
        total_estimate += estimated_minutes
        risk_counts[risk] += 1
        for f in files:
            total_files.add(f)

    # Compute parallel groups (topological layers)
    #
    # ★ 这里以前手抄了一份拓扑分层，而且成环时把剩余步骤**静默**塞进最后一层。
    #   后果：环上的步骤看起来进了某一层，实际永远不会被判定为可执行，
    #   界面上却一切正常。现在改成复用 workflow 的 DAG 引擎（唯一真源），
    #   成环就明确报错 —— 静默是这类缺陷最难排查的部分。
    step_ids = {s["id"] for s in normalized_steps}
    for s in normalized_steps:
        s["depends_on"] = [d for d in s["depends_on"] if d in step_ids and d != s["id"]]
    dag = _analyze_dag([{"id": s["id"], "depends_on": list(s["depends_on"])}
                        for s in normalized_steps])
    layers = dag["layers"]
    cycle_err = dag["cycle"]

    # Build enriched plan data
    plan_data = {
        "summary": summary,
        "steps": normalized_steps,
        "stats": {
            "total_steps": len(normalized_steps),
            "total_estimated_minutes": total_estimate,
            "total_files": len(total_files),
            "risk_counts": risk_counts,
            "parallel_layers": len(layers),
            "has_cycle": bool(cycle_err),
        },
        "parallel_layers": layers,
        "cycle_error": cycle_err,
    }

    # 成环提示：四条返回路径都要带上，别只在某一支说
    cycle_note = ""
    if cycle_err:
        cycle_note = ("\n\n⚠️ 计划的步骤依赖成环：%s\n"
                      "成环的步骤无法被分层执行（它们永远等不到上游完成）。"
                      "请修正 depends_on 后重新提交。" % cycle_err)

    # 并行批次：告诉模型哪些步骤可以在同一轮里一起下发
    def _batch_note():
        if len(layers) <= 1:
            return ""
        parts = ["\n\n🔀 并行批次（同批次内互不依赖，可在同一轮里并行下发）："]
        for i, layer in enumerate(layers, 1):
            parts.append("\n  第 %d 批：%s" % (i, "、".join(layer)))
        return "".join(parts)

    if plan_callback:
        # ★ 三态返回（2026-09-16）：
        #   True  → 用户批准，按计划执行
        #   False → 用户**主动**拒绝（他看到了计划、点了拒绝）
        #   None  → 当前通道**没有审批能力**（如手机微信侧，没人能看到这个计划）
        #
        # 必须区分后两者。以前只有 True/False 两态，微信桥接层没法表达"我拒签
        # 是因为手机上根本没有弹窗"，只能复用 False 的文案，于是 agent 收到的是
        # "计划被用户拒绝" —— 它信以为真，以为用户不满意，就重新做了一版更深
        # 的计划再提交，又被秒拒，白烧两轮 token（2026-09-16 用户实际踩到）。
        # 对 None 要说清是"通道限制"，并明确告诉 agent 换什么策略：别再规划了，
        # 直接干活或者直接向用户提问。
        approved = plan_callback(plan_data)
        if approved is None:
            # ★ 注意：None 的语义是「审批结果无法确认」，涵盖两种常见情形：
            #   ① 通道本身没有审批能力（如手机微信侧，没人看得到这个计划）；
            #   ② 计划已下发但用户在超时前没表态（页面刷没了 / 人离开了）。
            #   两种情况都**不是**用户拒绝了方案。措辞上必须说清这一点，
            #   否则模型会误以为"用户不满意，我得改一版再提"，然后白烧一轮。
            note = (
                "[Plan] ⚠️ 计划未能获得审批（超时未表态，或当前通道无法展示计划）。\n"
                "这不是用户拒绝了你的方案，也没有任何'用户反馈'可供参考 —— "
                "不要因此改写方案或重新提交一次计划。\n"
                "请换一种方式推进：\n"
                "  1) 先把关键的不确定点整理成 1~3 个简短问题，直接问用户；\n"
                "  2) 或者对低风险、可回退的只读步骤直接开始执行（例如先读代码、先做诊断），\n"
                "     把有副作用的改动留给用户明确同意后再做。\n"
                "  3) 把你已经确认的结论先完整讲给用户听 —— 哪怕计划没批，"
                "分析结果也不该被浪费。"
            )
            return note + cycle_note
        if approved:
            msg = f"[Plan] ✅ 计划已批准！\n\n{summary}\n\n"
            msg += f"📊 共 {len(normalized_steps)} 个步骤，预估约 {total_estimate} 分钟"
            if total_files:
                msg += f"，涉及 {len(total_files)} 个文件"
            msg += "\n\n执行步骤："
            for s in normalized_steps:
                risk_icon = {"low": "🟢", "medium": "🟡", "high": "🔴"}.get(s["risk"], "⚪")
                time_str = f"（~{s['estimated_minutes']}min）" if s["estimated_minutes"] else ""
                msg += f"\n  {s['id']}. {risk_icon} {s['title']}{time_str}"
            return msg + _batch_note() + cycle_note
        return ("[Plan] ❌ 计划被用户拒绝。请根据用户反馈调整方案后重新提交。"
                + cycle_note)

    if emit:
        emit({"type": "plan_submitted", "plan": plan_data})

    msg = f"[Plan] 计划已提交：\n{summary}\n\n"
    msg += f"📊 共 {len(normalized_steps)} 个步骤，预估约 {total_estimate} 分钟"
    if total_files:
        msg += f"，涉及 {len(total_files)} 个文件"
    msg += "\n\n步骤："
    for s in normalized_steps:
        risk_icon = {"low": "🟢", "medium": "🟡", "high": "🔴"}.get(s["risk"], "⚪")
        time_str = f"（~{s['estimated_minutes']}min）" if s["estimated_minutes"] else ""
        msg += f"\n  {s['id']}. {risk_icon} {s['title']}{time_str}"
    return msg + _batch_note() + cycle_note

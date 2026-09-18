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
def _todo_write(todos, emit):
    """TodoWrite tool: create/update a task list shown in the UI."""
    global _TODO_STORE
    _TODO_STORE[:] = list(todos)  # sync to store so TaskUpdate can modify individual items
    if emit:
        emit({"type": "todo_update", "todos": todos})
    completed = sum(1 for t in todos if t.get("status") == "completed")
    in_progress = sum(1 for t in todos if t.get("status") == "in_progress")
    pending = sum(1 for t in todos if t.get("status") == "pending")
    return (f"[TodoWrite] 任务列表已更新："
            f"{completed}/{len(todos)} 完成，{in_progress} 进行中，{pending} 待执行")

# In-process task store for TaskUpdate (lightweight single-task status updates)
_TODO_STORE = []

def _task_update(task_id, status, emit):
    """TaskUpdate tool: update a single task's status by ID.

    Much cheaper than TodoWrite (no need to re-send the full list).
    Modifies the in-place store and emits todo_update with the full list.
    """
    global _TODO_STORE
    if not _TODO_STORE:
        # No tasks created yet — nothing to update
        return f"[TaskUpdate] 错误：没有活跃的任务列表（需要先调用 TodoWrite）"
    # Find and update the task
    updated = False
    for t in _TODO_STORE:
        if t.get("id") == str(task_id) or t.get("id") == task_id:
            old = t.get("status", "?")
            t["status"] = status
            updated = True
            break
    if not updated:
        return f"[TaskUpdate] 警告：未找到 ID={task_id} 的任务"
    if emit:
        emit({"type": "todo_update", "todos": list(_TODO_STORE)})
    completed = sum(1 for t in _TODO_STORE if t.get("status") == "completed")
    return f"[TaskUpdate] 任务 {task_id}: {status} ({completed}/{len(_TODO_STORE)} 完成)"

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
    step_ids = {s["id"] for s in normalized_steps}
    deps_map = {s["id"]: set(s["depends_on"]) & step_ids for s in normalized_steps}
    layers = []
    remaining = set(step_ids)
    placed = set()
    while remaining:
        layer = set()
        for sid in remaining:
            if deps_map[sid].issubset(placed):
                layer.add(sid)
        if not layer:
            # Circular dependency — just add all remaining as last layer
            layer = remaining
        layers.append(sorted(layer))
        placed |= layer
        remaining -= layer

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
        },
        "parallel_layers": layers,
    }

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
            return note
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
            return msg
        return "[Plan] ❌ 计划被用户拒绝。请根据用户反馈调整方案后重新提交。"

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
    return msg

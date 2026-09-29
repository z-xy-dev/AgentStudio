"""终端错误一键修复（后台异步任务）。

用户在终端面板点「修复」时，不打断当前正在跑的主对话，
而是开一个独立线程 + 独立会话专门做修复，完成后通过通知流回调。

设计原则：
- 修复是独立小任务，不该跟主对话抢占资源
- 修复会话保留在会话列表里，用户可以事后查看完整过程
- 修复期间主对话完全不受影响
"""
import copy
import json
import os
import time
import uuid

from flask import Blueprint, jsonify, request

import agent.loop as agent_loop
import agent.usage_store as usage_store

from . import state as S
from .state import (
    ABORT, BG_TURNS, READONLY_TOOLS, _LOCK, _MAIN_CFG_KEYS,
    _as_bool, _build_fallback_cfgs, _log, _norm_dir_key,
    _register_turn, _resolve_active_main, _safe_project_dir,
    _unregister_turn,
    load_conversation, new_conversation, notify_all, save_conversation,
)

bp = Blueprint("debug", __name__)

# 正在运行的修复任务：task_id -> {conv_id, turn_id, project_dir, start_time}
ACTIVE_FIXES = {}
ACTIVE_FIXES_LOCK = threading.Lock() if False else None  # 用全局 _LOCK


@bp.route("/api/debug/fix", methods=["POST"])
def debug_fix():
    """启动一个后台修复任务。

    请求体：
      - project_dir: 项目目录
      - error_output: 终端错误输出（纯文本）
      - command: 失败的命令（可选，用于上下文）
      - model_id: 指定模型（可选，默认用当前激活模型）

    返回：
      - task_id: 修复任务 ID
      - conversation_id: 修复会话 ID（可事后查看完整过程）
    """
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400

    error_output = (body.get("error_output") or "").strip()
    if not error_output:
        return jsonify({"error": "error_output is required"}), 400

    # 错误输出太长就截断（保留尾部，报错信息通常在最后）
    if len(error_output) > 4000:
        error_output = error_output[-4000:]

    command = (body.get("command") or "").strip()[:200]

    # 构造修复提示词
    cmd_part = f"\n**执行的命令**：\n```\n{command}\n```\n" if command else ""
    prompt = (
        "终端命令执行失败了，请分析下面的错误输出，找出原因并自动修复：\n\n"
        f"```\n{error_output}\n```\n"
        f"{cmd_part}\n"
        "请按以下步骤处理：\n"
        "1. 用 SearchCodebase 或 Grep 搜索错误相关的代码，定位到具体文件和代码行\n"
        "2. 分析错误原因\n"
        "3. 如果能确定修复方案，直接用 Edit 工具修改对应文件\n"
        "4. 修复后用 Bash 重新运行命令验证是否解决\n"
        "5. 最后给出修复总结：改了什么文件、为什么这么改、验证结果\n\n"
        "项目目录：" + project_dir
    )

    # 新建一个独立会话（不混入主对话）
    title = "🔧 修复：" + (command[:40] if command else error_output[:40])
    conv = new_conversation(project_dir, title)
    new_user = {"content": prompt, "images": []}
    history = []

    # 准备模型配置
    runtime = copy.deepcopy(S.config)
    models = S.config.get("models") or []
    mid = body.get("model_id") or S.config.get("active_model_id")
    sel = next((m for m in models if m.get("id") == mid), None) or (models[0] if models else None)
    if sel:
        runtime["main"] = {k: sel.get(k) for k in _MAIN_CFG_KEYS if k in sel}
        runtime["main"]["_fallback_cfgs"] = _build_fallback_cfgs(models, sel)

    # 修复任务默认允许写（不然没法修）
    allow_write = True
    task_id = uuid.uuid4().hex[:12]
    bg_turn_id = uuid.uuid4().hex
    _register_turn(conv["id"], bg_turn_id)
    with _LOCK:
        BG_TURNS.add(bg_turn_id)

    with _LOCK:
        ACTIVE_FIXES[task_id] = {
            "conv_id": conv["id"],
            "turn_id": bg_turn_id,
            "project_dir": project_dir,
            "start_time": time.time(),
            "status": "running",
        }

    # ---- 后台 worker ----
    bg_buf = []

    def bemit(ev):
        if ev.get("type") == "usage":
            try:
                u = ev.get("usage") or {}
                usage_store.record(ev.get("model_id") or "main",
                                   u.get("prompt_tokens", 0), u.get("completion_tokens", 0),
                                   u.get("total_tokens", 0),
                                   u.get("prompt_cache_hit_tokens", 0))
            except Exception:
                pass
        # 转发关键事件到通知流
        _t = ev.get("type")
        if _t in ("notice", "todo_update", "error", "tool"):
            try:
                fwd = {"type": _t, "background": True, "fix_task": True,
                       "conversation_id": conv["id"], "task_id": task_id}
                if _t == "notice":
                    fwd["text"] = ev.get("text", "")
                elif _t == "todo_update":
                    fwd["todos"] = ev.get("todos") or []
                elif _t == "tool":
                    fwd.update({"name": ev.get("name"), "status": ev.get("status"),
                                "input": ev.get("input") or {},
                                "tool_id": ev.get("tool_id")})
                elif _t == "error":
                    fwd["message"] = ev.get("message", "")
                notify_all(fwd)
            except Exception:
                pass
        with _LOCK:
            bg_buf.append(ev)
            if len(bg_buf) > 500:
                del bg_buf[:250]

    def bperm(name, args):
        # 修复任务：读工具全放行，写/执行类也放行（不然修不了）
        return True

    def bplan(plan_data):
        return True

    def babort():
        with _LOCK:
            return ABORT.get(bg_turn_id, False)

    def bg_worker():
        _produced_box = []
        t0 = time.time()
        try:
            produced = agent_loop.run_agent(
                new_user, history, project_dir, runtime, bemit, bperm, babort,
                conv_id=conv["id"], plan_callback=bplan,
                produced_out=_produced_box, turn_id=bg_turn_id,
                conv_meta=conv)
        except Exception as e:
            try:
                friendly = agent_loop._friendly_error(e)
            except Exception:
                friendly = str(e)
            produced = list(_produced_box) or [
                {"role": "user", "content": new_user.get("content", "")}]
            notify_all({
                "type": "notice",
                "text": f"⚠️ 修复任务失败：{friendly}",
                "background": True, "fix_task": True,
                "task_id": task_id, "conversation_id": conv["id"],
            })

        # 落盘
        _now = time.time()
        turn_model = (sel or {}).get("id") or "main"
        for m in produced:
            if m.get("role") == "assistant":
                m["model_id"] = turn_model
            if "timestamp" not in m:
                m["timestamp"] = _now
        latest = load_conversation(conv["id"]) or conv
        base = latest.get("messages", []) if isinstance(latest, dict) else []
        conv["messages"] = base + produced
        conv["last_model_id"] = turn_model
        conv["updated_at"] = time.time()
        save_conversation(conv)

        # 提取修复结果摘要
        summary = ""
        for m in reversed(produced):
            if m.get("role") == "assistant":
                summary = (m.get("content") or "")[:200]
                break

        # 清理状态
        _unregister_turn(conv["id"], bg_turn_id)
        with _LOCK:
            BG_TURNS.discard(bg_turn_id)
            if task_id in ACTIVE_FIXES:
                ACTIVE_FIXES[task_id]["status"] = "done"
                ACTIVE_FIXES[task_id]["duration"] = round(time.time() - t0, 1)

        # 通知前端修复完成
        notify_all({
            "type": "fix_done",
            "task_id": task_id,
            "conversation_id": conv["id"],
            "summary": summary,
            "duration": round(time.time() - t0, 1),
        })

    threading.Thread(target=bg_worker, daemon=True).start()
    _log(f"[debug-fix] 修复任务已启动: task_id={task_id}, conv_id={conv['id'][:8]}")

    return jsonify({
        "task_id": task_id,
        "conversation_id": conv["id"],
        "status": "running",
    })


@bp.route("/api/debug/fixes", methods=["GET"])
def list_fixes():
    """列出当前运行中的修复任务。"""
    with _LOCK:
        result = []
        for tid, info in ACTIVE_FIXES.items():
            result.append({
                "task_id": tid,
                "conversation_id": info.get("conv_id"),
                "project_dir": info.get("project_dir"),
                "status": info.get("status"),
                "duration": round(time.time() - info.get("start_time", time.time()), 1),
            })
    return jsonify({"fixes": result})

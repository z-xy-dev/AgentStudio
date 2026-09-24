"""检查点 / Diff 审阅—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

共享状态与核心 helper 在 webapp.state；全局 config 经 S.config 访问，
保持"重新赋值全局可见"的语义（5 处 global config 重赋值点均照此迁移）。
"""
import copy
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid

from flask import Blueprint, Response, jsonify, request, send_from_directory

import agent.billing as billing
import agent.harness as harness
import agent.loop as agent_loop
import agent.observability as observability
import agent.providers as providers
import agent.runstate as runstate
import agent.session_state as session_state
import agent.substate as substate
import agent.usage_store as usage_store

from . import state as S
from .state import (
    ABORT, ACTIVE_TURNS, BG_TURNS, BASE_DIR, INJECT, MAX_INJECT_CHARS, NOTIFY_LOCK, NOTIFY_QUEUES,
    PENDING, PLAN_APPROVAL, READONLY_TOOLS, _CONV_ID_RE, _LOCK, _MAIN_CFG_KEYS, _MASK_PREFIX,
    _as_bool, _build_fallback_cfgs, _log, _mask_config, _norm_dir_key,
    _register_turn, _resolve_active_main, _resolve_in_project,
    _safe_project_dir, _safe_seg, _trash, _unmask_config, _unregister_turn,
    conv_path, list_conversations, load_config, load_conversation,
    new_conversation, notify_all, save_config, save_conversation,
)

bp = Blueprint("diff", __name__)

@bp.route("/api/checkpoints/<conv_id>", methods=["GET"])
def api_checkpoints_list(conv_id):
    """列出会话的所有 checkpoint"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", S.config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    
    from agent.checkpoint import CheckpointManager
    mgr = CheckpointManager(project_dir, conv_id)
    cps = mgr.list()
    return jsonify({"checkpoints": cps})

@bp.route("/api/checkpoints/<conv_id>/<cp_id>/diff", methods=["GET"])
def api_checkpoint_diff(conv_id, cp_id):
    """获取某个 checkpoint 的变更摘要"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", S.config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    
    from agent.checkpoint import CheckpointManager
    mgr = CheckpointManager(project_dir, conv_id)
    diff_info = mgr.get_diff(cp_id)
    if not diff_info:
        return jsonify({"error": "checkpoint 不存在"}), 404
    return jsonify(diff_info)

@bp.route("/api/checkpoints/<conv_id>/<cp_id>/restore", methods=["POST"])
def api_checkpoint_restore(conv_id, cp_id):
    """回滚到指定 checkpoint"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", S.config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    
    from agent.checkpoint import CheckpointManager
    mgr = CheckpointManager(project_dir, conv_id)
    ok, msg, files = mgr.restore(cp_id)
    return jsonify({"ok": ok, "message": msg, "restored_files": files})

# ============== Diff / Staging API ==============

@bp.route("/api/diffs/<conv_id>", methods=["GET"])
def api_diffs_list(conv_id):
    """列出会话的所有暂存 diff"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", S.config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"diffs": [], "error": "invalid project_dir"}), 400
    status = request.args.get("status", "")  # 可选: pending/accepted/rejected
    
    from agent.diff_engine import StagingManager
    mgr = StagingManager(project_dir, conv_id)
    diffs = mgr.list_all()
    if status:
        diffs = [d for d in diffs if d["status"] == status]
    return jsonify({"diffs": diffs})

@bp.route("/api/diffs/<conv_id>/<diff_id>", methods=["GET"])
def api_diff_detail(conv_id, diff_id):
    """获取单个 diff 的详情和 diff 文本"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", S.config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    
    from agent.diff_engine import StagingManager
    mgr = StagingManager(project_dir, conv_id)
    meta = mgr.get(diff_id)
    if not meta:
        return jsonify({"error": "diff 不存在"}), 404
    diff_text = mgr.get_diff_text(diff_id)
    original = mgr.get_original_content(diff_id)
    modified = mgr.get_modified_content(diff_id)
    return jsonify({
        "meta": meta,
        "diff_text": diff_text,
        "original": original,
        "modified": modified,
    })

@bp.route("/api/diffs/<conv_id>/<diff_id>/accept", methods=["POST"])
def api_diff_accept(conv_id, diff_id):
    """接受一个 diff（写入实际文件）"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", S.config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    
    from agent.diff_engine import StagingManager
    try:
        mgr = StagingManager(project_dir, conv_id)
        ok, msg = mgr.accept(diff_id)
    except OSError as e:
        # 暂存区或目标文件被占用（Windows 文件锁）时不要 500，返回可读错误让前端提示
        return jsonify({"ok": False, "message": f"无法访问暂存区：{e}"}), 200
    return jsonify({"ok": ok, "message": msg})

@bp.route("/api/diffs/<conv_id>/<diff_id>/reject", methods=["POST"])
def api_diff_reject(conv_id, diff_id):
    """拒绝一个 diff"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", S.config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    
    from agent.diff_engine import StagingManager
    try:
        mgr = StagingManager(project_dir, conv_id)
        ok, msg = mgr.reject(diff_id)
    except OSError as e:
        return jsonify({"ok": False, "message": f"无法访问暂存区：{e}"}), 200
    return jsonify({"ok": ok, "message": msg})

@bp.route("/api/diffs/<conv_id>/groups", methods=["GET"])
def api_diff_groups(conv_id):
    """获取按模块分组的 pending diff"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", S.config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"groups": {}, "error": "invalid project_dir"}), 400
    from agent.diff_engine import StagingManager
    mgr = StagingManager(project_dir, conv_id)
    groups = mgr.group_pending()
    return jsonify({"groups": groups})

@bp.route("/api/diffs/<conv_id>/batch", methods=["POST"])
def api_diff_batch(conv_id):
    """批量操作：全部接受/全部拒绝/按分组接受/按分组拒绝"""
    data = request.get_json(silent=True) or {}
    # project_dir 可以从 query 参数或 body 中获取
    pd_raw = request.args.get("project_dir", "") or data.get("project_dir", "") or S.config["server"]["default_project_dir"]
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(pd_raw)
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    
    from agent.diff_engine import StagingManager
    action = data.get("action", "")
    try:
        mgr = StagingManager(project_dir, conv_id)
        if action == "accept_all":
            results = mgr.batch_accept_all()
            return jsonify({"ok": True, "results": results})
        elif action == "reject_all":
            count = mgr.batch_reject_all()
            return jsonify({"ok": True, "count": count})
        elif action == "accept_group":
            group = data.get("group", "")
            if not group:
                return jsonify({"error": "缺少 group 参数"}), 400
            results, msg = mgr.batch_accept_group(group)
            return jsonify({"ok": True, "results": results, "message": msg})
        elif action == "reject_group":
            group = data.get("group", "")
            if not group:
                return jsonify({"error": "缺少 group 参数"}), 400
            count, msg = mgr.batch_reject_group(group)
            return jsonify({"ok": True, "count": count, "message": msg})
        else:
            return jsonify({"error": "未知操作"}), 400
    except OSError as e:
        # 暂存区创建/访问失败（Windows 文件锁）时返回可读错误而不是 500，
        # 否则前端 r.json() 抛错、"全部接受"面板会一直卡住关不掉。
        return jsonify({"ok": False, "message": f"无法访问暂存区：{e}", "results": [], "count": 0}), 200

# ─── Hunk 级操作：逐块接受 / 拒绝 ───
@bp.route("/api/diffs/<conv_id>/<diff_id>/hunks", methods=["GET"])
def api_diff_hunks(conv_id, diff_id):
    """获取 diff 的所有 hunk 及状态"""
    project_dir = _safe_project_dir(request.args.get("project_dir", S.config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    from agent.diff_engine import StagingManager
    mgr = StagingManager(project_dir, conv_id)
    hunks, statuses = mgr.get_hunks(diff_id)
    # 返回精简格式，减少传输量
    simple_hunks = []
    for i, (h, s) in enumerate(zip(hunks, statuses)):
        adds = sum(1 for t, _ in h["lines"] if t == "add")
        dels = sum(1 for t, _ in h["lines"] if t == "del")
        simple_hunks.append({
            "index": i,
            "status": s,
            "old_start": h["old_start"],
            "old_count": h["old_count"],
            "new_start": h["new_start"],
            "new_count": h["new_count"],
            "additions": adds,
            "deletions": dels,
        })
    return jsonify({"ok": True, "hunks": simple_hunks})

@bp.route("/api/diffs/<conv_id>/<diff_id>/hunks/<int:hunk_index>/accept", methods=["POST"])
def api_diff_hunk_accept(conv_id, diff_id, hunk_index):
    """接受单个 hunk"""
    data = request.get_json(silent=True) or {}
    pd_raw = request.args.get("project_dir", "") or data.get("project_dir", "") or S.config["server"]["default_project_dir"]
    project_dir = _safe_project_dir(pd_raw)
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    from agent.diff_engine import StagingManager
    mgr = StagingManager(project_dir, conv_id)
    ok, msg, meta = mgr.accept_hunk(diff_id, hunk_index)
    return jsonify({"ok": ok, "message": msg, "meta": meta})

@bp.route("/api/diffs/<conv_id>/<diff_id>/hunks/<int:hunk_index>/reject", methods=["POST"])
def api_diff_hunk_reject(conv_id, diff_id, hunk_index):
    """拒绝单个 hunk"""
    data = request.get_json(silent=True) or {}
    pd_raw = request.args.get("project_dir", "") or data.get("project_dir", "") or S.config["server"]["default_project_dir"]
    project_dir = _safe_project_dir(pd_raw)
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    from agent.diff_engine import StagingManager
    mgr = StagingManager(project_dir, conv_id)
    ok, msg, meta = mgr.reject_hunk(diff_id, hunk_index)
    return jsonify({"ok": ok, "message": msg, "meta": meta})

# ─────────────────────────────────────────────────────────────────────
# DSH-style run traceability API ("Every run is traceable")
# ─────────────────────────────────────────────────────────────────────

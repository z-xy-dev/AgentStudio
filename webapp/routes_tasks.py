"""后台任务—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("tasks", __name__)

@bp.route("/api/tasks", methods=["GET"])
def api_tasks_list():
    """列出所有后台任务"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent.tools import bg_manager
    tasks = bg_manager().list_tasks(project_dir=project_dir)
    return jsonify({"tasks": tasks})

@bp.route("/api/tasks/<task_id>", methods=["GET"])
def api_tasks_get(task_id):
    """获取单个任务详情"""
    from agent.tools import bg_manager
    task = bg_manager().get_task(task_id)
    if not task:
        return jsonify({"error": "任务不存在"}), 404
    return jsonify({"task": task})

@bp.route("/api/tasks/<task_id>/output", methods=["GET"])
def api_tasks_output(task_id):
    """获取任务输出"""
    from agent.tools import bg_manager
    tail = int(request.args.get("tail", 200))
    offset = int(request.args.get("offset", 0))
    result = bg_manager().get_output(task_id, tail_lines=tail, offset=offset)
    if result is None:
        return jsonify({"error": "任务不存在"}), 404
    return jsonify(result)

@bp.route("/api/tasks/<task_id>/stop", methods=["POST"])
def api_tasks_stop(task_id):
    """停止（终止）一个运行中的任务"""
    from agent.tools import bg_manager
    ok, msg = bg_manager().stop_task(task_id)
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    return jsonify({"ok": True, "message": msg})

@bp.route("/api/tasks/<task_id>", methods=["DELETE"])
def api_tasks_cleanup(task_id):
    """清理已结束的任务（从注册表移除并删除日志文件）"""
    from agent.tools import bg_manager
    ok = bg_manager().cleanup(task_id)
    if not ok:
        return jsonify({"ok": False, "error": "任务不存在"}), 404
    return jsonify({"ok": True, "message": "已清理"})

@bp.route("/api/tasks/list", methods=["GET"])
def api_tasks_list_alt():
    """Alias for /api/tasks (compatibility)"""
    return api_tasks_list()

@bp.route("/api/tasks/cleanup", methods=["POST"])
def api_tasks_cleanup_all():
    """Clean up all finished tasks"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    from agent.tools import bg_manager
    mgr = bg_manager()
    tasks = mgr.list_tasks(project_dir=project_dir)
    count = 0
    for t in tasks:
        if t.get("status") != "running":
            if mgr.cleanup(t["id"]):
                count += 1
    return jsonify({"ok": True, "cleaned": count})

@bp.route("/api/tasks/<task_id>/remove", methods=["POST"])
def api_tasks_remove_alt(task_id):
    """Alias for DELETE /api/tasks/<id> (compatibility)"""
    from agent.tools import bg_manager
    ok = bg_manager().cleanup(task_id)
    if not ok:
        return jsonify({"ok": False, "error": "任务不存在"}), 404
    return jsonify({"ok": True, "message": "已删除"})

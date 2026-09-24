"""工作流—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("workflow", __name__)

def _wf_model_override(model_id):
    """工作流步骤指定 model_id 时构建运行时配置（复用主链路的解析与 fallback）。"""
    runtime = copy.deepcopy(S.config)
    main_cfg, _sel = _resolve_active_main(model_id)
    runtime["main"] = main_cfg
    return runtime

@bp.route("/api/workflows", methods=["GET"])
def api_workflows_list():
    """列出工作流 + 最近运行记录"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import workflow as agent_workflow
    return jsonify({
        "workflows": agent_workflow.load_workflows(project_dir),
        "runs": agent_workflow.list_runs(project_dir, limit=20),
    })

@bp.route("/api/workflows", methods=["POST"])
def api_workflows_save():
    """新建 / 更新工作流（按 id upsert）"""
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import workflow as agent_workflow
    ok, err = agent_workflow.upsert_workflow(project_dir, body.get("workflow") or {})
    if not ok:
        return jsonify({"error": err}), 400
    return jsonify({"ok": True})

@bp.route("/api/workflows/<wf_id>", methods=["DELETE"])
def api_workflows_delete(wf_id):
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import workflow as agent_workflow
    ok = agent_workflow.delete_workflow(project_dir, wf_id)
    return jsonify({"ok": bool(ok)})

@bp.route("/api/workflows/<wf_id>/run", methods=["POST"])
def api_workflows_run(wf_id):
    """后台运行一个工作流，立即返回 run_id（前端轮询进度）"""
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import workflow as agent_workflow
    wf = next((w for w in agent_workflow.load_workflows(project_dir) if w.get("id") == wf_id), None)
    if not wf:
        return jsonify({"error": "工作流不存在"}), 404

    variables = body.get("variables") or {}
    allow_write = bool((S.config.get("background") or {}).get("allow_write", False))
    run_id = agent_workflow.new_run_id()

    def _worker():
        agent_workflow.run_workflow(
            project_dir, wf, S.config, variables=variables,
            readonly_tools=READONLY_TOOLS, allow_write=allow_write,
            model_override_fn=_wf_model_override, run_id=run_id,
        )

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({"ok": True, "started": True, "run_id": run_id})

@bp.route("/api/workflows/runs/<run_id>", methods=["GET"])
def api_workflow_run_detail(run_id):
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import workflow as agent_workflow
    run = agent_workflow.load_run(project_dir, run_id)
    if not run:
        return jsonify({"error": "运行记录不存在"}), 404
    return jsonify({"run": run})

@bp.route("/api/workflows/runs/<run_id>/abort", methods=["POST"])
def api_workflow_run_abort(run_id):
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import workflow as agent_workflow
    ok = agent_workflow.abort_run(run_id)
    return jsonify({"ok": bool(ok)})

# ============ Git 工作台 ============

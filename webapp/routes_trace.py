"""运行轨迹—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("trace", __name__)

@bp.route("/api/traces", methods=["GET"])
def api_traces_list():
    """List run summaries for a conversation, newest first."""
    conv_id = _safe_seg(request.args.get("conv_id", ""))
    return jsonify({"runs": harness.list_runs(conv_id)})

@bp.route("/api/traces/<conv_id>/<run_id>", methods=["GET"])
def api_trace_detail(conv_id, run_id):
    """Return the full trajectory of a single run."""
    conv_id = _safe_seg(conv_id)
    run_id = _safe_seg(run_id)
    run = harness.get_run(conv_id, run_id)
    if not run:
        return jsonify({"error": "not found"}), 404
    return jsonify(run)

# ---- 本地自动化编排（Automations 轻量版）----
# 定时触发 agent 任务（对标 Cursor 2026 Automations）：调度器每隔一段时间检查
# config.automations 里启用且到点的任务，派发到后台线程运行，跑完通过通知通道提醒。

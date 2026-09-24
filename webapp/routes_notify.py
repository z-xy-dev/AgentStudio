"""通知 SSE—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("notify", __name__)

@bp.route("/api/notifications")
def api_notifications():
    """Server -> browser push channel for out-of-band events (background task done, notices).

    The chat stream is per-request and closes when a run finishes; background tasks need a
    separate long-lived channel to tell the UI they completed. The browser opens one
    EventSource to this endpoint and we fan out every notify_all() event to all subscribers.
    """
    q = queue.Queue(maxsize=500)
    with NOTIFY_LOCK:
        NOTIFY_QUEUES.add(q)

    def gen():
        try:
            yield f"data: {json.dumps({'type': 'notify_hello'}, ensure_ascii=False)}\n\n"
            while True:
                try:
                    ev = q.get(timeout=15)
                except queue.Empty:
                    # 心跳：既保活连接，也让"客户端已断开"能在 yield 时被发现，
                    # 否则 q.get() 会永久阻塞、SSE 线程与 NOTIFY_QUEUES 条目都回收不掉。
                    yield ": ping\n\n"
                    continue
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except GeneratorExit:
            pass
        finally:
            with NOTIFY_LOCK:
                NOTIFY_QUEUES.discard(q)

    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

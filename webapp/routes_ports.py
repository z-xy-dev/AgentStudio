"""端口诊断—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("ports", __name__)

# ══════════════════════════════════════════════════════════════
# 端口实时视图（界面化复用 port-doctor 技能，取数/安全逻辑单一来源）
# ══════════════════════════════════════════════════════════════
_PORT_DOCTOR = os.path.join(
    BASE_DIR, "builtin_skills", "port-doctor", "scripts", "port_doctor.py")

def _run_port_doctor(args, timeout=20):
    """以子进程调用 port_doctor 技能脚本，返回 (rc, stdout, stderr)。"""
    try:
        proc = subprocess.run(
            [sys.executable, _PORT_DOCTOR] + args,
            capture_output=True, timeout=timeout,
            encoding="utf-8", errors="replace")
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return 1, "", "port_doctor 执行超时"
    except Exception as e:  # noqa: BLE001
        return 1, "", "%s: %s" % (type(e).__name__, e)

@bp.route("/api/ports", methods=["GET"])
def api_ports():
    """当前所有被监听的端口（只读，供前端端口面板轮询）。

    ?include_all=1 时附带已建立/等待关闭的连接。
    """
    args = ["--json", "scan", "--limit", "0", "--cmdline"]
    if request.args.get("include_all") in ("1", "true"):
        args.append("--all")
    rc, out, errout = _run_port_doctor(args)
    if rc != 0:
        return jsonify({"ok": False,
                        "error": ((errout or out or "port_doctor 失败").strip())[:500]}), 500
    try:
        data = json.loads(out)
    except Exception:  # noqa: BLE001
        return jsonify({"ok": False, "error": "port_doctor 输出解析失败"}), 500
    return jsonify(data)

@bp.route("/api/ports/release", methods=["POST"])
def api_ports_release():
    """释放端口。两段式闸门：body 里必须 confirm=true 才真正执行。

    系统关键进程、以及本服务自己所在的进程链，由 port_doctor 的
    kill_check 硬拒绝（rc=4），这里只做透传。
    """
    body = request.get_json(silent=True) or {}
    port = body.get("port")
    if not isinstance(port, int) or port < 0 or port > 65535:
        return jsonify({"ok": False, "error": "port 必须是 0-65535 的整数"}), 400
    args = ["release", str(port)]
    if body.get("pid") is not None:
        try:
            args += ["--pid", str(int(body["pid"]))]
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "pid 必须是整数"}), 400
    if body.get("all"):
        args.append("--all")
    if body.get("confirm"):
        args.append("--confirm")
    rc, out, errout = _run_port_doctor(args, timeout=30)
    text = (out or "").strip() or (errout or "").strip()
    return jsonify({"ok": rc == 0, "preview": rc == 3, "refused": rc == 4,
                    "rc": rc, "output": text[-4000:]})

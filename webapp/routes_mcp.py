"""MCP 服务器管理—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("mcp", __name__)

@bp.route("/api/mcp/servers", methods=["GET"])
def api_mcp_servers():
    """列出所有已配置的 MCP 服务器及状态"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent.mcp_client import get_mcp_manager, load_mcp_config
    mgr = get_mcp_manager(project_dir)
    servers = mgr.list_servers()
    return jsonify({"servers": servers})

@bp.route("/api/mcp/servers", methods=["POST"])
def api_mcp_servers_add():
    """添加 MCP 服务器配置"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    body = request.get_json(force=True)
    name = body.get("name", "").strip()
    command = body.get("command", "").strip()
    args_list = body.get("args", []) or []
    env = body.get("env", {}) or {}
    # 远程传输：http（Streamable HTTP）/ sse（旧版 HTTP+SSE）
    transport = (body.get("transport") or "").strip().lower()
    url = (body.get("url") or "").strip()
    headers = body.get("headers", {}) or {}
    proxy = (body.get("proxy") or "").strip()
    timeout = body.get("timeout")

    if not name:
        return jsonify({"ok": False, "error": "name 不能为空"}), 400
    if "/" in name or "\\" in name or ".." in name:
        return jsonify({"ok": False, "error": "非法的服务器名称"}), 400
    # 没显式给 transport 时按配置形状推断（有 url → http，有 command → stdio）
    if not transport:
        transport = "http" if url else ("stdio" if command else "")
    if transport not in ("stdio", "http", "sse"):
        return jsonify({"ok": False, "error": f"不支持的传输类型: {transport}"}), 400
    if transport == "stdio" and not command:
        return jsonify({"ok": False, "error": "stdio 传输需要填写 command"}), 400
    if transport in ("http", "sse") and not url:
        return jsonify({"ok": False, "error": "http / sse 传输需要填写 url"}), 400
    if transport in ("http", "sse") and not str(url).lower().startswith(("http://", "https://")):
        return jsonify({"ok": False, "error": "url 必须是 http:// 或 https:// 开头"}), 400

    from agent.mcp_client import load_mcp_config, save_mcp_config, normalize_server_cfg
    servers = load_mcp_config(project_dir)
    entry = {
        "transport": transport,
        "command": command,
        "args": args_list,
        "env": env,
        "url": url,
        "headers": headers,
        "proxy": proxy,
    }
    if timeout:
        entry["timeout"] = timeout
    servers[name] = normalize_server_cfg(entry)
    save_mcp_config(project_dir, servers)
    # 否则 MCPManager 的缓存配置不会更新，界面上"加了看不到"
    try:
        from agent.mcp_client import get_mcp_manager
        get_mcp_manager(project_dir).reload()
    except Exception:
        pass
    return jsonify({"ok": True, "name": name, "transport": transport})

@bp.route("/api/mcp/servers/<name>", methods=["DELETE"])
def api_mcp_servers_remove(name):
    """删除 MCP 服务器配置"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    if "/" in name or "\\" in name or ".." in name:
        return jsonify({"ok": False, "error": "非法的服务器名称"}), 400

    from agent.mcp_client import load_mcp_config, save_mcp_config, get_mcp_manager
    servers = load_mcp_config(project_dir)
    if name not in servers:
        return jsonify({"ok": False, "error": "服务器不存在"}), 404

    del servers[name]
    save_mcp_config(project_dir, servers)

    # Stop the server if running，并让缓存的配置重新读盘（否则界面上"删了还在"）
    mgr = get_mcp_manager(project_dir)
    if name in mgr._servers:
        try:
            mgr._servers[name].stop()
        except Exception:
            pass
        del mgr._servers[name]
    mgr.reload()

    return jsonify({"ok": True})

@bp.route("/api/mcp/servers/<name>/tools", methods=["GET"])
def api_mcp_server_tools(name):
    """获取某个 MCP 服务器提供的工具列表"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent.mcp_client import get_mcp_manager
    mgr = get_mcp_manager(project_dir)
    client = mgr._get_or_start_server(name)
    if not client:
        return jsonify({"error": "无法连接到 MCP 服务器"}), 500
    tools = client.list_tools()
    return jsonify({"tools": tools})

# ============ 工作流（Workflow） ============

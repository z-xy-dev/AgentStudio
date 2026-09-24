"""会话 CRUD—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("conv", __name__)

@bp.route("/api/conversations", methods=["GET"])
def api_list_conv():
    # ★ scope=all：跨项目列出**手机侧（企业微信）**的会话。
    #   手机侧会话固定挂在 default_project_dir 名下，用户一旦在界面上切了项目，
    #   它就彻底从列表里消失 —— 用户看到的是"手机上刚聊完，电脑列表里找不到"。
    #   这里只多带出 via=="wechat" 的，避免把别的项目的普通对话混进来。
    if request.args.get("scope") == "all":
        out = []
        for fn in os.listdir(S.CONV_DIR):
            if not fn.endswith(".json") or fn.startswith("."):
                continue
            try:
                with open(os.path.join(S.CONV_DIR, fn), "r", encoding="utf-8") as f:
                    c = json.load(f)
            except Exception:
                continue
            if c.get("via") == "wechat":
                out.append(c)
        out.sort(key=lambda x: x.get("updated_at", 0), reverse=True)
        return jsonify({"conversations": [{"id": c["id"], "title": c["title"],
                                           "updated_at": c.get("updated_at", 0),
                                           "via": c.get("via", "")} for c in out]})
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    convs = list_conversations(project_dir)
    # via 字段（如 "wechat"）带出去，前端才能在列表里标出"这条是手机微信那边来的"，
    # 否则微信会话混在普通会话里，用户根本认不出自己在手机上让它干了什么。
    return jsonify({"conversations": [{"id": c["id"], "title": c["title"],
                                       "updated_at": c.get("updated_at", 0),
                                       "via": c.get("via", "")} for c in convs]})

@bp.route("/api/conversations/search", methods=["GET"])
def api_search_conv():
    """按关键词做会话全文检索。

    列表接口只返回 id/title/updated_at，而 title 默认是首条消息的前 30 字，
    于是"我记得聊过某个东西但忘了是哪次"就完全找不到——后续对话内容搜不到。
    这里补一个正文检索：标题命中就不必再扫正文（快），否则逐条 messages 找。

    做了两级上限：最多扫 200 个会话、每个会话最多 5 个片段，
    避免会话很多时把请求拖住。
    """
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"results": []})
    q_lower = q.lower()
    max_conv, max_hits, ctx = 200, 5, 60
    results = []
    for c in list_conversations(project_dir)[:max_conv]:
        title = c.get("title") or ""
        title_hit = q_lower in title.lower()
        snippets = []
        if not title_hit:
            for m in (c.get("messages") or []):
                content = m.get("content")
                if not isinstance(content, str):
                    continue
                idx = content.lower().find(q_lower)
                if idx < 0:
                    continue
                start = max(0, idx - ctx)
                end = min(len(content), idx + len(q) + ctx)
                snippets.append(("…" if start > 0 else "")
                                + content[start:end]
                                + ("…" if end < len(content) else ""))
                if len(snippets) >= max_hits:
                    break
        if title_hit or snippets:
            results.append({
                "id": c["id"],
                "title": title,
                "updated_at": c.get("updated_at", 0),
                "title_hit": title_hit,
                "snippets": snippets,
            })
    return jsonify({"results": results})

@bp.route("/api/conversations", methods=["POST"])
def api_new_conv():
    body = request.json or {}
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    conv = new_conversation(project_dir, body.get("message", ""))
    return jsonify({"id": conv["id"], "title": conv["title"]})

@bp.route("/api/conversations/<cid>", methods=["GET"])
def api_get_conv(cid):
    conv = load_conversation(cid)
    if not conv:
        return jsonify({"error": "not found"}), 404
    return jsonify(conv)

@bp.route("/api/conversations/<cid>", methods=["DELETE"])
def api_delete_conv(cid):
    try:
        p = conv_path(cid)
    except ValueError:
        return jsonify({"error": "invalid conversation id"}), 400
    if os.path.isfile(p):
        _trash(p)
    return jsonify({"ok": True})

@bp.route("/api/conversations/<cid>", methods=["PUT"])
def api_update_conv(cid):
    """更新会话：支持重命名（title）与分叉写入（messages）。"""
    try:
        conv_path(cid)
    except ValueError:
        return jsonify({"error": "invalid conversation id"}), 400
    conv = load_conversation(cid)
    if not conv:
        return jsonify({"error": "not found"}), 404
    body = request.json or {}
    changed = False
    if "title" in body:
        t = (body.get("title") or "").strip()
        if t:
            conv["title"] = t[:200]
            changed = True
    if "messages" in body:
        msgs = body.get("messages")
        if isinstance(msgs, list):
            conv["messages"] = msgs
            changed = True
    if not changed:
        return jsonify({"error": "nothing to update"}), 400
    conv["updated_at"] = time.time()
    save_conversation(conv)
    return jsonify({"ok": True, "id": conv["id"], "title": conv["title"]})

@bp.route("/api/conversations/clear", methods=["POST"])
def api_clear_conv():
    body = request.json or {}
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    for c in list_conversations(project_dir):
        _trash(conv_path(c["id"]))
    return jsonify({"ok": True})

@bp.route("/api/conversations/clear_all", methods=["POST"])
def api_clear_all_conv():
    """Delete every conversation file regardless of project_dir (moved to .trash)."""
    deleted = 0
    for fn in os.listdir(S.CONV_DIR):
        if not fn.endswith(".json") or fn.startswith("."):
            continue
        if _trash(os.path.join(S.CONV_DIR, fn)):
            deleted += 1
    return jsonify({"ok": True, "deleted": deleted})

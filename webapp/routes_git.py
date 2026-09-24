"""Git 面板—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("git", __name__)

def _git_project():
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return None
    return project_dir

@bp.route("/api/git/status", methods=["GET"])
def api_git_status():
    project_dir = _git_project()
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.git_status(project_dir))

@bp.route("/api/git/log", methods=["GET"])
def api_git_log():
    project_dir = _git_project()
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    limit = min(int(request.args.get("limit", 30) or 30), 100)
    return jsonify(gitpanel.git_log(project_dir, limit))

@bp.route("/api/git/remotes", methods=["GET"])
def api_git_remotes():
    project_dir = _git_project()
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.git_remotes(project_dir))

@bp.route("/api/git/stage", methods=["POST"])
def api_git_stage():
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    r = gitpanel.git_stage(project_dir, body.get("paths") or [],
                           unstage=bool(body.get("unstage")))
    return jsonify(r)

@bp.route("/api/git/commit", methods=["POST"])
def api_git_commit():
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.git_commit(project_dir, body.get("message") or ""))

@bp.route("/api/git/push", methods=["POST"])
def api_git_push():
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.git_push(project_dir,
                                     remote=body.get("remote") or "origin",
                                     branch=body.get("branch") or None,
                                     set_upstream=bool(body.get("set_upstream"))))

@bp.route("/api/git/pull", methods=["POST"])
def api_git_pull():
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.git_pull(project_dir,
                                     remote=body.get("remote") or "origin",
                                     branch=body.get("branch") or None))

@bp.route("/api/git/diff", methods=["POST"])
def api_git_diff():
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.git_diff(project_dir, body.get("path") or "",
                                     staged=bool(body.get("staged")),
                                     untracked=bool(body.get("untracked"))))

@bp.route("/api/git/ai-message", methods=["POST"])
def api_git_ai_message():
    """AI 根据变更 diff 生成一条 commit message。"""
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    diff_text = gitpanel.collect_diff_for_ai(project_dir)
    if not diff_text.strip():
        return jsonify({"message": "", "error": "没有可生成信息的改动"})
    prompt = gitpanel.build_commit_message_prompt(diff_text)
    try:
        from agent import providers
        # providers.chat 接收的是单个模型槽位（含 base_url/model/api_key）——
        # 必须经 _resolve_active_main 解析出当前生效槽位（与主链路/工作流一致）
        main_cfg, _sel = _resolve_active_main(None)
        parts, errs = [], []
        for ev in providers.chat(main_cfg, [
                {"role": "system", "content": "你是 commit message 生成器，只输出一行 message，绝不输出多余内容。"},
                {"role": "user", "content": prompt}], tools=[], max_tokens=120, temperature=0.3):
            if ev.get("type") == "text":
                parts.append(ev["text"])
            elif ev.get("type") == "error":
                errs.append(ev.get("message") or "")
        msg = "".join(parts).strip().strip('"').splitlines()
        msg = msg[0].strip() if msg else ""
        if not msg:
            return jsonify({"message": "", "error": "模型没有返回内容" + ("：" + "; ".join(errs) if errs else "")})
        return jsonify({"message": msg})
    except Exception as e:  # noqa: BLE001
        return jsonify({"message": "", "error": "生成失败：%s" % e})

@bp.route("/api/git/discard", methods=["POST"])
def api_git_discard():
    """删除按钮：丢弃工作区改动 / 删除未跟踪文件 / 丢弃暂存改动。"""
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.git_discard(project_dir, body.get("path") or "",
                                        untracked=bool(body.get("untracked")),
                                        staged=bool(body.get("staged"))))

@bp.route("/api/git/command", methods=["POST"])
def api_git_command():
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.run_command(project_dir, body.get("cmd") or "",
                                        confirm=bool(body.get("confirm"))))

@bp.route("/api/git/init", methods=["POST"])
def api_git_init():
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.run_git(project_dir, ["init"]))

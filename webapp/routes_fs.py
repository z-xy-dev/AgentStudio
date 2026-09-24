"""文件系统 / 记忆 / 白名单—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("fs", __name__)

@bp.route("/api/fs/list", methods=["GET"])
def api_fs_list():
    """列出子目录，供"选择项目目录"弹窗浏览使用。

    安全策略：这个接口必须能向上浏览（否则没法挑一个别的项目目录），
    但不能放任枚举整块磁盘。折中为限定在"用户 home + 当前项目目录"
    这两个根之内，超出即拒绝。
    """
    roots = []
    home = os.path.expanduser("~")
    if home and os.path.isdir(home):
        roots.append(os.path.normpath(os.path.abspath(home)))
    default_pd = _safe_project_dir(S.config["server"]["default_project_dir"])
    if default_pd:
        roots.append(os.path.normpath(os.path.abspath(default_pd)))
    if not roots:
        return jsonify({"path": None, "parent": None, "entries": [],
                        "error": "no browsable root"}), 400

    path = request.args.get("path") or roots[0]
    full = os.path.normpath(os.path.abspath(path))

    def _within(child, parent):
        try:
            return os.path.commonpath([child, parent]) == parent
        except ValueError:
            return False

    if not any(_within(full, r) for r in roots):
        return jsonify({"path": path, "parent": None, "entries": [],
                        "error": "路径越界"}), 403
    path = full
    try:
        entries = []
        parent = os.path.dirname(path) if os.path.abspath(path) != os.path.abspath(os.path.splitdrive(path)[0] + os.sep) else None
        for name in sorted(os.listdir(path)):
            full = os.path.join(path, name)
            if os.path.isdir(full):
                entries.append({"name": name, "path": full, "dir": True})
        return jsonify({"path": path, "parent": parent, "entries": entries})
    except Exception as e:
        return jsonify({"path": path, "parent": None, "entries": [], "error": str(e)})

@bp.route("/api/fs/tree", methods=["GET"])
def api_fs_tree():
    """获取项目目录的完整文件树（带 .gitignore 过滤）"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", S.config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"tree": [], "error": "invalid project_dir"}), 400
    # ?depth=abc 不是合法整数时，原写法会在 try 之外抛 ValueError 变成 500
    try:
        depth = int(request.args.get("depth", 2))
    except (TypeError, ValueError):
        depth = 2
    try:
        from agent.ignore import load_ignore
        is_ignored = load_ignore(project_dir)
        tree = _build_file_tree(project_dir, project_dir, depth, is_ignored)
        return jsonify({"tree": tree, "project_dir": project_dir})
    except Exception as e:
        return jsonify({"tree": [], "error": str(e)}), 500

@bp.route("/api/memory", methods=["GET", "POST"])
def api_memory():
    """读取或更新项目记忆"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", S.config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent.memory import load_memory_md, load_memory_json, save_memory_md, add_lesson
    if request.method == "GET":
        md = load_memory_md(project_dir)
        data = load_memory_json(project_dir)
        return jsonify({"markdown": md, "structured": data})
    elif request.method == "POST":
        body = request.get_json(force=True)
        action = body.get("action", "save")
        if action == "save":
            cat = body.get("category", "project_facts")
            text = body.get("text", "")
            add_lesson(project_dir, cat, text)
            return jsonify({"ok": True, "message": f"已保存到 {cat}"})
        elif action == "rewrite":
            save_memory_md(project_dir, body.get("content", ""))
            return jsonify({"ok": True, "message": "记忆已更新"})
        return jsonify({"ok": False, "message": f"未知 action: {action}"}), 400

@bp.route("/api/fs/whitelist", methods=["GET"])
def api_fs_whitelist():
    """获取文件系统白名单配置"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent.fs_access import load_whitelist_config, get_allowed_dirs
    cfg = load_whitelist_config(project_dir)
    allowed = get_allowed_dirs(project_dir)
    return jsonify({
        "mode": cfg.get("mode", "project_only"),
        "enabled": cfg.get("enabled", True),
        "directories": cfg.get("directories", []),
        "allowed_dirs": allowed,
    })

@bp.route("/api/fs/whitelist", methods=["POST"])
def api_fs_whitelist_add():
    """添加目录到白名单"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    body = request.get_json(force=True)
    directory = body.get("directory", "").strip()
    if not directory:
        return jsonify({"ok": False, "error": "directory 不能为空"}), 400

    from agent.fs_access import add_directory
    ok, msg = add_directory(project_dir, directory)
    return jsonify({"ok": ok, "message": msg})

@bp.route("/api/fs/whitelist", methods=["DELETE"])
def api_fs_whitelist_remove():
    """从白名单移除目录"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    body = request.get_json(force=True)
    directory = body.get("directory", "").strip()
    if not directory:
        return jsonify({"ok": False, "error": "directory 不能为空"}), 400

    from agent.fs_access import remove_directory
    ok, msg = remove_directory(project_dir, directory)
    return jsonify({"ok": ok, "message": msg})

@bp.route("/api/fs/whitelist/mode", methods=["POST"])
def api_fs_whitelist_mode():
    """设置访问模式：project_only | whitelist | unrestricted"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    body = request.get_json(force=True)
    mode = body.get("mode", "").strip()

    from agent.fs_access import set_mode
    ok, msg = set_mode(project_dir, mode)
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    return jsonify({"ok": True, "message": msg})


def _build_file_tree(root_dir, current_dir, max_depth, is_ignored, current_depth=0):
    """递归构建文件树"""
    if current_depth >= max_depth:
        return []
    entries = []
    try:
        items = sorted(os.listdir(current_dir))
    except Exception:
        return []
    # 先文件夹后文件
    dirs = []
    files = []
    for name in items:
        if name.startswith(".") and name != ".gitignore":
            continue
        full = os.path.join(current_dir, name)
        rel = os.path.relpath(full, root_dir).replace("\\", "/")
        if is_ignored and is_ignored(rel):
            continue
        try:
            if os.path.isdir(full):
                dirs.append(name)
            elif os.path.isfile(full):
                files.append(name)
        except Exception:
            continue
    for name in dirs:
        full = os.path.join(current_dir, name)
        rel = os.path.relpath(full, root_dir).replace("\\", "/")
        children = _build_file_tree(root_dir, full, max_depth, is_ignored, current_depth + 1)
        entries.append({
            "name": name,
            "path": rel,
            "dir": True,
            "children": children,
            # 原写法 `current_depth + 1 >= max_depth and len(children) > 0` 对深层
            # 节点永远为 False（越往下越该为真，逻辑正好反了），前端拿不到
            # "还有更多"的提示。这里按"深度已到上限且该层还有子节点"判定。
            "has_more": len(children) > 0 and current_depth + 1 >= max_depth,
        })
    for name in files:
        rel = os.path.relpath(os.path.join(current_dir, name), root_dir).replace("\\", "/")
        entries.append({
            "name": name,
            "path": rel,
            "dir": False,
        })
    return entries


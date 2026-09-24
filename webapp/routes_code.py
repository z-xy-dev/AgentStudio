"""代码检索 / Lint / 文件读写—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("code", __name__)

@bp.route("/api/codebase/search", methods=["POST"])
def api_codebase_search():
    """Search the codebase using TF-IDF semantic search."""
    body = request.json or {}
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    query = body.get("query", "").strip()
    top_k = int(body.get("top_k", 10))
    if not query:
        return jsonify({"error": "query required"}), 400
    try:
        from agent.codeindex import search_codebase, get_stats
        import agent.embeddings as _emb
        results = search_codebase(project_dir, query, top_k=top_k, config=S.config)
        stats = get_stats(project_dir, config=S.config)
        resp = {"results": results, "stats": stats}
        # embedding 预算提醒（旁路）：检索面板触发向量重建时也可能跨阈值，
        # 走这条路径的任务不经过 agent 循环，提醒随响应带给前端展示。
        try:
            _alert = _emb.pop_pending_alert()
            if _alert:
                resp["embedding_alert"] = _alert
        except Exception:
            pass
        return jsonify(resp)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/embedding/usage", methods=["GET"])
def api_embedding_usage():
    """embedding 用量台账（本地账：远端余额查不到，见 embedding_ledger）。"""
    try:
        from agent import embedding_ledger
        return jsonify(embedding_ledger.get_stats(S.config))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/embedding/usage/reset", methods=["POST"])
def api_embedding_usage_reset():
    """清空当月 embedding 用量并重新武装预算提醒。"""
    try:
        from agent import embedding_ledger
        embedding_ledger.reset()
        return jsonify({"ok": True, "stats": embedding_ledger.get_stats(S.config)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@bp.route("/api/codebase/stats", methods=["GET"])
def api_codebase_stats():
    """Get codebase index statistics."""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", S.config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    try:
        from agent.codeindex import get_stats
        return jsonify(get_stats(project_dir, config=S.config))
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@bp.route("/api/files/search", methods=["GET"])
def api_files_search():
    """Search files for @-mention autocomplete. Returns matching file paths."""
    q = (request.args.get("q") or "").strip().lower()
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", S.config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"results": [], "error": "invalid project_dir"}), 400
    if not q or len(q) < 1:
        return jsonify({"results": []})
    try:
        from agent.ignore import load_ignore
        is_ignored = load_ignore(project_dir)
        results = []
        for root, dirs, fnames in os.walk(project_dir):
            rel_root = os.path.relpath(root, project_dir).replace("\\", "/")
            if rel_root != "." and is_ignored(rel_root):
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if not is_ignored(
                os.path.relpath(os.path.join(root, d), project_dir).replace("\\", "/"))]
            for fn in fnames:
                rel = os.path.relpath(os.path.join(root, fn), project_dir).replace("\\", "/")
                if is_ignored(rel):
                    continue
                if q in rel.lower():
                    results.append({"path": rel, "name": fn, "dir": os.path.dirname(rel)})
                    if len(results) >= 20:
                        return jsonify({"results": results})
        return jsonify({"results": results})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@bp.route("/api/lint", methods=["POST"])
def api_lint():
    """Lint a file and return errors. Supports Python and JS/TS."""
    body = request.json or {}
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    rel_path = body.get("path", "")
    if not rel_path:
        return jsonify({"error": "path required"}), 400
    # 原先直接 join 且不做越界校验，../../ 可以 lint 到项目外任意文件
    fp, perr = _resolve_in_project(rel_path, project_dir)
    if perr:
        return jsonify({"error": perr}), 403
    if not os.path.isfile(fp):
        return jsonify({"error": "file not found"}), 404
    import subprocess
    ext = os.path.splitext(fp)[1].lower()
    errors = []
    if ext == '.py':
        try:
            r = subprocess.run([sys.executable, "-m", "py_compile", fp],
                              capture_output=True, text=True, timeout=10,
                              encoding="utf-8", errors="replace")
            if r.returncode != 0:
                for line in r.stderr.split('\n'):
                    if 'Error' in line or 'error' in line:
                        errors.append({"line": 0, "message": line.strip(), "severity": "error"})
        except Exception as e:
            errors.append({"line": 0, "message": str(e), "severity": "error"})
    elif ext in ('.js', '.ts', '.tsx', '.jsx', '.mjs'):
        try:
            r = subprocess.run(["node", "--check", fp],
                              capture_output=True, text=True, timeout=10,
                              encoding="utf-8", errors="replace")
            if r.returncode != 0 and r.stderr:
                errors.append({"line": 0, "message": r.stderr.strip()[:500], "severity": "error"})
        except Exception:
            pass
    elif ext == '.json':
        try:
            with open(fp, 'r', encoding='utf-8') as f:
                json.load(f)
        except json.JSONDecodeError as e:
            errors.append({"line": e.lineno, "message": str(e), "severity": "error"})
    return jsonify({"path": rel_path, "errors": errors, "ok": len(errors) == 0})


@bp.route("/api/file/read", methods=["GET"])
def api_file_read():
    """读取文件内容（供右侧面板预览）"""
    path = request.args.get("path", "")
    # 安全校验 project_dir，防止路径穿越。
    # 未显式传入时回退到默认项目目录——原先 fallback 成 None 会退化成
    # “不校验”，导致 ?path=<用户主目录>/.ssh/id_rsa 这类任意文件读取。
    project_dir = _safe_project_dir(
        request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    if not path:
        return jsonify({"error": "path required"}), 400
    full, perr = _resolve_in_project(path, project_dir)
    if perr:
        return jsonify({"error": perr}), 403
    try:
        if not os.path.isfile(full):
            return jsonify({"error": "文件不存在"}), 404
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        if len(content) > 20000:
            content = content[:20000] + "\n... (内容过长已截断)"
        return jsonify({"content": content, "path": full})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@bp.route("/api/file/write", methods=["POST"])
def api_file_write():
    """把内容写入文件（供前端代码块『应用到文件』使用）。

    安全策略与 /api/file/read 保持一致：
      - 路径必须落在 project_dir 内（绝对路径 / .. 穿越一律拒绝）
      - 未传 project_dir 时回退到默认项目目录；原先 fallback 成 None
        会退化成"不校验"，等于开放的任意文件写入接口
    """
    data = request.get_json(silent=True) or {}
    path = data.get("path", "")
    content = data.get("content", "")
    create = bool(data.get("create", True))
    project_dir = _safe_project_dir(
        data.get("project_dir") or request.args.get("project_dir")
        or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    if not path:
        return jsonify({"ok": False, "error": "path required"}), 400

    full, perr = _resolve_in_project(path, project_dir)
    if perr:
        return jsonify({"ok": False, "error": perr}), 403

    try:
        if not os.path.isfile(full) and not create:
            return jsonify({"ok": False, "error": "文件不存在"}), 404
        parent = os.path.dirname(full)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        # 换行符统一为 \n，避免 Windows 上写入 CRLF 造成 diff 噪声
        if isinstance(content, str):
            content = content.replace("\r\n", "\n")
        with open(full, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        return jsonify({"ok": True, "path": full, "bytes": len(content)})
    except OSError as e:
        # Windows 上文件被占用时不要 500，给前端可读提示
        return jsonify({"ok": False, "error": f"写入失败（文件可能被占用）：{e}"}), 200
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

# ============== Checkpoint API ==============

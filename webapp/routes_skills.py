"""技能 / 斜杠命令 / 规则—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("skills", __name__)

@bp.route("/api/skills", methods=["GET"])
def api_skills_list():
    """列出项目中所有可用的技能"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent.context import load_available_skills
    skills = load_available_skills(project_dir)
    result = []
    for sid, skill in skills.items():
        result.append({
            "id": skill["id"],
            "name": skill["name"],
            "description": skill["description"],
            "triggers": skill["triggers"],
            "source": skill.get("source", "project"),
        })
    result.sort(key=lambda x: x["id"])
    return jsonify({"skills": result})

@bp.route("/api/skills/<skill_id>", methods=["GET"])
def api_skills_get(skill_id):
    """获取单个技能的完整内容"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent.context import load_available_skills
    skills = load_available_skills(project_dir)
    skill = skills.get(skill_id)
    if not skill:
        return jsonify({"error": "技能不存在"}), 404
    return jsonify({
        "id": skill["id"],
        "name": skill["name"],
        "description": skill["description"],
        "triggers": skill["triggers"],
        "content": skill["content"],
        "source": skill.get("source", "project"),
    })

@bp.route("/api/skills", methods=["POST"])
def api_skills_create():
    """创建新技能"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    body = request.get_json(force=True)
    skill_id = body.get("id", "").strip().lower()
    name = body.get("name", "").strip()
    description = body.get("description", "").strip()
    triggers = body.get("triggers", []) or []
    content = body.get("content", "").strip()

    if not skill_id:
        return jsonify({"ok": False, "error": "技能 ID 不能为空"}), 400
    if not content:
        return jsonify({"ok": False, "error": "技能内容不能为空"}), 400
    # Security: no path traversal
    if ".." in skill_id or "/" in skill_id or "\\" in skill_id:
        return jsonify({"ok": False, "error": "非法的技能 ID"}), 400

    import re as _re_skill
    if not _re_skill.match(r'^[a-z][a-z0-9_-]*$', skill_id):
        return jsonify({"ok": False, "error": "技能 ID 只能包含小写字母、数字、连字符和下划线"}), 400

    skills_dir = os.path.join(project_dir, ".agentstudio", "skills", skill_id)
    os.makedirs(skills_dir, exist_ok=True)

    # Build SKILL.md with frontmatter
    skill_md_path = os.path.join(skills_dir, "SKILL.md")
    trigger_str = ", ".join(triggers) if triggers else ""
    frontmatter = f"---\nname: {name or skill_id}\ndescription: {description}\ntriggers: {trigger_str}\n---\n\n"
    with open(skill_md_path, "w", encoding="utf-8") as f:
        f.write(frontmatter + content + "\n")

    return jsonify({"ok": True, "id": skill_id, "message": "技能已创建"})

@bp.route("/api/skills/<skill_id>", methods=["DELETE"])
def api_skills_delete(skill_id):
    """删除技能"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    if ".." in skill_id or "/" in skill_id or "\\" in skill_id:
        return jsonify({"ok": False, "error": "非法的技能 ID"}), 400

    import shutil
    # 只有「项目级」技能能在这里删。内置/用户级不是本项目的资产，指向别处，删了会影响所有项目。
    from agent.context import load_available_skills
    _info = load_available_skills(project_dir).get(skill_id)
    if _info and _info.get("source") != "project":
        _label = "内置技能（随产品发布）" if _info.get("source") == "builtin" else "用户级技能（跨项目共用）"
        return jsonify({"ok": False,
                        "error": "%s不能在这里删除。它位于：%s" % (_label, _info.get("path"))}), 400
    skill_dir = os.path.join(project_dir, ".agentstudio", "skills", skill_id)
    if not os.path.isdir(skill_dir):
        return jsonify({"ok": False, "error": "技能不存在"}), 404
    try:
        shutil.rmtree(skill_dir)
        return jsonify({"ok": True, "message": "技能已删除"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@bp.route("/api/slash-commands", methods=["GET", "POST", "DELETE"])
def api_slash_commands():
    """管理自定义 Slash 命令（.agentstudio/slash_commands.json）"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    config_dir = os.path.join(project_dir, ".agentstudio")
    config_file = os.path.join(config_dir, "slash_commands.json")

    def _load():
        if not os.path.isfile(config_file):
            return {}
        try:
            with open(config_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save(data):
        os.makedirs(config_dir, exist_ok=True)
        with open(config_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    if request.method == "GET":
        data = _load()
        commands = []
        for name, value in data.items():
            if not name.startswith("/"):
                name = "/" + name
            if isinstance(value, str):
                commands.append({"name": name, "prompt": value, "description": ""})
            elif isinstance(value, dict):
                commands.append({
                    "name": name,
                    "prompt": value.get("prompt", ""),
                    "description": value.get("description", ""),
                })
        commands.sort(key=lambda x: x["name"])
        return jsonify({"commands": commands})

    elif request.method == "POST":
        body = request.get_json(force=True)
        name = body.get("name", "").strip()
        prompt = body.get("prompt", "")
        description = body.get("description", "")
        if not name:
            return jsonify({"ok": False, "error": "命令名不能为空"}), 400
        if not name.startswith("/"):
            name = "/" + name
        if " " in name or "　" in name:
            return jsonify({"ok": False, "error": "命令名不能包含空格"}), 400
        if len(name) > 32:
            return jsonify({"ok": False, "error": "命令名不能超过 32 个字符"}), 400
        if not prompt.strip():
            return jsonify({"ok": False, "error": "提示词不能为空"}), 400
        try:
            data = _load()
            data[name] = {"prompt": prompt, "description": description}
            _save(data)
            return jsonify({"ok": True, "name": name})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    elif request.method == "DELETE":
        body = request.get_json(force=True) or {}
        name = body.get("name", "").strip()
        if not name:
            return jsonify({"ok": False, "error": "命令名不能为空"}), 400
        if not name.startswith("/"):
            name = "/" + name
        data = _load()
        if name not in data:
            return jsonify({"ok": False, "error": "命令不存在"}), 404
        try:
            del data[name]
            _save(data)
            return jsonify({"ok": True, "message": "已删除"})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

@bp.route("/api/rules", methods=["GET", "POST", "DELETE"])
def api_rules():
    """读取/创建/更新/删除项目规则文件（.agentstudio/rules/*.md）"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", S.config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    rules_dir = os.path.join(project_dir, ".agentstudio", "rules")

    if request.method == "GET":
        # 列出所有规则文件及其内容
        if not os.path.isdir(rules_dir):
            return jsonify({"rules": []})
        rules = []
        try:
            for fname in sorted(os.listdir(rules_dir)):
                if not fname.lower().endswith(".md") or fname.startswith("."):
                    continue
                fp = os.path.join(rules_dir, fname)
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read()
                    rules.append({
                        "name": fname,
                        "content": content,
                        "size": len(content),
                        "mtime": os.path.getmtime(fp),
                    })
                except Exception:
                    continue
        except Exception as e:
            return jsonify({"error": str(e)}), 500
        return jsonify({"rules": rules})

    elif request.method == "POST":
        # 创建或更新规则文件
        body = request.get_json(force=True)
        name = body.get("name", "").strip()
        content = body.get("content", "")
        if not name:
            return jsonify({"ok": False, "error": "文件名不能为空"}), 400
        if not name.lower().endswith(".md"):
            name += ".md"
        # 安全检查：防止路径穿越
        if ".." in name or "/" in name or "\\" in name:
            return jsonify({"ok": False, "error": "非法文件名"}), 400
        try:
            os.makedirs(rules_dir, exist_ok=True)
            fp = os.path.join(rules_dir, name)
            with open(fp, "w", encoding="utf-8") as f:
                f.write(content)
            is_new = not os.path.exists(fp) if False else os.path.getsize(fp) > 0
            return jsonify({"ok": True, "name": name, "message": "已保存"})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    elif request.method == "DELETE":
        # 删除规则文件
        body = request.get_json(force=True) or {}
        name = body.get("name", "").strip()
        if not name:
            return jsonify({"ok": False, "error": "文件名不能为空"}), 400
        if ".." in name or "/" in name or "\\" in name:
            return jsonify({"ok": False, "error": "非法文件名"}), 400
        fp = os.path.join(rules_dir, name)
        if not os.path.isfile(fp):
            return jsonify({"ok": False, "error": "文件不存在"}), 404
        try:
            os.remove(fp)
            return jsonify({"ok": True, "message": "已删除"})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

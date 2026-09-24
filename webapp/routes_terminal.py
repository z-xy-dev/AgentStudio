"""终端—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("terminal", __name__)

@bp.route("/api/terminal/run", methods=["POST"])
def api_terminal_run():
    """Run a shell command from user input and return output."""
    try:
        body = request.json or {}
        command = (body.get("command") or "").strip()
        # 安全校验 project_dir，防止路径穿越
        project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
        if not project_dir:
            return jsonify({"error": "invalid project_dir"}), 400
        if not command:
            return jsonify({"error": "command required"}), 400
        if not project_dir:
            return jsonify({"error": "project_dir required"}), 400

        # Security: check whitelist for cwd
        from agent.fs_access import is_path_allowed
        if not is_path_allowed(project_dir, project_dir):
            return jsonify({"error": "Permission denied"}), 403

        import subprocess
        import os
        # Windows 下用 PowerShell 执行以支持更多命令
        if os.name == 'nt':
            proc = subprocess.run(
                ['powershell', '-NoProfile', '-Command', command],
                cwd=project_dir,
                capture_output=True,
                timeout=15,
            )
        else:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=project_dir,
                capture_output=True,
                timeout=15,
            )
        from agent.tools import _smart_decode
        output = _smart_decode(proc.stdout) + _smart_decode(proc.stderr)
        return jsonify({
            "output": output.strip(),
            "returncode": proc.returncode,
            "error": None if proc.returncode == 0 else "Exit code " + str(proc.returncode)
        })
    except Exception as e:
        # 必须显式判超时：subprocess.TimeoutExpired 只在文件顶部
        # `import subprocess` 时才可用。这里 subprocess 是函数内 import 的，
        # 原来的 except 子句在求值时就会抛 UnboundLocalError/NameError，
        # 反而把超时变成 500 且丢失真实原因。
        if type(e).__name__ == "TimeoutExpired":
            return jsonify({"error": "Command timed out (15s limit)"}), 408
        return jsonify({"error": str(e)}), 500

@bp.route("/api/terminal/generate-command", methods=["POST"])
def api_terminal_generate_command():
    """根据自然语言描述生成终端命令"""
    body = request.json or {}
    prompt = body.get("prompt", "").strip()
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(body.get("project_dir") or S.config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    shell_type = body.get("shell", "bash")
    os_type = body.get("os", "auto")

    if not prompt:
        return jsonify({"error": "prompt required"}), 400

    try:
        from agent import providers

        if os_type == "auto":
            import platform
            system = platform.system()
            if system == "Windows":
                os_type = "windows"
                shell_type = "powershell" if shell_type == "bash" else shell_type
            elif system == "Darwin":
                os_type = "macos"
            else:
                os_type = "linux"

        sys_prompt = (
            f"You are a terminal command generator. Generate the appropriate terminal command "
            f"for the user's natural language request.\n"
            f"Operating System: {os_type}\n"
            f"Shell: {shell_type}\n\n"
            f"Rules:\n"
            f"1. Output ONLY the command itself, no explanation, no markdown code blocks.\n"
            f"2. The command must be correct, safe, and compatible with the given OS and shell.\n"
            f"3. Use common, widely available commands and standard flags.\n"
            f"4. For destructive operations (deleting files, overwriting data), add a comment with # WARNING: ... at the end.\n"
            f"5. If the request is ambiguous, provide the most common/useful interpretation.\n"
            f"6. Do not wrap the command in quotes or code fences."
        )

        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": prompt},
        ]

        parts = []
        model_id = body.get("model_id")
        model_cfg = None
        if model_id:
            for m in S.config.get("models", []):
                if m.get("id") == model_id and m.get("enabled", True):
                    model_cfg = m
                    break
        if not model_cfg:
            model_cfg = S.config.get("main") or {}

        for ev in providers.chat(model_cfg, messages, max_tokens=200, temperature=0.1):
            if ev.get("type") == "text":
                parts.append(ev["text"])
            elif ev.get("type") == "error":
                return jsonify({"error": ev["message"]}), 500

        command = "".join(parts).strip()
        command = command.strip("`")
        import re as _re
        command = _re.sub(r'^(\$|>|PS\s+[^>]+>)\s*', '', command)
        command = command.strip()

        return jsonify({
            "command": command,
            "os": os_type,
            "shell": shell_type,
            "prompt": prompt
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500

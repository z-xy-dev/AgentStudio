"""自动化任务（含调度线程启动）—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("automation", __name__)

from agent import automation_store as _astore
AUTOMATION_STATE = _astore.StateStore(os.path.join(S.DATA_DIR, "automation_state.json"))
AUTOMATION_HISTORY = _astore.HistoryStore(os.path.join(S.DATA_DIR, "automation_history.json"))

def _spawn_automation(autom):
    """Run a single automation as a background agent task (own conversation, notifies on done)."""
    t0 = time.time()
    try:
        aid = autom.get("id") or autom.get("name")
        if not aid:
            return
        if (autom.get("kind") or "ai") == "cmd":
            threading.Thread(target=_run_cmd_task, args=(autom,), daemon=True).start()
            _log(f"[automation] spawned cmd: {aid}")
            return
        prompt = (autom.get("prompt") or "").strip()
        if not prompt:
            return
        project_dir = _safe_project_dir(autom.get("project_dir") or S.config["server"]["default_project_dir"])
        if not project_dir:
            project_dir = _safe_project_dir(S.config["server"]["default_project_dir"])
        conv = new_conversation(project_dir, prompt[:40])
        new_user = {"content": prompt, "images": []}
        history = []
        runtime = copy.deepcopy(S.config)
        models = S.config.get("models") or []
        mid = autom.get("model_id") or S.config.get("active_model_id")
        sel = next((m for m in models if m.get("id") == mid), None) or (models[0] if models else None)
        if sel:
            runtime["main"] = {k: sel.get(k) for k in _MAIN_CFG_KEYS if k in sel}
            runtime["main"]["_fallback_cfgs"] = _build_fallback_cfgs(models, sel)
        allow_write = bool((S.config.get("background") or {}).get("allow_write", False))

        def bemit(ev):
            if ev.get("type") == "usage":
                try:
                    u = ev.get("usage") or {}
                    usage_store.record(ev.get("model_id") or "main", u.get("prompt_tokens", 0),
                                       u.get("completion_tokens", 0), u.get("total_tokens", 0),
                                       u.get("prompt_cache_hit_tokens", 0))
                except Exception:
                    pass

        def bperm(name, args):
            return name in READONLY_TOOLS or allow_write

        def bplan(pd):
            return True

        def babort():
            return False

        def run():
            try:
                # 微信通道**不支持插话**（inject_poll 不传）：消息来自手机 IM，
                # 没有"当前正在看的这一轮"的概念，也无处渲染插话气泡。不是漏改。
                produced = agent_loop.run_agent(new_user, history, project_dir, runtime, bemit,
                                                bperm, babort, conv_id=conv["id"], plan_callback=bplan,
                                                balance_watch=balance_watch)
            except Exception as e:
                try:
                    friendly = agent_loop._friendly_error(e)
                except Exception:
                    friendly = str(e)
                produced = [{"role": "user", "content": new_user.get("content", ""), "timestamp": time.time()}]
                notify_all({"type": "notice", "text": f"⚠️ 自动化「{autom.get('name', '')}」失败：{friendly}"})
                AUTOMATION_HISTORY.append(aid, False, friendly, time.time() - t0)
            _now = time.time()
            tm = (sel or {}).get("id") or "main"
            for m in produced:
                if m.get("role") == "assistant":
                    m["model_id"] = tm
                if "timestamp" not in m:
                    m["timestamp"] = _now
            conv["messages"] = history + produced
            conv["last_model_id"] = tm
            conv["updated_at"] = time.time()
            save_conversation(conv)
            summary = ""
            for m in reversed(produced):
                if m.get("role") == "assistant":
                    summary = (m.get("content") or "")[:140]
                    break
            notify_all({"type": "background_done", "task_id": aid, "conversation_id": conv["id"],
                        "summary": summary, "allow_write": allow_write, "label": autom.get("name", "")})
            AUTOMATION_HISTORY.append(aid, True, summary or "（无输出）", time.time() - t0)

        threading.Thread(target=run, daemon=True).start()
        _log(f"[automation] spawned: {aid}")
    except Exception as e:
        _log(f"[automation] spawn error: {e}")

def automation_scheduler():
    """Periodically fire due automations. Reads config live so edits apply without restart."""
    while True:
        try:
            time.sleep(30)
            for autom in (S.config.get("automations") or []):
                if not autom.get("enabled", True):
                    continue
                aid = autom.get("id") or autom.get("name")
                if not aid:
                    continue
                if _astore.is_due(autom, AUTOMATION_STATE.get(aid)):
                    _spawn_automation(autom)
                    AUTOMATION_STATE.set(aid, time.time())
        except Exception:
            pass

def _run_cmd_task(autom):
    """命令类定时任务：本地子进程跑命令，输出进历史，完成发通知。"""
    aid = autom.get("id") or autom.get("name") or "cmd"
    cmd = (autom.get("command") or "").strip()
    t0 = time.time()
    project_dir = _safe_project_dir(autom.get("project_dir") or S.config["server"]["default_project_dir"]) or os.getcwd()
    try:
        timeout = min(max(float(autom.get("timeout_seconds") or 300), 5), 3600)
    except (TypeError, ValueError):
        timeout = 300
    ok, text = False, ""
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, timeout=timeout,
                           cwd=project_dir, text=True, encoding="utf-8", errors="replace")
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        ok = (r.returncode == 0)
        text = ("exit %s\n%s" % (r.returncode, out)) if out else ("exit %s" % r.returncode)
    except subprocess.TimeoutExpired:
        text = "超时（超过 %s 秒）被终止" % int(timeout)
    except Exception as e:
        text = str(e)
    AUTOMATION_HISTORY.append(aid, ok, text, time.time() - t0)
    snippet = text[:120].replace("\n", " ")
    notify_all({"type": "notice",
                "text": (("✅ 定时任务「%s」完成：%s" if ok else "⚠️ 定时任务「%s」失败：%s")
                         % (autom.get("name", ""), snippet))})

# ---- 定时任务管理 API（⚡ 任务面板的"定时任务"区用） ----
def _find_autom(merged, aid):
    for a in (merged.get("automations") or []):
        if (a.get("id") or a.get("name")) == aid:
            return a
    return None

@bp.route("/api/automations", methods=["GET"])
def api_automations_list():
    items = []
    for a in (S.config.get("automations") or []):
        aid = a.get("id") or a.get("name") or ""
        items.append({
            "id": aid, "name": a.get("name", ""), "kind": a.get("kind") or "ai",
            "prompt": a.get("prompt", ""), "command": a.get("command", ""),
            "every_minutes": a.get("every_minutes"), "daily_at": a.get("daily_at"),
            "model_id": a.get("model_id"), "enabled": bool(a.get("enabled", True)),
            "last_run": AUTOMATION_STATE.get(aid) or None,
            "schedule_desc": _astore.schedule_desc(a),
        })
    return jsonify({"automations": items})

@bp.route("/api/automations", methods=["POST"])
def api_automations_save():

    body = request.json or {}
    autom = {
        "id": (body.get("id") or "").strip(),
        "name": (body.get("name") or "").strip(),
        "kind": body.get("kind") or "ai",
        "prompt": (body.get("prompt") or "").strip(),
        "command": (body.get("command") or "").strip(),
        "every_minutes": body.get("every_minutes") or None,
        "daily_at": (str(body.get("daily_at") or "").strip() or None),
        "model_id": (body.get("model_id") or "").strip() or None,
        "enabled": bool(body.get("enabled", True)),
    }
    if not autom["id"]:
        autom["id"] = "auto-" + time.strftime("%Y%m%d%H%M%S")
    err = _astore.validate(autom)
    if err:
        return jsonify({"error": err}), 400
    merged = load_config()
    existed = _find_autom(merged, autom["id"])
    lst = [a for a in (merged.get("automations") or []) if (a.get("id") or a.get("name")) != autom["id"]]
    lst.append(autom)
    merged["automations"] = lst
    S.config = merged
    save_config(S.config)
    if not existed:
        # 新建即视为"计划起点"：interval 等 N 分钟再跑，daily 从明天（或今天未到点）起跑
        AUTOMATION_STATE.set(autom["id"], time.time())
    return jsonify({"ok": True, "id": autom["id"]})

@bp.route("/api/automations/history", methods=["GET"])
def api_automations_history():
    return jsonify({"history": AUTOMATION_HISTORY.data})

@bp.route("/api/automations/<aid>/toggle", methods=["POST"])
def api_automations_toggle(aid):

    merged = load_config()
    a = _find_autom(merged, aid)
    if not a:
        return jsonify({"error": "任务不存在"}), 404
    a["enabled"] = not bool(a.get("enabled", True))
    merged.setdefault("automations", [])
    S.config = merged
    save_config(S.config)
    return jsonify({"ok": True, "enabled": a["enabled"]})

@bp.route("/api/automations/<aid>/run", methods=["POST"])
def api_automations_run(aid):
    a = _find_autom(S.config, aid) or _find_autom(load_config(), aid)
    if not a:
        return jsonify({"error": "任务不存在"}), 404
    _spawn_automation(a)
    AUTOMATION_STATE.set(aid, time.time())
    return jsonify({"ok": True})

@bp.route("/api/automations/<aid>", methods=["DELETE"])
def api_automations_delete(aid):

    merged = load_config()
    before = len(merged.get("automations") or [])
    lst = [a for a in (merged.get("automations") or []) if (a.get("id") or a.get("name")) != aid]
    if len(lst) == before:
        return jsonify({"error": "任务不存在"}), 404
    merged["automations"] = lst
    S.config = merged
    save_config(S.config)
    AUTOMATION_STATE.pop(aid)
    AUTOMATION_HISTORY.pop(aid)
    return jsonify({"ok": True})


_SCHED_STARTED = False
if not _SCHED_STARTED:
    _SCHED_STARTED = True
    threading.Thread(target=automation_scheduler, daemon=True).start()

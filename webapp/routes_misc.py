"""版本 / 预览探测—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("misc", __name__)

# 预览通道预检缓存（同一地址 60 秒内不重复打外网；最多留 200 条防膨胀）
_PREVIEW_PROBE_CACHE = {}
_PREVIEW_PROBE_TTL = 60

# 前端版本号缓存（前端自检"是不是旧页面"用，10 秒内不重复读文件）
_APP_VER_CACHE = {"ver": "", "ts": 0.0}

@bp.route("/api/version", methods=["GET"])
def api_version():
    """服务端当前的前端版本号（从 static/js/app.bootstrap.js 里读 APP_VER）。

    用途：前端拿它跟自己比对，不一致就提示"页面是旧的，点此刷新"。
    起因是"刷新了没用"这类问题——页面被浏览器缓存住时，用户根本看不出来
    自己跑的是旧代码，只会觉得"改了没生效"。

    APP_VER 在 2026-09-18 的拆分后只存在于 app.bootstrap.js（原 app.js 已拆成
    11 个模块化 classic script）；这里读取时优先 bootstrap，回退到 app.js.bak。
    """
    try:
        now = time.time()
        cached = _APP_VER_CACHE.get("ver")
        if cached and now - _APP_VER_CACHE.get("ts", 0) < 10:
            return jsonify({"ok": True, "ver": cached})
        candidates = [
            os.path.join(BASE_DIR, "static", "js", "app.bootstrap.js"),
            os.path.join(BASE_DIR, "static", "js", "app.js"),
            os.path.join(BASE_DIR, "static", "js", "app.js.bak"),
        ]
        src = None
        for path in candidates:
            if os.path.exists(path):
                with open(path, encoding="utf-8", errors="replace") as f:
                    src = f.read()
                break
        if not src:
            return jsonify({"ok": False, "ver": "", "msg": "frontend source not found"})
        m = re.search(r"const\s+APP_VER\s*=\s*'([^']+)'", src)
        ver = m.group(1) if m else ""
        _APP_VER_CACHE["ver"] = ver
        _APP_VER_CACHE["ts"] = now
        return jsonify({"ok": True, "ver": ver})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@bp.route("/api/preview/probe", methods=["GET"])
def api_preview_probe():
    """预览通道预检：判断一个地址能否走 iframe 直出；不能则提示用「在浏览器打开」。

    本地地址（localhost / 内网）一律 iframe（原生渲染 60fps，不卡）；
    外站先探一次响应头，被 X-Frame-Options / CSP frame-ancestors 拒绝的
    标记为 browser（前端提示用「在浏览器打开」按钮，内置浏览器已移除）。
    """
    import time as _t
    import socket as _sock
    import requests as _rq
    from agent.preview_route import (is_local_url, origin_of, host_of,
                                     port_of, decide_preview_mode,
                                     FALLBACK_TEXT)

    url = (request.args.get("url") or "").strip()
    if not url:
        return jsonify({"ok": False, "error": "缺少 url"}), 400
    if not url.lower().startswith(("http://", "https://")):
        url = "http://" + url

    # 我们的 origin（CSP frame-ancestors 匹配要用）
    our_origin = (request.scheme or "http") + "://" + (request.host or "127.0.0.1:8999")

    global _PREVIEW_PROBE_CACHE
    now = _t.time()
    cached = _PREVIEW_PROBE_CACHE.get(url)
    if cached and now - cached.get("ts", 0) < _PREVIEW_PROBE_TTL:
        out = dict(cached)
        out["cached"] = True
        return jsonify(out)

    local = is_local_url(url)
    res = {"ok": True, "url": url, "local": local, "cached": False}

    if local:
        # 顺带探一下端口通不通，前端可以提示"服务还没起"
        alive = False
        try:
            with _sock.create_connection((host_of(url), port_of(url)), timeout=0.5):
                alive = True
        except Exception:
            alive = False
        res.update({"mode": "iframe", "reason": "local", "alive": alive})
    else:
        headers = None
        reachable = False
        try:
            r = _rq.get(url, stream=True, timeout=6, allow_redirects=True, headers={
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/126.0 Safari/537.36 AgentStudio/1.0"),
                "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            })
            try:
                headers = {k.lower(): v for k, v in r.headers.items()}
                res["status"] = r.status_code
                reachable = True
            finally:
                try:
                    r.close()
                except Exception:
                    pass
        except Exception as e:
            res["probe_error"] = str(e)[:200]

        mode, reason = decide_preview_mode(url, headers, our_origin, reachable)
        res.update({"mode": mode, "reason": reason, "reachable": reachable})
        if mode == "browser":
            res["message"] = FALLBACK_TEXT.get(reason, "该站点可能拒绝在预览中嵌入，请用「在浏览器打开」按钮")

    res["ts"] = now
    if len(_PREVIEW_PROBE_CACHE) > 200:
        _PREVIEW_PROBE_CACHE.clear()
    _PREVIEW_PROBE_CACHE[url] = res
    return jsonify(res)


@bp.route("/api/shutdown", methods=["POST"])
def api_shutdown():
    """干净退出：停掉所有后台任务，然后关闭 Flask 服务。

    只杀 AgentStudio 自己启动的进程（通过 BackgroundTaskManager 登记的
    后台 Bash 任务），绝不碰用户自己的进程、Ollama、Docker 等外部程序。

    流程：
    1. 先广播"即将关闭"通知，让前端知道要断开
    2. 停掉所有后台 Bash 任务（taskkill /F /T 整棵进程树）
    3. 等一小会儿让 IO 落盘
    4. 在另一个线程里调用 os._exit(0) 退出（避免在请求处理线程里退不出）
    """
    from agent.tools.exec_cmd import bg_manager

    # 1. 广播关闭通知
    try:
        notify_all({"type": "shutdown", "message": "AgentStudio 正在关闭..."})
    except Exception:
        pass

    # 2. 停掉所有后台 Bash 任务
    killed, failed, details = bg_manager().stop_all()

    _log(f"[shutdown] 正在关闭。后台任务: 终止 {killed} 个, 失败 {failed} 个")
    for tid, msg in details:
        _log(f"[shutdown]   {tid}: {msg}")

    # 3. 延迟退出（让响应返回给前端 + 让进程树彻底死掉）
    def _delayed_exit():
        time.sleep(1.5)
        try:
            os._exit(0)
        except Exception:
            pass

    threading.Thread(target=_delayed_exit, daemon=True).start()

    return jsonify({
        "ok": True,
        "killed": killed,
        "failed": failed,
        "details": [{"task_id": tid, "msg": msg} for tid, msg in details],
    })

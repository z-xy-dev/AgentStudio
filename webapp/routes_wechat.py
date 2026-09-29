"""微信桥接—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("wechat", __name__)

# ===================== 微信桥接（微信好友式 AI 助手） =====================
# 把手机侧消息接到 agent 内核(run_agent)，复用 /api/chat/agent 同款内核。
# ★ 默认走企业微信官方接口 wecom（智能机器人长连接）——官方合规、零封号、免费、无需公网 IP。
# 安全：白名单(owner_allowlist)锁定谁能指挥；默认拒绝工具执行(纯问答)；限流+去重+长消息切分。
# 后端可替换：wecom(★官方,默认) / wxauto(UI 自动化,仅微信3.9.x) / mock(测试)
#            / gewechat(Docker iPad 协议,有封号风险) / wechatferry(Windows 本地 Hook,已停维护)。
wechat_bridge = None


def init_wechat_bridge():
    """根据 config.wechat 构建微信桥接；任何失败都不影响主服务启动。"""
    global wechat_bridge
    cfg = (S.config.get("wechat") or {})
    if not cfg.get("enabled", False):
        _log("[wechat] 未启用（config.wechat.enabled=false），跳过。")
        return
    try:
        from agent.wechat_session import WeChatSessionManager
        from agent.wechat_backend import MockBackend, GeweChatBackend, WeChatFerryBackend, WxAutoBackend, WeComBackend
        from agent.wechat_bridge import WeChatBridge

        data_dir = os.path.join(S.DATA_DIR, "wechat")
        os.makedirs(data_dir, exist_ok=True)
        session = WeChatSessionManager(data_dir)

        backend_name = (cfg.get("backend") or "mock").lower()
        if backend_name == "gewechat":
            g = cfg.get("gewechat") or {}
            backend = GeweChatBackend(
                base_url=g.get("base_url", "http://127.0.0.1:2531"),
                token=g.get("token", ""),
                app_id=g.get("app_id", 0),
            )
        elif backend_name == "wxauto":
            w = cfg.get("wxauto") or {}
            backend = WxAutoBackend(listen_to=w.get("listen_to") or ["文件传输助手"])
        elif backend_name == "wecom":
            c = cfg.get("wecom") or {}
            backend = WeComBackend(bot_id=c.get("bot_id", ""), secret=c.get("secret", ""))
        elif backend_name == "wechatferry":
            backend = WeChatFerryBackend()
        else:
            backend = MockBackend()

        project_dir = (S.config.get("server", {}).get("default_project_dir")
                       or S.config.get("project_dir", "") or os.path.expanduser("~"))

        wechat_bridge = WeChatBridge(
            backend=backend,
            session=session,
            create_conv=new_conversation,
            load_conv=load_conversation,
            save_conv=save_conversation,
            notify_fn=notify_all,
            config=S.config,
            project_dir=project_dir,
            owner_allowlist=cfg.get("owner_allowlist") or [],
            run_agent_fn=agent_loop.run_agent,
        )

        # 手机侧提交计划时，往浏览器推一条通知：让电脑端 UI 显示"手机侧提交过
        # 一份计划、但该通道无法审批"。否则手机上发生的一切在电脑上完全无痕，
        # 用户只会在会话记录里看到一句莫名的"计划被拒"（2026-09-16 用户提问）。
        def _on_plan_submitted(plan_data):
            try:
                steps = (plan_data or {}).get("steps") or []
                summary = ((plan_data or {}).get("summary") or "").strip()
                if len(summary) > 80:
                    summary = summary[:80] + "…"
                notify_all({
                    "type": "notice",
                    "text": (f"📱 手机侧提交了一份计划（{len(steps)} 步）"
                             f"{'：' + summary if summary else ''}，"
                             f"但手机通道没有审批弹窗，计划未执行。"),
                    "via": "wechat",
                })
            except Exception as e:  # noqa: BLE001
                _log(f"[wechat] 计划通知推送失败: {e}")

        wechat_bridge.on_plan_submitted = _on_plan_submitted

        connected = False
        if cfg.get("auto_start"):
            try:
                wechat_bridge.start()
                connected = True
            except Exception as e:
                _log(f"[wechat] 后端自动启动失败: {e}")
        # 明确区分"桥接已建好"与"已连上后端"：auto_start=false 时若照样打印
        # "已就绪"，用户会以为在跑，手机发消息却毫无反应（2026-09-16 实际踩到）。
        if connected:
            _log(f"[wechat] 桥接已就绪并已连接（backend={backend.name}）")
        else:
            _log(f"[wechat] 桥接已就绪，但尚未连接（backend={backend.name}, "
                 f"auto_start={bool(cfg.get('auto_start'))}）——手机发消息不会有响应，"
                 f"请打开 http://127.0.0.1:8999/static/wechat_setup.html 点「连接」")
    except Exception as e:
        _log(f"[wechat] 初始化失败（主服务不受影响）: {e}")
        wechat_bridge = None


@bp.route("/api/wechat/status", methods=["GET"])
def api_wechat_status():
    if wechat_bridge is None:
        return jsonify({"enabled": False, "backend": None, "logged_in": False,
                        "qr": None, "allowed": [], "allow_tools": False,
                        "note": "未启用（config.wechat.enabled=false）"})
    cfg = S.config.get("wechat") or {}
    # 实时同步授权名单 / 工具开关，改配置后无需重启
    wechat_bridge.owner_allowlist = cfg.get("owner_allowlist") or []
    wechat_bridge.allow_tools = cfg.get("allow_tools", False)
    st = wechat_bridge.status()
    st["enabled"] = True
    st["max_per_min"] = cfg.get("max_per_min", 10)
    bk = wechat_bridge.backend
    if hasattr(bk, "listen_to"):
        st["listen_to"] = list(bk.listen_to)
    if hasattr(bk, "current_user"):
        st["current_user"] = bk.current_user()
    return jsonify(st)


@bp.route("/api/wechat/start", methods=["POST"])
def api_wechat_start():
    if wechat_bridge is None:
        return jsonify({"ok": False, "error": "微信桥接未启用（config.wechat.enabled=false）"}), 400
    try:
        wechat_bridge.start()
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@bp.route("/api/wechat/login", methods=["GET"])
def api_wechat_login():
    if wechat_bridge is None:
        return jsonify({"ok": False, "error": "微信桥接未启用（config.wechat.enabled=false）"}), 400
    bk = wechat_bridge.backend
    if bk.name == "wecom":
        c = (S.config.get("wechat") or {}).get("wecom") or {}
        try:
            bk.set_credentials(c.get("bot_id", ""), c.get("secret", ""))
        except Exception:
            pass
    try:
        bk.start()
    except Exception as e:
        return jsonify({"ok": False,
                        "error": f"无法启动后端 {bk.name}：{e}（gewechat 请先启动 Docker 容器；wxauto 请确认本机微信已登录运行；wecom 请确认 BotID/Secret 正确）"}), 502
    if bk.name in ("wxauto", "wecom"):
        note = ("wxauto 免扫码：已开始监听本机微信，直接用手机给它发消息即可。"
                if bk.name == "wxauto" else
                "企业微信机器人已连接：在企微里给机器人发消息即可。")
        return jsonify({"ok": True, "qr": None, "note": note})
    qr = bk.get_login_qr()
    if not qr:
        return jsonify({"ok": False, "error": "未取到二维码（容器接口异常，确认镜像正常启动）"}), 502
    # 持久化设备号 appId：重启服务可复用同一设备，避免重复创建设备触发风控
    creds = bk.creds()
    g = S.config.setdefault("wechat", {}).setdefault("gewechat", {})
    if creds.get("app_id"):
        g["app_id"] = creds["app_id"]
        try:
            save_config(S.config)
        except Exception:
            pass
    return jsonify({"ok": True, "qr": qr,
                    "note": "用微信扫描这个二维码登录；登录成功后给它发消息即可对话。登录态与设备号已持久化。"})


@bp.route("/api/wechat/stop", methods=["POST"])
def api_wechat_stop():
    if wechat_bridge is None:
        return jsonify({"ok": False, "error": "微信桥接未启用"}), 400
    cid = (request.get_json(silent=True) or {}).get("conversation_id", "")
    wechat_bridge.stop_conv(cid)
    return jsonify({"ok": True})


@bp.route("/api/wechat/config", methods=["POST"])
def api_wechat_config():
    """运行时更新授权名单 / 工具执行 / 破坏性放开 / 可选项目；改动持久化到 config.json。"""
    body = request.get_json(silent=True) or {}
    cfg = S.config.setdefault("wechat", {})
    if "owner_allowlist" in body:
        cfg["owner_allowlist"] = body["owner_allowlist"]
    if "allow_tools" in body:
        cfg["allow_tools"] = bool(body["allow_tools"])
    if "max_per_min" in body:
        cfg["max_per_min"] = int(body["max_per_min"])
    # 放开破坏性操作（删除文件、rm -rf…）。默认关；开启后微信里没有二次确认，
    # 只靠白名单 + 敏感目录黑名单兜底 —— 属于用户显式承担风险的开关。
    #
    # ★ 必须显式解析真假值，不能用 bool()：bool("false") == True。
    #   前端/js 序列化出错（多包一层引号、表单串转义）时会把字符串 "false"
    #   发过来，直接 bool() 就等于**悄悄把删文件的权限打开了** —— 这个方向
    #   的错误不可逆，所以只认真正的 True / "true" / 1，其余一律当 False。
    if "open_destructive" in body:
        cfg["open_destructive"] = _as_bool(body["open_destructive"])
    # 手机侧 /项目 的可选列表：只存真实存在的目录，避免配置里躺着永远选不中的死路径
    if isinstance(body.get("projects"), list):
        cleaned = []
        for p in body["projects"]:
            if not isinstance(p, str) or not p.strip():
                continue
            p = p.strip()
            if not os.path.isdir(p):
                continue
            if p not in cleaned:
                cleaned.append(p)
        cfg["projects"] = cleaned
    if isinstance(body.get("wecom"), dict):
        wc = cfg.setdefault("wecom", {})
        if "bot_id" in body["wecom"]:
            wc["bot_id"] = body["wecom"]["bot_id"]
        if "secret" in body["wecom"]:
            wc["secret"] = body["wecom"]["secret"]
    if wechat_bridge is not None:
        wechat_bridge.owner_allowlist = cfg.get("owner_allowlist") or []
        wechat_bridge.allow_tools = cfg.get("allow_tools", False)
        wechat_bridge.open_destructive = _as_bool(cfg.get("open_destructive", False))
        # 重算可选项目（会重新校验目录是否存在，避免选到已删掉的路径）
        wechat_bridge.projects = wechat_bridge._load_projects(cfg)
    try:
        save_config(S.config)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    return jsonify({"ok": True, "wechat": cfg})

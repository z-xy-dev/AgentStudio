"""配置 / 余额 / 用量—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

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

bp = Blueprint("config", __name__)

@bp.route("/api/config", methods=["GET"])
def get_config():
    # _config_error 让界面能把"配置读取失败"明确告诉用户，而不是静默用默认值
    # api_key 做掩码：局域网场景下 GET 明文回 key 等于裸奔；前端把掩码值
    # 原样传回时 POST 会还原成真实值，用户无感。
    out = _mask_config(S.config)
    # ★ 把"本进程内已被判定为 thinking 档（要求回传 reasoning_content）"的
    #   模型标注出来。这只是**提示**，绝不改动用户的选择——界面加个警示图标，
    #   让用户自己决定换不换（历史教训：曾经自作主张推荐/替换模型，结果把用户
    #   推向另一个同样不可用的档位）。
    try:
        from agent.providers import is_reasoning_blocked
        for m in (out.get("models") or []):
            if isinstance(m, dict) and is_reasoning_blocked(m.get("model")):
                m["reasoning_blocked"] = True
        _am = out.get("active_model_id")
        _active = next((m for m in (out.get("models") or [])
                        if isinstance(m, dict) and m.get("id") == _am), None)
        if _active and _active.get("reasoning_blocked"):
            out["active_model_blocked"] = True
    except Exception:
        pass
    return jsonify(out)

@bp.route("/api/config", methods=["POST"])
def post_config():

    data = request.json or {}
    # merge to preserve keys not present in the form
    merged = load_config()
    # 先把前端原样传回的掩码 key 还原为真实值，再 merge。
    # baseline 必须用 merged（磁盘基线）而不是进程内 config：
    # 两者理论一致，但万一漂移，按进程内还原会把别的来源的真实 key 写进磁盘。
    data = _unmask_config(data, merged)
    for k, v in data.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k].update(v)
        else:
            merged[k] = v
    # 错误标记只是运行时提示，不该被写回磁盘
    wrote_ok = merged.pop("_config_error", None)
    S.config = merged
    save_config(S.config)
    return jsonify({"ok": True, "config_error": wrote_ok})

# 搜索额度缓存（Tavily /usage 官方限流：10 次 / 10 分钟）
_SEARCH_USAGE_CACHE = {"ts": 0.0, "data": None}
_SEARCH_USAGE_TTL = 60

@bp.route("/api/balance", methods=["GET"])
def api_balance():
    """Query account balance for every enabled model (where supported).

    同时下发 ``peak_windows``（峰值计价时段，北京时间）：前端展示"预估花费"时
    需要按 peak_multiplier 加倍，但**时段判定必须由后端给出**——前端时钟可能是
    错的（时区/时间不准），且两份硬编码的"9-12 算高峰"迟早会漂移。
    """
    try:
        pw = harness.peak_windows_bj()
    except Exception:
        pw = []
    return jsonify({"balances": billing.query_all_balances(S.config),
                    "peak_windows": pw})

@bp.route("/api/search/usage", methods=["GET"])
def api_search_usage():
    """联网搜索额度（Tavily 等）。官方 /usage 限流 10 次/10 分钟，故缓存 60s。"""
    import time as _time
    import requests as _rq
    cfg = S.config.get("search") or {}
    provider = (cfg.get("provider") or "auto").strip().lower()
    key = (cfg.get("api_key") or "").strip()
    eff = "tavily" if (provider in ("", "auto") and key) else provider
    if eff not in ("tavily", "brave"):
        return jsonify({"ok": True, "supported": False, "provider": eff or "bing",
                        "note": "当前为免 key 后端，不计费、无额度限制"})
    if not key:
        return jsonify({"ok": False, "supported": True, "provider": eff,
                        "error": "未配置 api_key"})
    now = _time.time()
    cached = _SEARCH_USAGE_CACHE.get("data")
    if cached and now - _SEARCH_USAGE_CACHE.get("ts", 0) < _SEARCH_USAGE_TTL:
        return jsonify(cached)
    try:
        proxy = (S.config.get("main") or {}).get("proxy") or None
        proxies = ({"http": proxy, "https": proxy} if proxy else None)
        if eff == "tavily":
            r = _rq.get("https://api.tavily.com/usage",
                        headers={"Authorization": "Bearer " + key,
                                 "Accept": "application/json"},
                        timeout=(5, 15), proxies=proxies)
            if r.status_code != 200:
                raise RuntimeError("HTTP %s: %s" % (r.status_code, (r.text or "")[:200]))
            d = r.json() or {}
            k = d.get("key") or {}
            acct = d.get("account") or {}
            used = k.get("usage")
            limit = k.get("limit")
            if limit is None:  # key 不限量时看账户套餐额度
                limit = acct.get("plan_limit")
                used = acct.get("plan_usage")
            used = int(used or 0)
            limit = int(limit) if limit is not None else None
            data = {
                "ok": True, "supported": True, "provider": "tavily",
                "plan": acct.get("current_plan") or "",
                "used": used, "limit": limit,
                "remaining": (max(0, limit - used) if limit is not None else None),
                "console_url": "https://app.tavily.com",
            }
        else:  # brave 没有公开的用量接口
            data = {"ok": True, "supported": False, "provider": "brave",
                    "note": "Brave 无公开用量接口，请到控制台查看",
                    "console_url": "https://brave.com/search/api/"}
        _SEARCH_USAGE_CACHE["ts"] = now
        _SEARCH_USAGE_CACHE["data"] = data
        return jsonify(data)
    except Exception as e:
        return jsonify({"ok": False, "supported": True, "provider": eff, "error": str(e)})

@bp.route("/api/model_threshold", methods=["POST"])
def api_model_threshold():
    """Set the balance threshold (in the model's own currency) below which
    sending is hard-blocked. threshold <= 0 disables the block."""
    data = request.json or {}
    mid = data.get("model_id")
    try:
        thr = float(data.get("threshold"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "bad threshold"}), 400
    if thr < 0:
        thr = 0
    models = S.config.get("models") or []
    found = False
    for m in models:
        if m.get("id") == mid:
            m["balance_threshold"] = thr
            found = True
            break
    if not found:
        return jsonify({"ok": False, "error": "unknown model"}), 404
    save_config(S.config)
    return jsonify({"ok": True, "threshold": thr})

@bp.route("/api/usage", methods=["GET"])
def api_usage():
    """Return cumulative token usage per model id."""
    return jsonify({"usage": usage_store.get_all()})


# ── 省 token ROI 看板（2026-09-23 优化 #3）────────────────────────────
# 聚合 data/traces 下所有 run，算出：提示词缓存命中率、累计压缩/老化/移除
# 回收的上下文 token、按输入单价折算的预估节省。带 30s 进程内缓存，
# 避免前端每次轮询都扫 2500+ 个 trace 文件。
_TOKEN_STATS_CACHE = {"ts": 0, "data": None}
_TOKEN_STATS_TTL = 30


@bp.route("/api/token-stats", methods=["GET"])
def api_token_stats():
    """Return cumulative token-saving ROI metrics aggregated from run traces."""
    now = time.time()
    if _TOKEN_STATS_CACHE["data"] is not None and now - _TOKEN_STATS_CACHE["ts"] < _TOKEN_STATS_TTL:
        return jsonify(_TOKEN_STATS_CACHE["data"])
    root = harness._root()
    prompt = cache_hit = saved = 0
    runs = model_steps = budget_steps = 0
    try:
        for conv in os.listdir(root):
            cd = os.path.join(root, conv)
            if not os.path.isdir(cd):
                continue
            for fn in os.listdir(cd):
                if not fn.endswith(".json"):
                    continue
                fp = os.path.join(cd, fn)
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace") as f:
                        j = json.load(f)
                except Exception:
                    continue
                runs += 1
                for s in (j.get("steps") or []):
                    if s.get("kind") == "model":
                        model_steps += 1
                        prompt += int(s.get("prompt_tokens", 0) or 0)
                        cache_hit += int(s.get("cache_hit_tokens", 0) or 0)
                    elif s.get("kind") == "budget":
                        budget_steps += 1
                        saved += int(s.get("saved_tokens", 0) or 0)
    except Exception:
        pass
    cache_rate = round(cache_hit / prompt * 100, 2) if prompt else 0.0
    # 预估节省成本：压缩/老化回收的上下文 token，按当前主模型输入单价折算
    # （保守口径 —— 这些 token 原本会在后续每一轮都被重发，真实节省更大）。
    est_cost = 0.0
    try:
        active_id = (S.config or {}).get("active_model_id") or "main"
        price = harness.resolve_pricing(S.config, active_id)
        if price:
            unit = price["unit"] or 1000000
            est_cost = round(saved / unit * price["input"]
                             * harness.usd_to_cny_rate(S.config), 4)
    except Exception:
        est_cost = 0.0
    data = {
        "runs": runs,
        "model_steps": model_steps,
        "prompt_tokens": prompt,
        "cache_hit_tokens": cache_hit,
        "cache_hit_rate": cache_rate,
        "saved_tokens": saved,
        "budget_steps": budget_steps,
        "est_saved_cost_cny": est_cost,
        "usage": usage_store.get_all(),
    }
    _TOKEN_STATS_CACHE["ts"] = now
    _TOKEN_STATS_CACHE["data"] = data
    return jsonify(data)

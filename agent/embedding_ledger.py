# -*- coding: utf-8 -*-
"""Embedding 用量台账与预算提醒（2026-09-24）。

背景：embedding 供应商的余额**远端查不到**——DashScope 兼容模式无公开
余额端点（实测 sk-ws- key 对 token-plan / coding-plan 的 balance 接口
均 404；智谱资源包也只有控制台可见）。而 30207 块全量重建一次的成本
不低（实测 27298K chars ≈ ~10M tokens ≈ ¥7），不盯就会像智谱 429 那样
"烧完才发现"。所以余额监控走**本地账**：

  * 每次编码成功，把响应里的 usage.total_tokens 记进台账（真实计量，
    不估算字符数）；
  * 按配置单价估算当月成本，跨过阈值时提醒**一次**；
  * 阈值语义对齐 balance_watch：同月不重复提醒，月末自然滚动重新起算，
    显式 reset 可随时重新武装。

设计约束（项目铁律）：
  * 记账是旁路逻辑，绝不能抛异常打断编码——所有入口 try 兜底；
  * 台账落盘沿用 tmp + os.replace，损坏时静默重建，不阻塞检索。
"""
import json
import os
import threading
import time

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_PATH = os.path.join(_BASE, "data", "embedding_usage.json")

# ★ 必须是可重入锁：get_stats 持锁内会调 month_cost_cny（也抢锁），
#   用 Lock 会自死锁（2026-09-24 实测：进程挂死被宿主收割）。
_lock = threading.RLock()
_cache = None

# 跨阈值提醒的暂存槽（check_and_alert 命中时放入，由消费方取走展示）。
_PENDING_LOCK = threading.Lock()
_PENDING = []

# 单价表（CNY / 百万 token）。兜底未知模型按 1.0 算，宁可高估不低估。
_DEFAULT_PRICE_CNY_PER_MTOK = 1.0
_PRICE_TABLE = {
    "text-embedding-v3": 0.7,     # DashScope 0.0007 元/千 tokens（官方定价页）
    "text-embedding-v4": 0.7,
    "embedding-3": 0.5,           # 智谱 embedding-3
    "embedding-2": 0.5,
}


def _month_key(ts=None):
    return time.strftime("%Y-%m", time.localtime(ts or time.time()))


def _load():
    global _cache
    if _cache is not None:
        return _cache
    try:
        with open(_PATH, "r", encoding="utf-8") as f:
            _cache = json.load(f)
        if not isinstance(_cache, dict):
            _cache = {}
    except Exception:
        _cache = {}
    _cache.setdefault("months", {})
    _cache.setdefault("alerted", {})
    return _cache


def _save():
    """tmp + os.replace 原子落盘；失败静默（记账不阻塞编码）。"""
    try:
        os.makedirs(os.path.dirname(_PATH), exist_ok=True)
        tmp = _PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_cache, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _PATH)
    except Exception:
        pass


def price_for(config):
    """CNY / 百万 token。优先显式配置，其次按模型名查表，最后兜底。"""
    emb = (config or {}).get("embedding") or {}
    try:
        p = float(emb.get("price_cny_per_mtok") or 0)
        if p > 0:
            return p
    except Exception:
        pass
    name = str(emb.get("model") or "").lower()
    for k, v in _PRICE_TABLE.items():
        if k in name:
            return v
    return _DEFAULT_PRICE_CNY_PER_MTOK


def threshold_for(config):
    """当月成本提醒阈值（CNY）。<=0 表示关闭（默认关闭，需显式配置）。"""
    emb = (config or {}).get("embedding") or {}
    try:
        return float(emb.get("cost_threshold_cny") or 0)
    except Exception:
        return 0.0


def month_cost_cny(config):
    """当月已产生成本估算（CNY）。"""
    with _lock:
        m = _load()["months"].get(_month_key()) or {}
        tokens = int(m.get("tokens", 0))
    return tokens / 1e6 * price_for(config)


def record(tokens, config=None):
    """累加一次编码调用的 token 用量；随后做阈值检查（提醒入暂存槽）。

    任何异常都吞掉——记账绝不能打断编码（旁路逻辑铁律）。
    """
    try:
        tokens = int(tokens or 0)
        if tokens <= 0:
            return
        mk = _month_key()
        with _lock:
            store = _load()
            m = store["months"].setdefault(mk, {"tokens": 0, "requests": 0})
            m["tokens"] = int(m.get("tokens", 0)) + tokens
            m["requests"] = int(m.get("requests", 0)) + 1
            _save()
        _check_and_alert(config)
    except Exception:
        pass


def _check_and_alert(config):
    """跨阈值提醒一次。同月已提醒不重复；月度滚动自动重新起算。"""
    thr = threshold_for(config)
    if thr <= 0:
        return
    cost = month_cost_cny(config)
    if cost < thr:
        return
    mk = _month_key()
    with _lock:
        store = _load()
        if store["alerted"].get(mk):
            return
        store["alerted"][mk] = True
        _save()
    _PENDING_LOCK.acquire()
    try:
        _PENDING.append(
            "💰 embedding 预算提醒：本月向量编码成本已约 ¥%.2f，"
            "超过阈值 ¥%.2f（单价 ¥%.2f/百万 token）。"
            "任务是继续跑的，没有打断；可在 config.json 的 "
            "embedding.cost_threshold_cny 调整阈值，或 POST "
            "/api/embedding/usage/reset 清零重算。" % (cost, thr, price_for(config)))
    finally:
        _PENDING_LOCK.release()


def pop_pending_alert():
    """取走并清空暂存的提醒（agent 循环每轮取一次 → emit notice）。"""
    with _PENDING_LOCK:
        if not _PENDING:
            return None
        return _PENDING.pop(0)


def get_stats(config=None):
    with _lock:
        store = _load()
        m = store["months"].get(_month_key()) or {}
        out = {
            "month": _month_key(),
            "tokens": int(m.get("tokens", 0)),
            "requests": int(m.get("requests", 0)),
            "cost_cny": round(month_cost_cny(config), 4),
            "price_cny_per_mtok": price_for(config),
            "threshold_cny": threshold_for(config),
            "alerted_this_month": bool(store["alerted"].get(_month_key())),
        }
    return out


def reset():
    """清空当月用量与提醒标记（重新武装提醒）。"""
    with _lock:
        store = _load()
        mk = _month_key()
        store["months"].pop(mk, None)
        store["alerted"].pop(mk, None)
        _save()

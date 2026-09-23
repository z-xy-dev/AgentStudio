"""Cumulative token-usage accounting, persisted to data/usage.json.

Keyed by model id (or "vision" for image-understanding tokens). This is the
server-side single source of truth: the SSE worker records every usage event
here, and the frontend reads it via /api/usage.
"""
import os
import json
import threading

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_PATH = os.path.join(_BASE, "data", "usage.json")

_lock = threading.Lock()
_cache = None


def _as_int(v):
    """把上游可能给到的任意值安全转成 int；转不了就当 0。

    记账是"旁路"逻辑：绝不能因为某个字段形态怪异（None / 字符串 / 对象）
    就抛异常。调用方虽有 try 兜底，但那会**连同该次调用的其它字段一起丢掉**，
    比只丢这一个字段更糟。所以在这里就地容错。
    """
    if isinstance(v, bool):        # bool 是 int 子类，但语义上不该当数字用
        return int(v)
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(float(str(v).strip()))
    except Exception:
        return 0


def _load():
    global _cache
    if _cache is not None:
        return _cache
    try:
        with open(_PATH, "r", encoding="utf-8") as f:
            _cache = json.load(f)
    except Exception:
        _cache = {}
    return _cache


def _save():
    try:
        os.makedirs(os.path.dirname(_PATH), exist_ok=True)
        with open(_PATH, "w", encoding="utf-8") as f:
            json.dump(_cache, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def record(model_id, prompt_tokens=0, completion_tokens=0, total_tokens=0,
           cache_hit_tokens=0):
    """累加一次调用的用量。

    ★ cache_hit_tokens（2026-09-23 补）：命中 prompt 缓存的那部分输入 token。
      它**包含在 prompt_tokens 里**，单独记一份是为了让统计层能算出
      "实际花了多少全价" —— 缓存命中价约全价的 1/30，不单列就只能按全价估算，
      界面上显示的成本会虚高。traces 一直在逐 step 记这个字段（见 harness），
      但聚合层旧版直接丢了，导致 /api/usage 无法反映缓存收益。
    """
    if not model_id:
        model_id = "main"
    with _lock:
        store = _load()
        rec = store.get(model_id, {"prompt_tokens": 0, "completion_tokens": 0,
                                   "total_tokens": 0, "requests": 0})
        rec["prompt_tokens"] = int(rec.get("prompt_tokens", 0)) + int(prompt_tokens or 0)
        rec["completion_tokens"] = int(rec.get("completion_tokens", 0)) + int(completion_tokens or 0)
        rec["total_tokens"] = int(rec.get("total_tokens", 0)) + int(total_tokens or 0)
        # 上限夹到 prompt_tokens，避免上游偶发错报把命中量算得比总量还大。
        # _as_int 容错：非数字（"abc"/对象）一律当 0 —— 记账绝不该因为
        # 上游多给一个怪异字段就把整轮 usage 记崩（调用方虽包了 try，
        # 但静默丢一整次记账比丢一个字段更糟）。
        _hit = _as_int(cache_hit_tokens)
        _ptok = _as_int(prompt_tokens)
        _hit = min(max(_hit, 0), max(_ptok, 0))
        rec["cache_hit_tokens"] = int(rec.get("cache_hit_tokens", 0)) + _hit
        rec["requests"] = int(rec.get("requests", 0)) + 1
        store[model_id] = rec
        _save()
    return rec


def get_all():
    with _lock:
        return dict(_load())


def reset(model_id=None):
    with _lock:
        store = _load()
        if model_id:
            store.pop(model_id, None)
        else:
            store.clear()
        _save()

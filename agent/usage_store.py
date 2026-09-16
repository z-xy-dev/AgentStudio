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


def record(model_id, prompt_tokens=0, completion_tokens=0, total_tokens=0):
    if not model_id:
        model_id = "main"
    with _lock:
        store = _load()
        rec = store.get(model_id, {"prompt_tokens": 0, "completion_tokens": 0,
                                   "total_tokens": 0, "requests": 0})
        rec["prompt_tokens"] = int(rec.get("prompt_tokens", 0)) + int(prompt_tokens or 0)
        rec["completion_tokens"] = int(rec.get("completion_tokens", 0)) + int(completion_tokens or 0)
        rec["total_tokens"] = int(rec.get("total_tokens", 0)) + int(total_tokens or 0)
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

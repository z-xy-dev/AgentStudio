"""长任务实时观测层（2026-09-23）。

背景：TraceRecorder 已把每次 run 的模型调用 / 工具调用 / 预算动作完整落盘，
但只在任务结束时写盘 —— 任务跑 40 分钟期间，用户对"现在卡在哪、烧了多少、
是不是在原地打转"完全不可见。

本模块补上"运行中"这一半：
  - register/unregister  : run 开始 / 结束时登记（由 loop.run_agent 与
                            TraceRecorder.finish 调用，主循环零侵入）
  - tap_event            : tap 住 run_agent 的 emit 流，拿到工具"开始执行"
                            事件（trace 只记完成态，不知道"正在跑"）
  - touch_step           : TraceRecorder 每记一步喂进来，刷新最后活动时间
  - snapshot             : 生成单个 run 的实时快照（含卡住检测）
  - active_snapshots     : 所有运行中 run 的快照列表（供 /api/runs/live）

卡住检测（借鉴 Claude Code 的 frustration signals，本地化裁剪）：
  1. idle   —— 超过 N 秒无任何步骤/事件（模型慢思考可能是正常，分两级提醒）
  2. errors —— 同一工具连续失败 >= 3 次
  3. loop   —— 同一工具 + 同参数连续重复 >= 4 次（原地打转）

观测层必须永远不能影响 agent 运行：所有对外入口都包 try/except。
"""

import json
import threading
import time

_LOCK = threading.Lock()

# conv_id -> 状态 dict（同一会话同时只可能有一个活跃 turn，后者覆盖前者）
_LIVE = {}

# ── 卡住检测阈值 ────────────────────────────────────────────────────
IDLE_WARN_SECS = 120      # 超过 2 分钟无动作 → 提醒（模型长思考可能正常）
IDLE_CRIT_SECS = 300      # 超过 5 分钟无动作 → 严重
ERROR_STREAK_WARN = 3     # 同一工具连续失败次数
LOOP_REPEAT_WARN = 4      # 同一工具+同参数连续重复次数
RECENT_TOOL_MAX = 12      # 快照里保留的最近工具事件数


def _new_state(recorder, turn_id=""):
    return {
        "recorder": recorder,
        "turn_id": str(turn_id or ""),
        "started": time.time(),
        "last_activity": time.time(),
        # 当前正在执行的工具：{"name", "digest", "started"}
        "current_tool": None,
        # 最近的工具开始事件（用于打转检测）：[{name, digest, ts}]
        "tool_starts": [],
        # 最近的工具结果：[{name, status, ts}]（error 与 denied 都算失败）
        "tool_results": [],
    }


def _digest_args(args):
    """工具参数摘要：只用于"两次调用是否相同"的比较，不追求可读。"""
    try:
        return json.dumps(args, sort_keys=True, ensure_ascii=False)[:200]
    except Exception:
        return ""


# ── 生命周期 ────────────────────────────────────────────────────────

def register(conv_id, recorder, turn_id=""):
    """run_agent 入口调用：登记一个运行中的 run。"""
    try:
        if not conv_id:
            return
        with _LOCK:
            _LIVE[conv_id] = _new_state(recorder, turn_id)
    except Exception:
        pass


def unregister(recorder):
    """TraceRecorder.finish 调用：按 recorder 身份注销（防错删新 run）。"""
    try:
        with _LOCK:
            for cid, st in list(_LIVE.items()):
                if st.get("recorder") is recorder:
                    _LIVE.pop(cid, None)
    except Exception:
        pass


def is_active(conv_id):
    try:
        with _LOCK:
            return conv_id in _LIVE
    except Exception:
        return False


# ── 事件 / 步骤喂入 ─────────────────────────────────────────────────

def tap_event(conv_id, ev):
    """tap 住 run_agent 的 emit 流。只关心 tool 的 running/done/error/denied。

    tap 本身不改动事件，emit 原样透传（见 wrap_emit）。
    """
    try:
        if not conv_id or not isinstance(ev, dict):
            return
        if ev.get("type") != "tool":
            return
        status = ev.get("status")
        with _LOCK:
            st = _LIVE.get(conv_id)
            if not st:
                return
            now = time.time()
            st["last_activity"] = now
            if status == "running":
                digest = _digest_args(ev.get("input"))
                st["current_tool"] = {"name": ev.get("name") or "?",
                                      "digest": digest, "started": now}
                st["tool_starts"].append({"name": ev.get("name") or "?",
                                          "digest": digest, "ts": now})
                if len(st["tool_starts"]) > LOOP_REPEAT_WARN * 3:
                    st["tool_starts"] = st["tool_starts"][-LOOP_REPEAT_WARN * 3:]
            elif status in ("done", "error", "denied"):
                st["current_tool"] = None
                st["tool_results"].append({"name": ev.get("name") or "?",
                                           "status": status, "ts": now})
                if len(st["tool_results"]) > 50:
                    st["tool_results"] = st["tool_results"][-50:]
    except Exception:
        pass


def touch_step(conv_id, node=None):
    """TraceRecorder 每记录一步（model/tool/budget）喂进来，刷新活动时间。"""
    try:
        if not conv_id:
            return
        with _LOCK:
            st = _LIVE.get(conv_id)
            if st:
                st["last_activity"] = time.time()
    except Exception:
        pass


def wrap_emit(conv_id, emit):
    """把 run_agent 的 emit 包一层观测 tap，原事件原样透传。"""
    if not conv_id or not callable(emit):
        return emit

    def _tapped(ev):
        tap_event(conv_id, ev)
        return emit(ev)

    return _tapped


# ── 快照 ────────────────────────────────────────────────────────────

def _detect_stuck(st, rec, now):
    """返回卡住告警列表：[{level: warn|crit, reason}]。"""
    alerts = []
    idle = now - st["last_activity"]
    if idle >= IDLE_CRIT_SECS:
        alerts.append({"level": "crit",
                       "reason": f"已 {int(idle)} 秒无任何动作，可能卡死或模型长时间无响应"})
    elif idle >= IDLE_WARN_SECS:
        alerts.append({"level": "warn",
                       "reason": f"已 {int(idle)} 秒无新动作（模型长思考也可能正常）"})

    # 同一工具连续失败
    results = st["tool_results"]
    streak_name, streak_n = None, 0
    for r in reversed(results):
        if r["status"] not in ("error", "denied"):
            break
        if streak_name is None:
            streak_name = r["name"]
        if r["name"] == streak_name:
            streak_n += 1
        else:
            break
    if streak_n >= ERROR_STREAK_WARN:
        alerts.append({"level": "warn",
                       "reason": f"工具 {streak_name} 已连续失败 {streak_n} 次，可能在重复踩坑"})

    # 同一工具+同参数连续重复（打转）
    starts = st["tool_starts"]
    if len(starts) >= LOOP_REPEAT_WARN:
        tail = starts[-LOOP_REPEAT_WARN:]
        if all(t["name"] == tail[0]["name"] and t["digest"] == tail[0]["digest"]
               for t in tail):
            alerts.append({"level": "warn",
                           "reason": f"工具 {tail[0]['name']} 以相同参数连续重复 "
                                     f"{LOOP_REPEAT_WARN} 次，疑似原地打转"})

    # 错误率高（长任务跑了足够多工具调用时才有意义）
    totals = getattr(rec, "totals", {}) or {}
    if totals.get("tool_calls", 0) >= 10 and totals.get("errors", 0) / max(totals["tool_calls"], 1) >= 0.5:
        alerts.append({"level": "warn",
                       "reason": f"错误率 {int(totals['errors'] / totals['tool_calls'] * 100)}%"
                                 f"（{totals['errors']}/{totals['tool_calls']} 次工具调用失败）"})
    return alerts


def snapshot(conv_id):
    """单个运行中 run 的实时快照。run 不存在时返回 None。"""
    with _LOCK:
        st = _LIVE.get(conv_id)
        if not st:
            return None
        rec = st["recorder"]
        now = time.time()

        totals = dict(getattr(rec, "totals", {}) or {})
        model_steps = [s for s in (getattr(rec, "steps", None) or [])
                       if s.get("kind") == "model"]
        cur = st.get("current_tool")

        # 最近动作时间线（从 recorder 步骤里取尾部，附上事件时间戳语义）
        recent = (getattr(rec, "steps", None) or [])[-RECENT_TOOL_MAX:]

        return {
            "conv_id": conv_id,
            "turn_id": st["turn_id"],
            "run_id": getattr(rec, "run_id", ""),
            "model_id": getattr(rec, "model_id", ""),
            "user_text": (getattr(rec, "user_text", "") or "")[:120],
            "status": getattr(rec, "status", "running"),
            "elapsed": round(now - st["started"], 1),
            "idle_secs": round(now - st["last_activity"], 1),
            "turns": len(model_steps),          # 模型推理轮次
            "tokens": {
                "prompt": totals.get("prompt_tokens", 0),
                "completion": totals.get("completion_tokens", 0),
            },
            "cost_cny": round(totals.get("cost", 0.0), 4),
            "tool_calls": totals.get("tool_calls", 0),
            "errors": totals.get("errors", 0),
            "current_tool": ({"name": cur["name"],
                              "for_secs": round(now - cur["started"], 1)} if cur else None),
            "stuck": _detect_stuck(st, rec, now),
            "recent": recent,
        }


def active_snapshots():
    """所有运行中 run 的快照，按开始时间倒序（最老的在前更合理——跑最久的先看）。"""
    try:
        with _LOCK:
            cids = list(_LIVE.keys())
    except Exception:
        return []
    snaps = []
    for cid in cids:
        s = snapshot(cid)
        if s:
            snaps.append(s)
    # elapsed 大的排前面（跑最久的最值得关注）
    snaps.sort(key=lambda x: -x["elapsed"])
    return snaps


def count_active():
    try:
        with _LOCK:
            return len(_LIVE)
    except Exception:
        return 0

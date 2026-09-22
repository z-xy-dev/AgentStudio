"""长任务运行态落盘 + 中断检测（2026-09-22）

为什么需要这个模块
──────────────────
一轮 agent 可能跑几十分钟、上百轮。服务重启 / 崩溃 / 宿主回收进程之后，
这些进度**全部消失**：用户只知道"好像断了"，不知道做到哪、要不要重来、
重来会不会把做过的再做一遍。项目日志里已经记录了 4 次宿主回收 shell，
平均 30-50 分钟一次 —— 和"长任务"的尺度正面冲突。

本模块在每个 agent 事件上更新一次运行态（写盘节流），回答三个问题：
  1. 这个任务还在跑吗（进程活着=running；进程没了=interrupted）
  2. 跑到哪了（最后动作 + 最后一段输出 + 事件计数）
  3. 能不能接着干（保留原始需求与断点，供"继续"用）

刻意不做"自动续跑"
─────────────────
中断时的上下文未必可信（半截工具输出、未落盘的 diff），让机器自己接着跑
容易在错误前提上狂奔。这里只负责把断点摆到用户面前，由他决定要不要继续。

设计选择
────────
- 不侵入 loop.py：所有信息从 server 传给 run_agent 的 emit 回调里取，
  loop.py 一行都不用改，回归面最小。
- 写盘节流 3 秒：桌面路径下 IO 不便宜，而"差 3 秒的进度"没有信息价值。
- 原子写（tmp + replace）：断电/被杀不会留下半个 JSON。
"""
import json
import os
import threading
import time

_LOCK = threading.Lock()
_THROTTLE_SEC = 3.0

# 运行态落 data/runs/<conv_id>/<turn_id>.json，与会话同级
RUNS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "runs")

STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_ERROR = "error"
STATUS_ABORTED = "aborted"
STATUS_INTERRUPTED = "interrupted"

# 正在运行的记录只存在内存里（跨进程无意义，重启后靠 scan_interrupted 兜底）
_LIVE = {}  # turn_id -> [record, last_write_ts]


def path_for(conv_id, turn_id):
    safe = str(turn_id).replace("..", "_").replace("/", "_").replace("\\", "_")
    safe_c = str(conv_id).replace("..", "_").replace("/", "_").replace("\\", "_")
    return os.path.join(RUNS_DIR, safe_c, safe + ".json")


def _atomic_write(path, data):
    d = os.path.dirname(path)
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        return False
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def start(conv_id, turn_id, user_text="", project_dir="", model_id="",
          background=False):
    """登记一个正在跑的 turn。必须立刻写盘 —— 不写就等于没记录。"""
    rec = {
        "turn_id": str(turn_id),
        "conv_id": str(conv_id),
        "status": STATUS_RUNNING,
        "started_at": time.time(),
        "updated_at": time.time(),
        "user_text": (user_text or "")[:2000],
        "project_dir": project_dir or "",
        "model_id": model_id or "",
        "background": bool(background),
        "events": 0,
        "last_action": "",
        "last_text": "",
        "finished_at": 0,
        "reason": "",
    }
    with _LOCK:
        _LIVE[str(turn_id)] = [rec, time.time()]
    _atomic_write(path_for(conv_id, turn_id), rec)
    return rec


def update(turn_id, last_action=None, last_text=None, bump=0, force=False):
    """在每个 agent 事件上刷新进度。节流写盘。"""
    with _LOCK:
        ent = _LIVE.get(str(turn_id))
        if not ent:
            return None
        rec, wts = ent
        if last_action:
            rec["last_action"] = str(last_action)[:300]
        if last_text:
            # 只留尾部：模型最后在说什么是判断"做到哪"最有用的信号
            rec["last_text"] = str(last_text)[-500:]
        rec["events"] = int(rec.get("events", 0)) + int(bump or 0)
        rec["updated_at"] = time.time()
        if force or (rec["updated_at"] - wts) >= _THROTTLE_SEC:
            _atomic_write(path_for(rec["conv_id"], turn_id), rec)
            ent[1] = rec["updated_at"]
        return rec


def finish(turn_id, status=STATUS_DONE, reason=""):
    """正常结束 / 报错 / 用户中止，都要显式收尾。

    显式收尾过的记录不会被 scan_interrupted 误判成中断。
    """
    with _LOCK:
        ent = _LIVE.pop(str(turn_id), None)
    rec = ent[0] if ent else None
    if rec is None:
        return None
    rec["status"] = status
    rec["reason"] = str(reason)[:200]
    rec["finished_at"] = time.time()
    rec["updated_at"] = rec["finished_at"]
    _atomic_write(path_for(rec["conv_id"], turn_id), rec)
    return rec


def load(conv_id, turn_id):
    return _read(path_for(conv_id, turn_id))


def discard(turn_id):
    """用户选择"放弃"：删掉记录，不再提示。"""
    with _LOCK:
        ent = _LIVE.pop(str(turn_id), None)
    rec = ent[0] if ent else _find_by_turn(turn_id)
    if not rec:
        return False
    try:
        os.remove(path_for(rec.get("conv_id", ""), turn_id))
        return True
    except Exception:
        return False


def _find_by_turn(turn_id):
    if not os.path.isdir(RUNS_DIR):
        return None
    for cid in os.listdir(RUNS_DIR):
        p = path_for(cid, turn_id)
        if os.path.isfile(p):
            return _read(p)
    return None


def scan_interrupted(mark=True):
    """把上次进程留下的 running 记录标成 interrupted（服务启动时调用）。

    服务一重启，上一进程里跑着的 turn 必然已经没了，所以凡是 status 仍是
    running 的一律算被中断。这一步不能省 —— 少了它，用户永远看不到
    "上次有个任务没跑完"。
    """
    out = []
    if not os.path.isdir(RUNS_DIR):
        return out
    now = time.time()
    for cid in os.listdir(RUNS_DIR):
        d = os.path.join(RUNS_DIR, cid)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if not fn.endswith(".json"):
                continue
            p = os.path.join(d, fn)
            rec = _read(p)
            if not rec or rec.get("status") != STATUS_RUNNING:
                continue
            if mark:
                rec["status"] = STATUS_INTERRUPTED
                rec["reason"] = "服务重启，任务未跑完"
                rec["finished_at"] = now
                rec["updated_at"] = now
                _atomic_write(p, rec)
            out.append(rec)
    return out


def list_interrupted(conv_id=None, limit=20):
    """列出被中断的任务（新的在前）。前端用它决定要不要弹"继续"卡片。"""
    out = []
    if not os.path.isdir(RUNS_DIR):
        return out
    for cid in os.listdir(RUNS_DIR):
        if conv_id and str(cid) != str(conv_id):
            continue
        d = os.path.join(RUNS_DIR, cid)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if not fn.endswith(".json"):
                continue
            rec = _read(os.path.join(d, fn))
            if rec and rec.get("status") == STATUS_INTERRUPTED:
                out.append(rec)
    out.sort(key=lambda r: r.get("updated_at", 0), reverse=True)
    return out[:limit]


def prune(max_per_conv=20, max_age_days=7):
    """防无界增长：每个会话只留最近 N 条，超龄的直接删。

    运行态是"事后查断点"用的，不是审计日志，留太多只会让 data/ 膨胀。
    """
    removed = 0
    if not os.path.isdir(RUNS_DIR):
        return removed
    now = time.time()
    cutoff = now - max_age_days * 86400
    for cid in os.listdir(RUNS_DIR):
        d = os.path.join(RUNS_DIR, cid)
        if not os.path.isdir(d):
            continue
        items = []
        for fn in os.listdir(d):
            p = os.path.join(d, fn)
            try:
                items.append((os.path.getmtime(p), p))
            except Exception:
                continue
        items.sort(reverse=True)
        for ts, p in items[max_per_conv:]:
            try:
                os.remove(p)
                removed += 1
            except Exception:
                pass
        for ts, p in items[:max_per_conv]:
            if ts < cutoff:
                try:
                    os.remove(p)
                    removed += 1
                except Exception:
                    pass
    return removed


def build_resume_prompt(rec, max_chars=1200):
    """把断点翻译成一条"继续"指令。

    刻意带上原始需求和最后动作：只说"请继续"会让模型不知道接着哪一步干，
    多半会重做一遍。
    """
    if not rec:
        return ""
    parts = ["【继续上次未完成的任务】",
             "上一次执行被中断（%s）。" % (rec.get("reason") or "未知原因")]
    if rec.get("events"):
        parts.append("中断前已执行约 %d 个动作。" % rec["events"])
    act = (rec.get("last_action") or "").strip()
    if act:
        parts.append("最后一步是：%s" % act)
    txt = (rec.get("last_text") or "").strip()
    if txt:
        parts.append("中断时的最后一段输出：\n%s" % txt[-400:])
    req = (rec.get("user_text") or "").strip()
    if req:
        parts.append("原始需求：\n%s" % req[:max_chars])
    parts.append("请先用一两句话确认已完成到哪一步，再接着往下做；"
                 "已完成的部分不要重做。")
    return "\n".join(parts)

"""子 Agent 运行态落盘（2026-09-23）

为什么需要这个模块
──────────────────
主 Agent 的长任务有 runstate 做断点记录，但**子 Agent 完全没持久化**：
它跑的是同一个模型、同样的文件，deep 模式 25 轮，中间结论全在内存里。
服务崩溃 / 宿主回收进程时，子 Agent 的工作整段消失，主 Agent 续跑只能
从零重做这些（可能很贵的）子任务。

本模块把每个子 Agent 的"轻量断点"落盘：
  · 任务定义、模式、角色
  · 进度（第几轮 / 最大轮）
  · 最后一步动作 + 最近一段结论（模型最后在说什么）
  · 它的任务清单快照
刻意**不**存完整 transcript（和主 runstate 同哲学：中断时的上下文未必可信，
且完整 transcript 可能几十万字符、无界膨胀）。中间产物是结论，丢了重跑即可，
不必为它赌一份"可信的部分上下文"。

恢复哲学（与主 runstate 一致）
─────────────────────────
刻意不做"自动续跑"。续跑时这些检查点只作为**上下文**交给主 Agent / 用户：
"这些子任务已经做到 X，重新调用时从那里接着，而不是从零开始"。
由用户和模型决定要不要重跑，避免在错误前提上狂奔。

设计选择
────────
- 不侵入 subagent.py 的核心循环：只在每轮边界做轻量更新（节流 3 秒）。
- 原子写（tmp + replace）：断电/被杀不会留下半个 JSON。
- 落盘位置 data/runs/<conv>/subagents/<turn>__<scope>.json，与 runstate 同级，
  启动时随 runstate.scan_interrupted 一起把 running 标成 interrupted。
"""
import json
import os
import threading
import time

_LOCK = threading.Lock()
_THROTTLE_SEC = 3.0

# 与 runstate.RUNS_DIR 同源：data/runs/
RUNS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "runs")

STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_ERROR = "error"
STATUS_ABORTED = "aborted"
STATUS_INTERRUPTED = "interrupted"

# 正在运行的记录只存在内存里（跨进程无意义，重启后靠 scan_interrupted 兜底）
_LIVE = {}  # scope -> [rec, last_write_ts]


def _safe(s):
    return str(s).replace("..", "_").replace("/", "_").replace("\\", "_")


def _dir_for(conv_id):
    return os.path.join(RUNS_DIR, _safe(conv_id), "subagents")


def _path(conv_id, turn_id, scope):
    return os.path.join(_dir_for(conv_id),
                        "%s__%s.json" % (_safe(turn_id), _safe(scope)))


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


def start(conv_id, turn_id, scope, task, mode, agent, max_turns):
    """登记一个正在跑的子 Agent。必须立刻写盘 —— 不写就等于没记录。"""
    rec = {
        "scope": str(scope),
        "conv_id": str(conv_id),
        "turn_id": str(turn_id),
        "task": (task or "")[:2000],
        "mode": str(mode or ""),
        "agent": str(agent or ""),
        "status": STATUS_RUNNING,
        "turn": 0,
        "max_turns": int(max_turns or 0),
        "started_at": time.time(),
        "updated_at": time.time(),
        "last_action": "",
        "conclusion": "",
        "todos": [],
    }
    with _LOCK:
        _LIVE[str(scope)] = [rec, time.time()]
    _atomic_write(_path(conv_id, turn_id, scope), rec)
    return rec


def update(scope, conv_id, turn_id, turn=None, last_action=None,
           conclusion=None, todos=None, force=False):
    """在每个子 Agent 轮次边界刷新进度。节流写盘。"""
    with _LOCK:
        ent = _LIVE.get(str(scope))
        if not ent:
            return None
        rec, wts = ent
        if turn is not None:
            rec["turn"] = int(turn)
        if last_action is not None:
            rec["last_action"] = str(last_action)[:300]
        if conclusion is not None:
            # 只留尾部：模型最后在说什么是判断"做到哪"最有用的信号
            rec["conclusion"] = str(conclusion)[-600:]
        if todos is not None:
            rec["todos"] = todos
        rec["updated_at"] = time.time()
        if force or (rec["updated_at"] - wts) >= _THROTTLE_SEC:
            _atomic_write(_path(rec["conv_id"], rec["turn_id"], scope), rec)
            ent[1] = rec["updated_at"]
        return rec


def finish(scope, conv_id, turn_id, status, reason=""):
    """正常结束 / 被中断 / 报错，都要显式收尾。

    显式收尾过的记录不会被 scan_interrupted 误判成中断。
    收尾时保留已有的 turn/last_action/conclusion/todos 字段。
    """
    with _LOCK:
        ent = _LIVE.pop(str(scope), None)
    rec = ent[0] if ent else _read(_path(conv_id, turn_id, scope))
    if rec is None:
        return None
    rec["status"] = status
    rec["reason"] = str(reason)[:200]
    rec["finished_at"] = time.time()
    rec["updated_at"] = rec["finished_at"]
    _atomic_write(_path(conv_id, turn_id, scope), rec)
    return rec


def load(conv_id, turn_id, scope):
    return _read(_path(conv_id, turn_id, scope))


def list_for(conv_id, turn_id):
    """列出某主任务轮次下所有子 Agent 检查点（旧的在前）。"""
    d = _dir_for(conv_id)
    if not os.path.isdir(d):
        return []
    want = _safe(turn_id)
    out = []
    for fn in os.listdir(d):
        if not fn.endswith(".json"):
            continue
        if not fn.startswith(want + "__"):
            continue
        rec = _read(os.path.join(d, fn))
        if rec:
            out.append(rec)
    out.sort(key=lambda r: r.get("updated_at", 0))
    return out


def scan_interrupted(mark=True):
    """把上次进程留下的 running 子 Agent 检查点标成 interrupted（服务启动时调用）。

    服务一重启，上一进程里跑着的子 Agent 必然已经没了，所以凡是 status 仍是
    running 的一律算被中断。这一步不能省 —— 少了它，主任务 resume 时看不到
    "上次有个子任务没跑完、做到哪了"。
    """
    out = []
    if not os.path.isdir(RUNS_DIR):
        return out
    now = time.time()
    for cid in os.listdir(RUNS_DIR):
        d = os.path.join(RUNS_DIR, cid, "subagents")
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
                rec["reason"] = "服务重启，子任务未跑完"
                rec["finished_at"] = now
                rec["updated_at"] = now
                _atomic_write(p, rec)
            out.append(rec)
    return out


def prune(max_per_conv=50, max_age_days=7):
    """防无界增长：每个会话只留最近 N 个子任务检查点，超龄的直接删。

    检查点只是"事后查断点"用的，不是审计日志，留太多只会让 data/ 膨胀。
    （阈值比主 runstate 宽松，因为同一轮可能派发多个子 Agent。）
    """
    removed = 0
    if not os.path.isdir(RUNS_DIR):
        return removed
    now = time.time()
    cutoff = now - max_age_days * 86400
    for cid in os.listdir(RUNS_DIR):
        d = os.path.join(RUNS_DIR, cid, "subagents")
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


def summarize_for_resume(conv_id, turn_id, max_items=8):
    """把子任务的断点翻译成一段"续跑参考"，并入主任务的 resume_text。

    刻意只做"摆事实"：列出中断/已完成子任务的进度与结论片段，
    并给一句续跑建议（重新调用 SubAgent 时把已完成的进展写进 extra_context）。
    不替用户决定要不要重跑。
    """
    items = list_for(conv_id, turn_id)
    if not items:
        return ""
    lines = [
        "",
        "【本轮已派发的子任务断点（服务中断前）】",
        "以下子任务在服务崩溃/重启前正在运行或刚结束，续跑时"
        "可据此决定是否重跑、从哪接着：",
    ]
    shown = 0
    for r in items:
        if shown >= max_items:
            break
        st = r.get("status", "")
        t = int(r.get("turn", 0) or 0)
        mt = int(r.get("max_turns", 0) or 0)
        ag = r.get("agent") or "通用"
        task = (r.get("task") or "")[:120]
        act = (r.get("last_action") or "").strip()
        concl = (r.get("conclusion") or "").strip()
        todo = r.get("todos") or []
        done = sum(1 for x in todo if (x.get("status") == "completed"))
        bits = ["· [%s] 角色%s 第%d/%d轮：%s" % (st, ag, t, mt, task)]
        if act:
            bits.append("  最后一步：%s" % act)
        if concl:
            bits.append("  中断前结论片段：%s" % concl[-300:])
        if todo:
            undone = [x for x in todo if x.get("status") != "completed"]
            bits.append("  子任务清单：%d/%d 完成%s" % (
                done, len(todo),
                ("，未完成：%s" % "、".join(str(x.get("id")) for x in undone[:5]))
                if undone else "（全部完成）"))
        lines.append("\n".join(bits))
        shown += 1
    if len(items) > max_items:
        lines.append("…（还有 %d 个子任务断点未列出）" % (len(items) - max_items))
    lines.append(
        "续跑建议：对上述中断的子任务，重新调用 SubAgent 时把「已完成的进展」"
        "写进 extra_context，让它从断点接着做，而不是从零开始。")
    return "\n".join(lines)

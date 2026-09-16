# -*- coding: utf-8 -*-
"""定时任务（Automations）纯逻辑层：字段校验、到点判断、状态/历史持久化。

调度配置存 config.json 的 automations 数组（用户手编友好）；
运行状态（上次触发时间）与运行历史存 data/ 下独立文件，
避免易变数据写进 config，也避免重启后重复触发。

server.py 侧：automation_scheduler 每 30s tick 调 is_due()；
到点调 _spawn_automation()（AI→agent 新会话 / cmd→本地子进程）。"""
import json
import os
import re
import time

HISTORY_CAP = 20  # 每个任务保留最近 N 条运行记录

_DAILY_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def validate(autom):
    """新建/编辑字段校验。返回错误文案，通过返回 None。"""
    if not (autom.get("name") or "").strip():
        return "任务名称不能为空"
    kind = autom.get("kind") or "ai"
    if kind not in ("ai", "cmd"):
        return "任务类型必须是 ai 或 cmd"
    if kind == "ai" and not (autom.get("prompt") or "").strip():
        return "AI 任务必须填写提示词"
    if kind == "cmd" and not (autom.get("command") or "").strip():
        return "命令任务必须填写命令"
    has_interval = bool(autom.get("every_minutes"))
    has_daily = bool(autom.get("daily_at"))
    if has_interval == has_daily:
        return "计划必须二选一：每 N 分钟，或每天 HH:MM"
    if has_interval:
        try:
            if float(autom["every_minutes"]) <= 0:
                return "间隔分钟数必须大于 0"
        except (TypeError, ValueError):
            return "间隔分钟数必须是数字"
    if has_daily and not _DAILY_RE.match(str(autom["daily_at"]).strip()):
        return "每天时间格式必须是 HH:MM（如 09:30）"
    return None


def schedule_desc(autom):
    """给 UI 显示的中文计划描述。"""
    if autom.get("daily_at"):
        return "每天 " + str(autom["daily_at"]).strip()
    try:
        em = float(autom.get("every_minutes") or 60)
    except (TypeError, ValueError):
        em = 60
    if em >= 60 and em % 60 == 0:
        h = int(em // 60)
        return "每 %d 小时" % h if h > 1 else "每小时"
    if em == int(em):
        return "每 %d 分钟" % int(em)
    return "每 %s 分钟" % em


def is_due(autom, last_ts, now=None):
    """到点判断。daily 模式比较"今天的目标时刻是否已过且尚未触发"；
    interval 模式沿用旧语义：now - last >= every*60 - 1。"""
    now = now if now is not None else time.time()
    if autom.get("daily_at"):
        m = _DAILY_RE.match(str(autom["daily_at"]).strip())
        if not m:
            return False
        hh, mm = int(m.group(1)), int(m.group(2))
        lt = time.localtime(now)
        today_target = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))
        if now < today_target:
            return False
        return (last_ts or 0) < today_target
    try:
        every = float(autom.get("every_minutes") or 60) * 60
    except (TypeError, ValueError):
        every = 3600
    return now - (last_ts or 0) >= max(0, every - 1)


class _JsonFile(object):
    """通用 JSON 文件存取（原子替换写入，读失败静默回空）。"""

    def __init__(self, path):
        self.path = path
        self.data = {}
        self._load()

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                self.data = d
        except Exception:
            self.data = {}

    def _save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except Exception:
            pass


class StateStore(_JsonFile):
    """上次触发时间 {task_id: ts}。重启不重复触发。"""

    def get(self, key, default=0):
        try:
            v = self.data.get(key)
            return float(v) if v is not None else float(default)
        except (TypeError, ValueError):
            return float(default)

    def set(self, key, value):
        self.data[key] = value
        self._save()

    def pop(self, key):
        self.data.pop(key, None)
        self._save()


class HistoryStore(_JsonFile):
    """运行历史 {task_id: [{ts, ok, text, duration}]}，每任务截断到 cap 条。"""

    def __init__(self, path, cap=HISTORY_CAP):
        self.cap = cap
        _JsonFile.__init__(self, path)

    def append(self, key, ok, text, duration=0):
        entries = self.data.get(key) or []
        entries.append({
            "ts": time.time(),
            "ok": bool(ok),
            "text": str(text or "")[:600],
            "duration": round(float(duration or 0), 1),
        })
        self.data[key] = entries[-self.cap:]
        self._save()

    def get(self, key):
        return list(self.data.get(key) or [])

    def pop(self, key):
        self.data.pop(key, None)
        self._save()

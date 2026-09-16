# -*- coding: utf-8 -*-
"""定时任务纯逻辑测试：validate / schedule_desc / is_due / StateStore / HistoryStore。
不执行真实命令、不触碰真实 config/data（临时目录自建）。"""
import io
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agent import automation_store as st  # noqa: E402

ok = fail = 0

def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS " + name)
    else:
        fail += 1
        print("  [FAIL] " + name + ("   " + str(extra) if extra else ""))

print("== 1. validate 字段校验 ==")
check("缺名称拒绝", st.validate({"name": "", "kind": "ai", "prompt": "x", "every_minutes": 5}) is not None)
check("ai 缺提示词拒绝", st.validate({"name": "t", "kind": "ai", "prompt": " ", "every_minutes": 5}) is not None)
check("cmd 缺命令拒绝", st.validate({"name": "t", "kind": "cmd", "command": "", "every_minutes": 5}) is not None)
check("计划二选一：都没填拒绝", st.validate({"name": "t", "kind": "ai", "prompt": "x"}) is not None)
check("计划二选一：都填了拒绝", st.validate({"name": "t", "kind": "ai", "prompt": "x", "every_minutes": 5, "daily_at": "09:00"}) is not None)
check("非法 daily 格式拒绝", st.validate({"name": "t", "kind": "ai", "prompt": "x", "daily_at": "25:00"}) is not None)
check("非数字间隔拒绝", st.validate({"name": "t", "kind": "ai", "prompt": "x", "every_minutes": "abc"}) is not None)
check("合法 ai+interval 通过", st.validate({"name": "t", "kind": "ai", "prompt": "x", "every_minutes": 5}) is None)
check("合法 cmd+daily 通过", st.validate({"name": "t", "kind": "cmd", "command": "dir", "daily_at": "09:30"}) is None)
check("kind 非法拒绝", st.validate({"name": "t", "kind": "hack", "prompt": "x", "every_minutes": 5}) is not None)

print("== 2. schedule_desc ==")
check("60 分钟 = 每小时", st.schedule_desc({"every_minutes": 60}) == "每小时")
check("120 分钟 = 每 2 小时", st.schedule_desc({"every_minutes": 120}) == "每 2 小时")
check("30 分钟", st.schedule_desc({"every_minutes": 30}) == "每 30 分钟")
check("daily 显示", st.schedule_desc({"daily_at": "09:05"}) == "每天 09:05")
check("daily 优先于 interval", st.schedule_desc({"daily_at": "8:00", "every_minutes": 30}) == "每天 8:00")

print("== 3. is_due：interval ==")
now = time.time()
check("刚创建（last=now）不到点", not st.is_due({"every_minutes": 60}, now, now=now))
check("过了间隔到点", st.is_due({"every_minutes": 60}, now - 3600, now=now))
check("还没到间隔", not st.is_due({"every_minutes": 60}, now - 60, now=now))
check("从未跑过（last=0）立即到点", st.is_due({"every_minutes": 60}, 0, now=now))

print("== 4. is_due：daily ==")
lt = time.localtime(now)
today = (lt.tm_year, lt.tm_mon, lt.tm_mday)
t_0900 = time.mktime(today + (9, 0, 0, 0, 0, -1))
t_0905 = time.mktime(today + (9, 5, 0, 0, 0, -1))
t_0800 = time.mktime(today + (8, 0, 0, 0, 0, -1))
yesterday = t_0900 - 86400
d = {"daily_at": "09:00"}
check("09:05 且昨天跑过 → 到点", st.is_due(d, yesterday, now=t_0905))
check("09:05 且今天 09:05 刚跑过 → 不到点", not st.is_due(d, t_0905, now=t_0905))
check("09:05 且今天 09:05 前跑过 → 到点", st.is_due(d, t_0800, now=t_0905))
check("08:00 还没到 09:00 → 不到点", not st.is_due(d, yesterday, now=t_0800))
check("21:00 创建、daily 09:00、last=21:00 今天 → 不补跑", not st.is_due(d, time.mktime(today + (21, 0, 0, 0, 0, -1)), now=time.mktime(today + (21, 30, 0, 0, 0, -1))))
check("非法 daily 不到点", not st.is_due({"daily_at": "99:99"}, 0, now=now))

print("== 5. StateStore 持久化 ==")
tmp = tempfile.mkdtemp()
sp = os.path.join(tmp, "state.json")
ss = st.StateStore(sp)
ss.set("a", 123.5)
ss.set("b", 1)
check("内存读取", ss.get("a") == 123.5)
ss2 = st.StateStore(sp)
check("重载读取（持久化生效）", ss2.get("a") == 123.5)
check("缺 key 返回默认", ss2.get("zzz", 7) == 7)
ss2.pop("a")
check("pop 后不在", ss2.get("a", 0) == 0)

print("== 6. HistoryStore 截断 ==")
hp = os.path.join(tmp, "hist.json")
hs = st.HistoryStore(hp, cap=3)
for i in range(5):
    hs.append("t1", i % 2 == 0, "输出 %d" % i, 1.5)
check("cap 截断到 3 条", len(hs.get("t1")) == 3)
check("保留最近 3 条（含最后一条）", hs.get("t1")[-1]["text"] == "输出 4")
check("ok 标记正确（保留 i=2,3,4 → True/False/True）",
      hs.get("t1")[0]["ok"] is True and hs.get("t1")[1]["ok"] is False and hs.get("t1")[-1]["ok"] is True)
hs2 = st.HistoryStore(hp, cap=3)
check("重载读取", len(hs2.get("t1")) == 3)
hs2.pop("t1")
check("pop 清空", hs2.get("t1") == [])

print("\n结果: %d 通过 / %d 失败" % (ok, fail))
sys.exit(1 if fail else 0)

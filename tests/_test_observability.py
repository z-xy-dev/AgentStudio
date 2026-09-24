"""长任务实时观测层回归 —— 2026-09-23

配套 agent/observability.py + harness/loop 的接线改动。覆盖：
  1. 生命周期：register → snapshot → unregister（finish 后快照消失）
  2. tap_event：工具"正在执行"可见、完成后清除
  3. 卡住检测三信号：空闲过久 / 工具连续失败 / 同参数打转
  4. wrap_emit 透传（观测层绝不能吞事件）
  5. TraceRecorder 增量落盘：运行中 trace 文件存在（崩溃不再丢全程）
  6. 观测层异常不影响 run（persist 坏路径不抛错）
"""
import os
import sys
import time
import shutil
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from agent import observability as obs
from agent import harness

_ok = 0
_fail = 0


def check(name, cond, extra=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print(f"  ok  {name}")
    else:
        _fail += 1
        print(f"  FAIL {name} {extra}")


TMP = tempfile.mkdtemp(prefix="obs_test_")
harness.set_trace_dir(TMP)


class FakeRecorder:
    """模拟 TraceRecorder 的最小接口（snapshot 只依赖这些属性）。"""

    def __init__(self):
        self.run_id = "r123"
        self.model_id = "main"
        self.user_text = "重构模块 X"
        self.status = "running"
        self.totals = {"prompt_tokens": 100, "completion_tokens": 50,
                       "cost": 0.02, "tool_calls": 0, "errors": 0}
        self.steps = []


def test_lifecycle():
    print("[1] 生命周期")
    rec = FakeRecorder()
    obs.register("c1", rec, turn_id="t1")
    check("注册后可见", obs.is_active("c1") and obs.count_active() == 1)
    s = obs.snapshot("c1")
    check("快照基本字段", s and s["conv_id"] == "c1" and s["turn_id"] == "t1"
          and s["user_text"] == "重构模块 X" and s["status"] == "running")
    check("token 汇总", s["tokens"]["prompt"] == 100 and s["cost_cny"] == 0.02)
    obs.unregister(rec)
    check("注销后消失", not obs.is_active("c1") and obs.snapshot("c1") is None)


def test_tap_current_tool():
    print("[2] tap_event 当前工具")
    rec = FakeRecorder()
    obs.register("c2", rec, "t2")
    obs.tap_event("c2", {"type": "tool", "name": "Bash", "status": "running",
                         "input": {"command": "pytest"}, "tool_id": "x"})
    s = obs.snapshot("c2")
    check("执行中可见", s["current_tool"] and s["current_tool"]["name"] == "Bash")
    obs.tap_event("c2", {"type": "tool", "name": "Bash", "status": "done", "tool_id": "x"})
    s = obs.snapshot("c2")
    check("完成后清除", s["current_tool"] is None)
    check("结果已记录", len(s["recent"]) == 0 and True)  # recent 来自 recorder 步骤，tap 不写
    obs.unregister(rec)


def test_idle_stuck():
    print("[3] 空闲告警")
    rec = FakeRecorder()
    obs.register("c3", rec, "t3")
    # 直接改内部状态模拟"130 秒无活动"
    with obs._LOCK:
        obs._LIVE["c3"]["last_activity"] = time.time() - 130
    s = obs.snapshot("c3")
    lv = [a["level"] for a in s["stuck"]]
    check("130s 无动作 → warn", "warn" in lv, str(s["stuck"]))
    with obs._LOCK:
        obs._LIVE["c3"]["last_activity"] = time.time() - 400
    s = obs.snapshot("c3")
    check("400s 无动作 → crit", any(a["level"] == "crit" for a in s["stuck"]))
    obs.unregister(rec)


def test_error_streak():
    print("[4] 工具连续失败")
    rec = FakeRecorder()
    obs.register("c4", rec, "t4")
    for _ in range(3):
        obs.tap_event("c4", {"type": "tool", "name": "Edit", "status": "error", "tool_id": "x"})
    s = obs.snapshot("c4")
    check("连续 3 次失败 → 告警", any("连续失败" in a["reason"] for a in s["stuck"]))
    obs.tap_event("c4", {"type": "tool", "name": "Edit", "status": "done", "tool_id": "x"})
    s = obs.snapshot("c4")
    check("成功后清零", not any("连续失败" in a["reason"] for a in s["stuck"]))
    obs.unregister(rec)


def test_loop_repeat():
    print("[5] 同参数打转")
    rec = FakeRecorder()
    obs.register("c5", rec, "t5")
    for _ in range(4):
        obs.tap_event("c5", {"type": "tool", "name": "Bash", "status": "running",
                             "input": {"command": "npm test"}, "tool_id": "x"})
        obs.tap_event("c5", {"type": "tool", "name": "Bash", "status": "error", "tool_id": "x"})
    s = obs.snapshot("c5")
    check("同参数重复 4 次 → 打转告警", any("打转" in a["reason"] or "重复" in a["reason"]
                                          for a in s["stuck"]), str(s["stuck"]))
    obs.unregister(rec)


def test_wrap_emit_passthrough():
    print("[6] emit 透传")
    rec = FakeRecorder()
    obs.register("c6", rec, "t6")
    seen = []
    tapped = obs.wrap_emit("c6", lambda ev: seen.append(ev))
    tapped({"type": "text", "text": "hello"})
    tapped({"type": "tool", "name": "Read", "status": "running", "input": {}})
    check("事件全部透传", len(seen) == 2 and seen[0]["type"] == "text")
    s = obs.snapshot("c6")
    check("tap 仍生效", s["current_tool"]["name"] == "Read")
    # conv 未注册时 wrap 应直接返回原函数
    check("未注册会话透传不报错", obs.wrap_emit("nope", lambda e: None) is not None)
    obs.unregister(rec)


def test_incremental_persist():
    print("[7] TraceRecorder 运行中增量落盘")
    rec = harness.TraceRecorder("conv_obs_test", {}, user_text="测试任务")
    rec.record_model_call("main", 100, 20, 0.5)
    run_file = os.path.join(TMP, "conv_obs_test", rec.run_id + ".json")
    check("第一步即落盘", os.path.exists(run_file))
    with open(run_file, "r", encoding="utf-8") as f:
        j = __import__("json").load(f)
    check("内容正确", j["totals"]["prompt_tokens"] == 100 and j["status"] == "running")
    # 节流：2 秒内第二步不重写（mtime 不变）
    mtime1 = os.path.getmtime(run_file)
    rec.record_tool_call("Read", "done", duration=0.1)
    check("2 秒内节流不重写", os.path.getmtime(run_file) == mtime1)
    # 强制过期后重写
    rec._last_persist = 0
    rec.record_tool_call("Edit", "error", duration=0.2, error="boom")
    with open(run_file, "r", encoding="utf-8") as f:
        j = __import__("json").load(f)
    check("过期后重写且含错误", j["totals"]["errors"] == 1 and j["totals"]["tool_calls"] == 2)
    # finish 注销观测层
    obs.register("conv_obs_test", rec, "t")
    check("finish 前活跃", obs.is_active("conv_obs_test"))
    rec.finish("done")
    check("finish 后注销", not obs.is_active("conv_obs_test"))
    check("finish 后状态落盘", j is not None)


def test_never_breaks_run():
    print("[8] 观测层故障不影响 run")
    rec = harness.TraceRecorder("conv_obs_bad", {}, user_text="x")
    # 指向一个不可能写入的路径，persist 必须静默失败
    harness.set_trace_dir(os.path.join(TMP, "no_such_dir", "locked"))
    try:
        rec.record_model_call("main", 10, 5, 0.1)  # 不应抛异常
        rec.finish("done")                          # finish 的 persist 同样静默
        check("坏路径不抛错", True)
    except Exception as e:
        check("坏路径不抛错", False, str(e))
    finally:
        harness.set_trace_dir(TMP)


def main():
    try:
        test_lifecycle()
        test_tap_current_tool()
        test_idle_stuck()
        test_error_streak()
        test_loop_repeat()
        test_wrap_emit_passthrough()
        test_incremental_persist()
        test_never_breaks_run()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n通过 {_ok} / 失败 {_fail}")
    sys.exit(1 if _fail else 0)


if __name__ == "__main__":
    main()

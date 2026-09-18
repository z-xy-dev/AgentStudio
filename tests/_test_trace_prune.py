#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""回归：trace 保留策略（agent/harness.py 的 prune_traces）。

背景：trace 只写不清会无限增长（本机两周攒了 1153 个 run / ~30MB，其中 93%
是测试残留）。prune_traces 按"保留最新"裁剪，并有单会话 + 全局双层上限。

安全约定（务必遵守）：
  - 全部操作在临时沙盒目录里，**绝不碰真实的 data/traces/**。
  - 测试入口把 harness._TRACE_DIR 指向沙盒，结束后 atexit 自清理。
"""
import atexit
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import harness as H  # noqa: E402

PASS = FAIL = 0


def check(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok] " + msg)
    else:
        FAIL += 1
        print("  [FAIL] " + msg)


def _write_run(root, conv, run_id, age_sec):
    """在 <root>/<conv>/<run_id>.json 落一个 trace，mtime 设为 now-age_sec。"""
    d = os.path.join(root, conv)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, run_id + ".json")
    with open(p, "w", encoding="utf-8") as f:
        f.write('{"run_id": "%s"}' % run_id)
    t = time.time() - age_sec
    os.utime(p, (t, t))
    return p


def main():
    sandbox = tempfile.mkdtemp(prefix="_tmp_trace_prune_")
    atexit.register(lambda: shutil.rmtree(sandbox, ignore_errors=True))

    # 把 harness 的 trace 根指向沙盒（关键：不碰真实 data/traces）
    H.set_trace_dir(sandbox)

    # ── 1. 单会话上限：保留最新 ─────────────────────────────────────
    conv = "convA"
    for i in range(12):
        # age 越小越新：i=11 最新
        _write_run(sandbox, conv, "run%02d" % i, age_sec=(12 - i) * 100)
    n = H.prune_traces(max_runs_per_conv=5, max_total_runs=0)
    left = sorted(f[:-5] for f in os.listdir(os.path.join(sandbox, conv)))
    check(n == 7, "单会话上限：删除 7 个（期望 7，实际 %d）" % n)
    check(len(left) == 5, "单会话上限：剩 5 个（实际 %d）" % len(left))
    check(left == ["run07", "run08", "run09", "run10", "run11"],
          "单会话上限：留下的正是最新 5 个（实际 %s）" % left)

    # ── 2. keep_conv_ids 保护：活动会话永不被删 ─────────────────────
    # 注意：本次调用 max_runs_per_conv=3 会把上一节的 convA（剩 5 个）再裁到 3，
    # 即删 2 个；而 activeConv 在 keep 列表里，必须一个不少。
    for i in range(10):
        _write_run(sandbox, "activeConv", "a%02d" % i, age_sec=10)
    n2 = H.prune_traces(max_runs_per_conv=3, max_total_runs=0, keep_conv_ids=["activeConv"])
    kept = os.listdir(os.path.join(sandbox, "activeConv"))
    convA_left = os.listdir(os.path.join(sandbox, conv))
    check(n2 == 2, "keep 保护：只裁非 keep 的 convA（删 %d 期望 2）" % n2)
    check(len(kept) == 10, "keep 保护：活动会话 10 个全留（实际 %d）" % len(kept))
    check(len(convA_left) == 3, "非 keep 会话按上限裁到 3（实际 %d）" % len(convA_left))

    # ── 3. 全局上限：跨会话按 mtime 裁最老 ───────────────────────────
    sb2 = tempfile.mkdtemp(prefix="_tmp_trace_prune2_")
    atexit.register(lambda: shutil.rmtree(sb2, ignore_errors=True))
    H.set_trace_dir(sb2)
    for c in ("c1", "c2", "c3"):
        for i in range(5):
            _write_run(sb2, c, "%s_%02d" % (c, i), age_sec=(5 - i) * 10 + {"c1": 300, "c2": 0, "c3": 0}[c])
    n3 = H.prune_traces(max_runs_per_conv=0, max_total_runs=6)
    total = sum(len(os.listdir(os.path.join(sb2, c))) for c in os.listdir(sb2))
    check(n3 == 9, "全局上限：删 9 个（期望 15-6=9，实际 %d）" % n3)
    check(total == 6, "全局上限：总数收敛到 6（实际 %d）" % total)

    # ── 3b. 回归：keep 会话在【全局上限】下也必须存活 ────────────────
    # 曾经的 bug：全局裁剪的候选集包含了 keep 会话的 trace，导致活动会话
    # 里较老的轨迹被连带删掉（真实场景=正在写的 run 被自己的剪枝删掉）。
    sb2b = tempfile.mkdtemp(prefix="_tmp_trace_prune2b_")
    atexit.register(lambda: shutil.rmtree(sb2b, ignore_errors=True))
    H.set_trace_dir(sb2b)
    for i in range(5):                       # keep 会话：故意做成最老的
        _write_run(sb2b, "active", "old%02d" % i, age_sec=10000 + i)
    for i in range(10):                      # 其它会话：最新
        _write_run(sb2b, "other", "new%02d" % i, age_sec=i)
    n3b = H.prune_traces(max_runs_per_conv=0, max_total_runs=6, keep_conv_ids=["active"])
    act_left = os.listdir(os.path.join(sb2b, "active"))
    oth_left = os.listdir(os.path.join(sb2b, "other"))
    check(len(act_left) == 5, "全局裁剪不误删 keep 会话（active 应留 5，实际 %d）" % len(act_left))
    check(len(oth_left) == 6, "全局裁剪在非 keep 会话上生效（other 应=6，实际 %d）" % len(oth_left))
    check(n3b == 4, "全局裁剪删除数正确（期望 4，实际 %d）" % n3b)

    # ── 3c. keep 会话即使自身超限也不删（绝对保护）─────────────────
    sb2c = tempfile.mkdtemp(prefix="_tmp_trace_prune2c_")
    atexit.register(lambda: shutil.rmtree(sb2c, ignore_errors=True))
    H.set_trace_dir(sb2c)
    for i in range(9):
        _write_run(sb2c, "busy", "b%02d" % i, age_sec=i)
    n3c = H.prune_traces(max_runs_per_conv=3, max_total_runs=3, keep_conv_ids=["busy"])
    check(n3c == 0, "keep 会话自身超限也不删（期望 0，实际 %d）" % n3c)
    check(len(os.listdir(os.path.join(sb2c, "busy"))) == 9, "keep 会话 9 个完整保留")

    # ── 3d. keep_run_ids 只保护单个 run，不豁免整个会话 ──────────────
    # 这是 persist() 用的模式：保护"正在写的这一次"，但不让会话逃避上限。
    sb2d = tempfile.mkdtemp(prefix="_tmp_trace_prune2d_")
    atexit.register(lambda: shutil.rmtree(sb2d, ignore_errors=True))
    H.set_trace_dir(sb2d)
    for i in range(10):
        _write_run(sb2d, "cur", "r%02d" % i, age_sec=(10 - i))   # r00 最老
    n3d = H.prune_traces(max_runs_per_conv=3, max_total_runs=0,
                         keep_run_ids=["r00"])   # 点名保护最老那个
    left = sorted(f[:-5] for f in os.listdir(os.path.join(sb2d, "cur")))
    check("r00" in left, "keep_run_ids 保护的老 run 存活（实际 %s）" % left)
    check(len(left) == 3, "keep_run_ids 不豁免整个会话（应裁到 3，实际 %d）" % len(left))

    # ── 3e. 惰性剪枝端到端：写入超上限后，稳态收敛且峰值有界 ─────────
    # 惰性触发（每 _PRUNE_EVERY 次写剪一次）意味着峰值 = 上限 + (_PRUNE_EVERY-1)，
    # 但绝对不会无界增长 —— 这是本功能要保证的核心性质。
    sb2e = tempfile.mkdtemp(prefix="_tmp_trace_prune2e_")
    atexit.register(lambda: shutil.rmtree(sb2e, ignore_errors=True))
    H.set_trace_dir(sb2e)
    H._write_count = 0
    cfg = {"agent": {"trace_max_runs_per_conv": 8, "trace_max_total_runs": 0}}
    peak = 0
    for i in range(200):
        r = H.TraceRecorder("live", cfg, user_text="u%d" % i)
        r.finish("done")
        n = len([f for f in os.listdir(os.path.join(sb2e, "live")) if f.endswith(".json")])
        peak = max(peak, n)
    final = len([f for f in os.listdir(os.path.join(sb2e, "live")) if f.endswith(".json")])
    bound = 8 + (H._PRUNE_EVERY - 1)
    check(final == 8, "惰性剪枝：终值收敛到上限（实际 %d）" % final)
    check(peak <= bound, "惰性剪枝：峰值有界 <= %d（实际 %d）" % (bound, peak))
    check(peak > 8, "惰性剪枝：确实是惰性（峰值 %d 高于上限，符合预期）" % peak)

    # ── 4. 边界：0/负数 = 不限制；空目录不炸 ─────────────────────────
    sb3 = tempfile.mkdtemp(prefix="_tmp_trace_prune3_")
    atexit.register(lambda: shutil.rmtree(sb3, ignore_errors=True))
    H.set_trace_dir(sb3)
    for i in range(8):
        _write_run(sb3, "z", "z%02d" % i, age_sec=i)
    n4 = H.prune_traces(max_runs_per_conv=0, max_total_runs=0)
    check(n4 == 0, "0=不限制：无删除（实际 %d）" % n4)
    n5 = H.prune_traces(max_runs_per_conv=-1, max_total_runs=-5)
    check(n5 == 0, "负数=不限制：无删除（实际 %d）" % n5)
    H.set_trace_dir(os.path.join(sb3, "not", "exist"))
    n6 = H.prune_traces(max_runs_per_conv=1, max_total_runs=1)
    check(n6 == 0, "目录不存在：返回 0 不抛异常（实际 %d）" % n6)

    # ── 5. 只删 .json，其它文件不动 ──────────────────────────────────
    sb4 = tempfile.mkdtemp(prefix="_tmp_trace_prune4_")
    atexit.register(lambda: shutil.rmtree(sb4, ignore_errors=True))
    H.set_trace_dir(sb4)
    for i in range(6):
        _write_run(sb4, "only", "o%02d" % i, age_sec=i)
    stray = os.path.join(sb4, "only", "keepme.txt")
    with open(stray, "w", encoding="utf-8") as f:
        f.write("not a trace")
    H.prune_traces(max_runs_per_conv=2, max_total_runs=0)
    check(os.path.isfile(stray), "非 .json 文件不被删")
    check(os.path.isdir(os.path.join(sb4, "only")), "会话目录本身不被删")

    # ── 6. _as_int 显式解析（bool 陷阱防护）─────────────────────────
    check(H._as_int("false", 9) == 9, "_as_int('false') 回退默认（不变成 bool 真值）")
    check(H._as_int(True, 9) == 1, "_as_int(True) == 1")
    check(H._as_int("200", 9) == 200, "_as_int('200') == 200")

    # ── 7. 配置读取：prune_from_config 走 config.agent ───────────────
    sb5 = tempfile.mkdtemp(prefix="_tmp_trace_prune5_")
    atexit.register(lambda: shutil.rmtree(sb5, ignore_errors=True))
    H.set_trace_dir(sb5)
    for i in range(10):
        _write_run(sb5, "cfg", "k%02d" % i, age_sec=i)
    n7 = H.prune_from_config({"agent": {"trace_max_runs_per_conv": 4, "trace_max_total_runs": 0}})
    check(n7 == 6, "prune_from_config 生效（删 %d 期望 6）" % n7)

    # 复位：把 trace 根指回真实目录，避免影响同进程后续测试
    H.set_trace_dir(os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "traces"))

    print("\n结果: %d 通过 / %d 失败" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

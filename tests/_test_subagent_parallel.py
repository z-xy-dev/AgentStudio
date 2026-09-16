# -*- coding: utf-8 -*-
"""SubAgent 并行执行。

只测「哪些该并行」的判定 + 并发执行器本身，不跑真实模型。
"""
import os
import sys
import time

# 以本文件所在目录为项目根（仓库可被 clone 到任意路径）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import loop

ok = fail = 0

def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS  " + name)
    else:
        fail += 1
        print("  FAIL  " + name + ("  -> " + str(extra) if extra else ""))

def tc(tid, name, args):
    return {"id": tid, "function": {"name": name, "arguments": "{}"}}

def prep(entries):
    """entries: {tid: (name, args, allowed)}"""
    return {
        tid: {"name": n, "args": a, "allowed": al, "cat": "exec",
              "pre_contents": {}, "cp_id": None}
        for tid, (n, a, al) in entries.items()
    }

print("== 1. 并行准入判定 ==")
# 只有 1 个 SubAgent —— 没必要开线程
tcs = [tc("t1", "SubAgent", {"task": "a"})]
p = prep({"t1": ("SubAgent", {"task": "a"}, True)})
check("单个 SubAgent 不并行", loop._plan_parallel_subagents(tcs, p, {}) == set())

# 2 个都没指定 focus_files —— 可以并行
tcs = [tc("t1", "SubAgent", {"task": "a"}), tc("t2", "SubAgent", {"task": "b"})]
p = prep({"t1": ("SubAgent", {"task": "a"}, True), "t2": ("SubAgent", {"task": "b"}, True)})
check("两个无关注文件的 SubAgent 可并行",
      loop._plan_parallel_subagents(tcs, p, {}) == {"t1", "t2"})

# focus_files 有交集 —— 必须串行（两个子 agent 抢同一个文件）
p = prep({"t1": ("SubAgent", {"task": "a", "focus_files": ["x.py", "y.py"]}, True),
          "t2": ("SubAgent", {"task": "b", "focus_files": ["y.py", "z.py"]}, True)})
check("★ 关注文件重叠 → 整批退化为串行",
      loop._plan_parallel_subagents(tcs, p, {}) == set())

# focus_files 无交集 —— 可以并行
p = prep({"t1": ("SubAgent", {"task": "a", "focus_files": ["x.py"]}, True),
          "t2": ("SubAgent", {"task": "b", "focus_files": ["z.py"]}, True)})
check("关注文件不重叠 → 可并行",
      loop._plan_parallel_subagents(tcs, p, {}) == {"t1", "t2"})

# 路径分隔符不同但指向同一文件 —— 也要判成重叠
p = prep({"t1": ("SubAgent", {"task": "a", "focus_files": ["a\\b.py"]}, True),
          "t2": ("SubAgent", {"task": "b", "focus_files": ["a/b.py"]}, True)})
check("反斜杠/正斜杠视为同一文件（判成重叠）",
      loop._plan_parallel_subagents(tcs, p, {}) == set())

# 未通过权限检查的排除掉
p = prep({"t1": ("SubAgent", {"task": "a"}, True), "t2": ("SubAgent", {"task": "b"}, False)})
check("未授权的那个被排除（剩 1 个 → 不并行）",
      loop._plan_parallel_subagents(tcs, p, {}) == set())

# 混入别的工具不影响
p = prep({"t1": ("SubAgent", {"task": "a"}, True),
          "t2": ("SubAgent", {"task": "b"}, True),
          "t3": ("Edit", {"path": "a.py"}, True)})
tcs3 = tcs + [tc("t3", "Edit", {"path": "a.py"})]
check("非 SubAgent 工具不入选",
      loop._plan_parallel_subagents(tcs3, p, {}) == {"t1", "t2"})

# 开关可关
p = prep({"t1": ("SubAgent", {"task": "a"}, True), "t2": ("SubAgent", {"task": "b"}, True)})
check("enabled=False 时全部串行",
      loop._plan_parallel_subagents(tcs, p, {}, enabled=False) == set())

print("\n== 2. 并发执行器 ==")
_orig_execute = loop.toolmod.execute
_calls = []

class _FakeToolMod:
    """用可控假实现替换 tools.execute：记录调用、可抛异常、可 sleep。"""

    @staticmethod
    def execute(name, args, ctx=None):
        _calls.append((name, args, (ctx or {}).get("tool_id")))
        if args.get("_boom"):
            raise RuntimeError("子 Agent 内部炸了")
        time.sleep(args.get("_sleep", 0))
        return "[SubAgent] 完成: " + str(args.get("task", "")), []

loop.toolmod = _FakeToolMod
try:
    jobs = [("t1", "SubAgent", {"task": "a", "_sleep": 0.25}),
            ("t2", "SubAgent", {"task": "b", "_sleep": 0.25}),
            ("t3", "SubAgent", {"task": "c", "_sleep": 0.25})]
    t0 = time.time()
    res = loop.execute_tools_parallel(jobs, {"emit": lambda e: None}, max_workers=4)
    dt = time.time() - t0
    check("3 个任务全部有结果", len(res) == 3, res.keys())
    check("★ 确实并发（3×0.25s 串行需 0.75s，实测 %.2fs）" % dt, dt < 0.55, "dt=%.2f" % dt)
    check("结果按 tool_call_id 索引", res["t1"][0] == "[SubAgent] 完成: a", res["t1"][0])
    check("ok 标记为真", all(v[2] for v in res.values()))

    # 每个 job 拿到自己的 tool_id（SubAgent 要靠它 emit 事件）
    ids = sorted(str(c[2]) for c in _calls)
    check("每个 job 注入了自己的 tool_id", ids == ["t1", "t2", "t3"], ids)

    # 异常隔离
    _calls.clear()
    jobs2 = [("t1", "SubAgent", {"task": "a"}),
             ("t2", "SubAgent", {"task": "b", "_boom": True})]
    res2 = loop.execute_tools_parallel(jobs2, {"emit": lambda e: None}, max_workers=2)
    check("单个任务抛异常不影响其它任务", res2["t1"][2] is True, res2.get("t1"))
    check("失败任务 ok=False", res2["t2"][2] is False, res2.get("t2"))
    check("失败任务返回错误文本（不是裸异常）",
          "SubAgent" in res2["t2"][0] and "炸了" in res2["t2"][0], res2["t2"][0][:80])

    # 顺序回填：as_completed 是乱序的，但主循环按 tool_calls 顺序取，结果顺序必须一致
    jobs3 = [("t1", "SubAgent", {"task": "第一"}),
             ("t2", "SubAgent", {"task": "第二"}),
             ("t3", "SubAgent", {"task": "第三"})]
    res3 = loop.execute_tools_parallel(jobs3, {"emit": lambda e: None}, max_workers=3)
    ordered = [res3[tid][0] for tid, _, _ in jobs3]
    check("按 tool_calls 原顺序取回结果（回填不会串行）",
          ordered == ["[SubAgent] 完成: 第一", "[SubAgent] 完成: 第二", "[SubAgent] 完成: 第三"],
          ordered)

    check("空 jobs 返回空 dict", loop.execute_tools_parallel([], {}) == {})
finally:
    loop.toolmod = _orig_execute

print("\n== 3. 旧名兼容 ==")
check("execute_writes_parallel 仍可用（别名）",
      loop.execute_writes_parallel is loop.execute_tools_parallel)

print("\n结果: %d 通过 / %d 失败" % (ok, fail))
sys.exit(1 if fail else 0)

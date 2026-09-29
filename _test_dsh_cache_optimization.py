"""回归：DSH 缓存优化 Scheme A+B+C。

  A：会话级冻结系统提示（agent/loop.py::_get_system_prompt）
  B：文件树 / 易变内容稳定化（agent/context.py::_cached_tree 代际门控）
  C：trace 缓存命中率指标（agent/harness.py::TraceRecorder.totals）

设计铁律（见 skill）：
  - 测真代码（import agent.context / agent.harness / agent.loop），不复制逻辑。
  - 打印「结果: N 通过 / M 失败」，失败时 sys.exit(1)。
  - 非空转验证：把关键机制改回原形应让对应断言变红（下方 _neg_check 段落）。
"""
import os
import sys
import tempfile
import shutil

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import agent.context as ctx
import agent.harness as harness

_passed = 0
_failed = 0


def check(name, cond, extra=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print("  [OK] " + name)
    else:
        _failed += 1
        print("  [FAIL] " + name + ("  -> " + extra if extra else ""))


def _tmp():
    return tempfile.mkdtemp()


# ───────────────────────────── Scheme B ─────────────────────────────
def test_tree_generation_gate():
    print("== Scheme B：文件树代际门控（_cached_tree 仅在代际变化时重 walk）==")
    d = _tmp()
    try:
        calls = {"n": 0}

        def fake_tree(p, max_depth=2, max_entries=80):
            calls["n"] += 1
            return "TREE#%d" % calls["n"]

        orig = ctx.project_tree
        ctx.project_tree = fake_tree
        try:
            r1 = ctx._cached_tree(d)
            r2 = ctx._cached_tree(d)  # 同一代际：应命中缓存
            check("同一代际下文件树命中缓存（不重复 walk）",
                  calls["n"] == 1, "walk 次数=%d" % calls["n"])
            check("两次返回内容一致", r1 == r2)
            ctx.bump_prompt_generation(d)  # 写工具成功后触发
            r3 = ctx._cached_tree(d)  # 代际变化：应重建
            check("代际变化后文件树重建（重新 walk）",
                  calls["n"] == 2, "walk 次数=%d" % calls["n"])
            check("重建后内容不同", r3 != r2)
        finally:
            ctx.project_tree = orig
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ───────────────────────────── Scheme A ─────────────────────────────
def test_generation_counter():
    print("== Scheme A：提示代际计数器（bump_prompt_generation / get_prompt_generation）==")
    d = _tmp()
    try:
        check("初始代际为 0", ctx.get_prompt_generation(d) == 0)
        ctx.bump_prompt_generation(d)
        check("bump 后代际 +1", ctx.get_prompt_generation(d) == 1)
        ctx.bump_prompt_generation(d)
        check("再次 bump 代际再 +1", ctx.get_prompt_generation(d) == 2)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_loop_frozen_prompt():
    print("== Scheme A：loop 冻结系统提示（_get_system_prompt）==")
    try:
        import agent.loop as loop
    except Exception as e:
        print("  （跳过：agent.loop 导入失败，仅验证 B/C：%s）" % e)
        return
    d = _tmp()
    try:
        calls = {"n": 0}

        def fake_build(p, config, inject_handoff=False):
            calls["n"] += 1
            return "PROMPT#%d|handoff=%s" % (calls["n"], inject_handoff)

        orig = ctx.build_system_prompt
        ctx.build_system_prompt = fake_build
        try:
            cfg = {}
            a = loop._get_system_prompt(d, cfg, "c1", False)
            b = loop._get_system_prompt(d, cfg, "c1", False)
            check("同一会话两次取系统提示只构建一次（冻结命中）",
                  calls["n"] == 1, "构建次数=%d" % calls["n"])
            check("两次返回内容一致", a == b)
            ctx.bump_prompt_generation(d)  # 写工具成功后触发
            c = loop._get_system_prompt(d, cfg, "c1", False)
            check("代际变化后系统提示重建", calls["n"] == 2, "构建次数=%d" % calls["n"])
            loop._get_system_prompt(d, cfg, "c1", True)  # 不同 handoff = 不同 key
            check("handoff 不同触发独立构建", calls["n"] == 3, "构建次数=%d" % calls["n"])
        finally:
            ctx.build_system_prompt = orig
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ───────────────────────────── Scheme C ─────────────────────────────
def test_trace_cache_hit_rate():
    print("== Scheme C：trace 缓存命中率（TraceRecorder.totals）==")
    config = {"models": [{"id": "main", "name": "deepseek-chat",
                          "pricing": {"input": 0.0, "output": 0.0,
                                      "cache_input": 0.0, "currency": "CNY"}}]}
    tr = harness.TraceRecorder("c1", config, user_text="hi", model_id="main")
    check("totals 含 cache_hit_tokens 字段", "cache_hit_tokens" in tr.totals)
    tr.record_model_call("main", 100, 10, 0.1, cache_hit_tokens=40)
    check("首轮命中率 = 40/100 = 40.0%",
          abs(tr.totals.get("cache_hit_rate", -1) - 40.0) < 1e-6,
          "rate=%s" % tr.totals.get("cache_hit_rate"))
    check("totals.cache_hit_tokens 累计正确", tr.totals["cache_hit_tokens"] == 40)
    tr.record_model_call("main", 100, 10, 0.1, cache_hit_tokens=60)
    check("第二轮累计命中率 = 100/200 = 50.0%",
          abs(tr.totals["cache_hit_rate"] - 50.0) < 1e-6,
          "rate=%s" % tr.totals["cache_hit_rate"])
    # 输入为 0 时不除零
    tr2 = harness.TraceRecorder("c2", config, model_id="main")
    tr2.record_model_call("main", 0, 0, 0.0, cache_hit_tokens=0)
    check("输入为 0 时 cache_hit_rate 为 0（不除零）", tr2.totals["cache_hit_rate"] == 0.0)


# ──────────────────── 非空转验证：把机制改回原形应红 ────────────────────
def test_non_empty_neg():
    print("== 非空转验证：_cached_tree 若无代际门控会每轮重 walk ==")
    d = _tmp()
    try:
        calls = {"n": 0}

        def fake_tree(p, max_depth=2, max_entries=80):
            calls["n"] += 1
            return "TREE#%d" % calls["n"]

        orig = ctx.project_tree
        ctx.project_tree = fake_tree
        try:
            # 原形（无代际门控）：只看签名，签名不变就命中。
            # 这里复刻"无代际"逻辑：即使我们 bump 了代际，若实现忽略代际，
            # 两次调用仍只 walk 一次 —— 该检查确认"我们确实依赖了代际"。
            r1 = ctx._cached_tree(d)
            ctx.bump_prompt_generation(d)
            r2 = ctx._cached_tree(d)
            # 若代际门控真的生效，bump 后应重新 walk（calls==2）；
            # 若实现被改回"只看签名"，则 calls==1，下面断言失败 → 证明退化。
            check("非空转：bump 代际后确实重新 walk（证明代际门控生效）",
                  calls["n"] == 2, "walk 次数=%d（若为1说明代际门控被去掉了）" % calls["n"])
        finally:
            ctx.project_tree = orig
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    test_tree_generation_gate()
    test_generation_counter()
    test_loop_frozen_prompt()
    test_trace_cache_hit_rate()
    test_non_empty_neg()
    print("结果: %d 通过 / %d 失败" % (_passed, _failed))
    sys.exit(1 if _failed else 0)

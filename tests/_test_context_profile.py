"""上下文模式开关回归测试（2026-09-26 初版，2026-09-26 修复默认值）。

验证：
  1. _resolve_context_profile：large_project / short_task 命中预设；
     缺失 / 非法 → 退回默认预设（short_task，省 token）。
  2. _profile_effective：显式单项配置 > profile 预设 > 默认。
  3. _resolve_context_budget 按 profile 比例区分预算（large > short > 默认）。
  4. 显式 ratio / top_k 覆盖 profile 预设（微调优先）。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import agent.loop as L  # noqa: E402


def build_agent_cfg(profile=None, ratio=None, top_k=None):
    cfg = {}
    if profile is not None:
        cfg["context_profile"] = profile
    if ratio is not None:
        cfg["context_window_ratio"] = ratio
    if top_k is not None:
        cfg["auto_context_top_k"] = top_k
    return cfg


def test_resolver():
    # 显式指定 profile → 命中对应预设
    n, p = L._resolve_context_profile(build_agent_cfg("large_project"))
    assert n == "large_project" and p["context_window_ratio"] == 0.85 \
        and p["auto_context_top_k"] == 8, (n, p)
    n, p = L._resolve_context_profile(build_agent_cfg("short_task"))
    assert n == "short_task" and p["context_window_ratio"] == 0.55 \
        and p["auto_context_top_k"] == 3, (n, p)
    # 未配置 / 非法 profile → 退回默认预设（short_task）
    n_default, p_default = L._resolve_context_profile(build_agent_cfg(None))
    assert n_default == L.DEFAULT_CONTEXT_PROFILE == "short_task"
    assert p_default["context_window_ratio"] == 0.55
    assert p_default["auto_context_top_k"] == 3
    n_bogus, p_bogus = L._resolve_context_profile(build_agent_cfg("bogus"))
    assert n_bogus == "short_task" and p_bogus["context_window_ratio"] == 0.55
    print("[ok] _resolve_context_profile：显式命中 + 缺省回退默认（short_task）")


def test_profile_effective():
    # 1. 只有 profile → 用 profile 值
    r = L._profile_effective(build_agent_cfg("large_project"),
                             "context_window_ratio")
    assert r == 0.85, r

    # 2. 显式配置 + profile → 显式配置优先（微调）
    r = L._profile_effective(build_agent_cfg("large_project", ratio=0.7),
                             "context_window_ratio")
    assert r == 0.7, r  # 显式 0.7 覆盖 profile 的 0.85

    # 3. 啥都没配 → 用默认预设
    r = L._profile_effective(build_agent_cfg(None), "context_window_ratio")
    assert r == 0.55, r  # 默认 short_task

    # 4. fallback 参数生效（key 在预设里没有时）
    r = L._profile_effective(build_agent_cfg("short_task"), "nonexistent_key", 42)
    assert r == 42, r

    # 5. auto_context_top_k 也走同一套优先级
    k = L._profile_effective(build_agent_cfg("large_project"),
                             "auto_context_top_k")
    assert k == 8, k
    k = L._profile_effective(build_agent_cfg("short_task", top_k=10),
                             "auto_context_top_k")
    assert k == 10, k  # 显式 top_k 覆盖 profile
    print("[ok] _profile_effective：显式 > profile > 默认，优先级正确")


def test_budget_profile():
    b_lp = L._resolve_context_budget(build_agent_cfg("large_project"), {}, model_id=None)
    b_st = L._resolve_context_budget(build_agent_cfg("short_task"), {}, model_id=None)
    b_default = L._resolve_context_budget(build_agent_cfg(None), {}, model_id=None)
    assert b_lp > b_st, (b_lp, b_st)
    assert abs(b_lp / b_st - (0.85 / 0.55)) < 0.02, (b_lp, b_st)
    # 默认 = short_task（省 token）
    assert abs(b_default - b_st) < 100, (b_default, b_st)
    print("[ok] 预算按 profile 区分（large>short=默认）lp=%s st=%s default=%s"
          % (b_lp, b_st, b_default))


def test_budget_explicit_override():
    # 显式 ratio 覆盖 profile（大项目 profile + 显式 0.3 → 预算按 0.3 算）
    b = L._resolve_context_budget(
        build_agent_cfg("large_project", ratio=0.3), {}, model_id=None)
    assert abs(b - 60000) < 1000, b  # 200K × 0.3 = 60K
    print("[ok] 显式 ratio 覆盖 profile（large+0.3→%s）" % b)


if __name__ == "__main__":
    test_resolver()
    test_profile_effective()
    test_budget_profile()
    test_budget_explicit_override()
    print("\nALL PASS")

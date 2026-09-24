"""BackgroundCompactor 单元测试：异步预压缩 + 兼容性校验。

验证：
1. 在预压缩区间（75%~100%）正确启动后台压缩
2. 在预算区间外不启动
3. 后台结果就绪时 try_get_result 返回正确结果
4. 消息被修改后兼容性校验失败 → 回退 None
5. is_running 正确反映线程状态
"""
import sys, os, time, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.loop import BackgroundCompactor, _context_tokens


def _make_msg(role, content):
    return {"role": role, "content": content}

def _make_messages(n, overhead=0):
    """构造 n 条消息，总 token 约 n*100。"""
    msgs = [_make_msg("system", "system prompt")]
    for i in range(n):
        msgs.append(_make_msg("user", f"消息 {i} " * 20))
    return msgs

# ── 假的 compress_fn：不调 LLM，直接返回摘要 ──
def _fake_compress_fn(old, prov_cfg, max_tokens, emit, abort_check,
                      project_dir="", conv_id=""):
    # 模拟耗时
    time.sleep(0.05)
    return f"[摘要] 压缩了 {len(old)} 条消息"

def _failing_compress_fn(old, prov_cfg, max_tokens, emit, abort_check,
                         project_dir="", conv_id=""):
    time.sleep(0.05)
    raise Exception("LLM error")

def _empty_compress_fn(old, prov_cfg, max_tokens, emit, abort_check,
                       project_dir="", conv_id=""):
    return ""


def test_no_start_below_threshold():
    """预算 75% 以下不启动。"""
    bc = BackgroundCompactor()
    msgs = _make_messages(20)
    overhead = 500
    budget = _context_tokens(msgs, overhead) + 100000  # 远大于当前
    started = bc.try_start(msgs, _fake_compress_fn, {}, None, None,
                           "", "", overhead, budget, pre_ratio=0.75)
    assert not started, "不应在 75% 以下启动"
    assert not bc.is_running

def test_no_start_above_budget():
    """已超预算时不启动（该让 enforce_context_budget 同步处理）。"""
    bc = BackgroundCompactor()
    msgs = _make_messages(50)
    overhead = 0
    budget = 100  # 极小预算，current 必然 > budget
    started = bc.try_start(msgs, _fake_compress_fn, {}, None, None,
                           "", "", overhead, budget, pre_ratio=0.75)
    assert not started, "不应在已超预算时启动"

def test_starts_in_pre_compress_zone():
    """75%~100% 区间正确启动。"""
    bc = BackgroundCompactor()
    msgs = _make_messages(50)
    overhead = 0
    current = _context_tokens(msgs, overhead)
    budget = int(current / 0.8)  # current ≈ 80% of budget
    started = bc.try_start(msgs, _fake_compress_fn, {}, None, None,
                           "", "", overhead, budget, pre_ratio=0.75)
    assert started, "应在 75%~100% 区间启动"
    assert bc.is_running
    # 等待完成
    time.sleep(0.2)
    assert not bc.is_running, "完成后 is_running 应为 False"

def test_try_get_result_compatible():
    """后台结果兼容时正确返回。"""
    bc = BackgroundCompactor()
    msgs = _make_messages(50)
    overhead = 0
    current = _context_tokens(msgs, overhead)
    budget = int(current / 0.8)
    bc.try_start(msgs, _fake_compress_fn, {}, None, None,
                 "", "", overhead, budget, pre_ratio=0.75)
    time.sleep(0.2)
    # 构造与预压缩时相同的 old_messages
    head = msgs[0]
    body = msgs[1:]
    keep = min(8, max(4, len(body) // 4))
    old = body[:-keep]
    result = bc.try_get_result(old)
    assert result is not None, "应返回兼容结果"
    summary, count = result
    assert "摘要" in summary
    assert count == len(old)

def test_try_get_result_incompatible():
    """消息被修改后不兼容。"""
    bc = BackgroundCompactor()
    msgs = _make_messages(50)
    overhead = 0
    current = _context_tokens(msgs, overhead)
    budget = int(current / 0.8)
    bc.try_start(msgs, _fake_compress_fn, {}, None, None,
                 "", "", overhead, budget, pre_ratio=0.75)
    time.sleep(0.2)
    head = msgs[0]
    body = msgs[1:]
    keep = min(8, max(4, len(body) // 4))
    old = body[:-keep]
    # 修改第一条消息
    old[0]["content"] = "被修改了"
    result = bc.try_get_result(old)
    assert result is None, "修改后不应返回结果"

def test_try_get_result_empty():
    """无后台结果时返回 None。"""
    bc = BackgroundCompactor()
    result = bc.try_get_result([])
    assert result is None

def test_no_double_start():
    """不重复启动。"""
    bc = BackgroundCompactor()
    msgs = _make_messages(50)
    overhead = 0
    current = _context_tokens(msgs, overhead)
    budget = int(current / 0.8)
    started1 = bc.try_start(msgs, _fake_compress_fn, {}, None, None,
                            "", "", overhead, budget, pre_ratio=0.75)
    assert started1
    started2 = bc.try_start(msgs, _fake_compress_fn, {}, None, None,
                            "", "", overhead, budget, pre_ratio=0.75)
    assert not started2, "后台任务在跑时不应重复启动"

def test_result_consumed_once():
    """结果只能消费一次。"""
    bc = BackgroundCompactor()
    msgs = _make_messages(50)
    overhead = 0
    current = _context_tokens(msgs, overhead)
    budget = int(current / 0.8)
    bc.try_start(msgs, _fake_compress_fn, {}, None, None,
                 "", "", overhead, budget, pre_ratio=0.75)
    time.sleep(0.2)
    head = msgs[0]
    body = msgs[1:]
    keep = min(8, max(4, len(body) // 4))
    old = body[:-keep]
    r1 = bc.try_get_result(old)
    r2 = bc.try_get_result(old)
    assert r1 is not None
    assert r2 is None, "第二次消费应返回 None"

def test_failing_compress():
    """compress_fn 抛异常时不崩，结果为 None。"""
    bc = BackgroundCompactor()
    msgs = _make_messages(50)
    overhead = 0
    current = _context_tokens(msgs, overhead)
    budget = int(current / 0.8)
    bc.try_start(msgs, _failing_compress_fn, {}, None, None,
                 "", "", overhead, budget, pre_ratio=0.75)
    time.sleep(0.3)
    assert not bc.is_running
    head = msgs[0]
    body = msgs[1:]
    keep = min(8, max(4, len(body) // 4))
    old = body[:-keep]
    result = bc.try_get_result(old)
    assert result is None, "异常后应返回 None"

def test_empty_summary():
    """compress_fn 返回空字符串时结果为 None。"""
    bc = BackgroundCompactor()
    msgs = _make_messages(50)
    overhead = 0
    current = _context_tokens(msgs, overhead)
    budget = int(current / 0.8)
    bc.try_start(msgs, _empty_compress_fn, {}, None, None,
                 "", "", overhead, budget, pre_ratio=0.75)
    time.sleep(0.2)
    head = msgs[0]
    body = msgs[1:]
    keep = min(8, max(4, len(body) // 4))
    old = body[:-keep]
    result = bc.try_get_result(old)
    assert result is None, "空摘要应返回 None"

def test_too_few_messages():
    """消息太少不启动。"""
    bc = BackgroundCompactor()
    msgs = _make_messages(3)
    overhead = 0
    current = _context_tokens(msgs, overhead)
    budget = int(current / 0.8)
    started = bc.try_start(msgs, _fake_compress_fn, {}, None, None,
                           "", "", overhead, budget, pre_ratio=0.75)
    assert not started, "消息太少不应启动"


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = 0
    for t in tests:
        try:
            t()
            passed += 1
            print(f"  ✓ {t.__name__}")
        except Exception as e:
            print(f"  ✗ {t.__name__}: {e}")
    print(f"\n{passed}/{len(tests)} passed")
    sys.exit(0 if passed == len(tests) else 1)

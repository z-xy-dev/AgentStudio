# -*- coding: utf-8 -*-
"""缓存分档计价 + 峰谷价（2026-09-17）。

背景：Agent 每轮重发相同前缀，DeepSeek 磁盘缓存的命中价是未命中价的
1/30~1/75（V4-Flash 空闲 0.02 vs 1.5 元/M）。旧代码把
prompt_cache_hit_tokens 直接丢弃、全部按未命中全价计费 → 成本显示虚高
数倍，而且无法监控命中率。

覆盖四件事：
1. harness._cost / call_cost_cny：输入按 命中(cache_input)/未命中(input) 分档，
   无 cache_input 的档回退全价（老配置零影响）；命中数超过总输入时封顶。
2. 峰谷倍率：北京时间 9-12 / 14-18 为高峰，整体 ×peak_multiplier（_now 注入）。
3. providers usage 解析：OpenAI 兼容路径透传 prompt_cache_hit_tokens；
   Anthropic 路径把 cache_read(0.1x)/cache_write(≈全价) 计入总输入并拆档。
4. run_agent 端到端：turn_usage 事件带 cache_hit_tokens，且 cost_cny 按
   分档计价（显著低于全价）——证明链路真的生效。

非空转验证：把 harness._cost 的分档打回原形后，本文件会变红。
"""
import contextlib
import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent import harness, providers, loop  # noqa: E402

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")


# ── 测试用配置 ──
CFG = {
    "models": [
        # DeepSeek V4-Flash 官方价（2026-09-10 人民币峰谷分档）
        {"id": "ds", "pricing": {"currency": "CNY", "input": 1.5,
                                 "cache_input": 0.02, "output": 4.5,
                                 "unit": 1000000, "peak_multiplier": 2}},
        # 无 cache_input 的老配置档（回退全价）
        {"id": "usd_plain", "pricing": {"currency": "USD", "input": 3,
                                        "output": 15, "unit": 1000000}},
    ],
    "agent": {"usd_to_cny": 7.2, "max_context_tokens": 90000},
}

# 北京时间锚点（用 UTC+8 显式构造，不依赖本机时区）
import datetime  # noqa: E402
_CST = datetime.timezone(datetime.timedelta(hours=8))


def _bj(h, m=0):
    return datetime.datetime(2026, 9, 17, h, m, tzinfo=_CST).timestamp()


print("== 1. resolve_pricing：新字段透传 + 老配置回退 ==")
p = harness.resolve_pricing(CFG, "ds")
check("cache_input 正确读出", p and p["cache_input"] == 0.02, p)
check("peak_multiplier 正确读出", p and p["peak_multiplier"] == 2.0, p)
p2 = harness.resolve_pricing(CFG, "usd_plain")
check("★ 老配置（无 cache_input）→ None 回退全价", p2 and p2["cache_input"] is None, p2)
check("老配置 peak_multiplier 缺省 1", p2 and p2["peak_multiplier"] == 1.0, p2)

print("\n== 2. _cost：命中/未命中分档 ==")
# ds 档：1M 输入（800k 命中）+ 100k 输出，空闲时段
# = 200k/1M*1.5 + 800k/1M*0.02 + 100k/1M*4.5 = 0.3 + 0.016 + 0.45 = 0.766 元
c = harness._cost(p, 1_000_000, 100_000, cache_hit_tokens=800_000, _now=_bj(20))
check("★ 分档计价数值正确（0.766 元）", abs(c - 0.766) < 1e-9, c)
c_full = harness._cost(p, 1_000_000, 100_000, cache_hit_tokens=0, _now=_bj(20))
check("全 miss = 全价（1.95 元）", abs(c_full - 1.95) < 1e-9, c_full)
check("★ 命中率 80% 比全价省 60%", abs(c / c_full - 0.766 / 1.95) < 1e-9 and c < c_full * 0.4, (c, c_full))
c_capped = harness._cost(p, 100, 0, cache_hit_tokens=999_999, _now=_bj(20))
check("命中数超过总输入时封顶（不产生负数/乱价）",
      abs(c_capped - (100 / 1_000_000 * 0.02)) < 1e-12, c_capped)
check("hit=0 时等价于旧算法", abs(harness._cost(p, 1000, 500, _now=_bj(20))
                                  - (1000 / 1_000_000 * 1.5 + 500 / 1_000_000 * 4.5)) < 1e-12)

print("\n== 3. 老配置回退：无 cache_input 的档命中也按全价 ==")
# usd_plain：1M 输入（即使报告 800k 命中）+ 0 输出 = 3 美元 = ¥21.6
c3 = harness._cost(p2, 1_000_000, 0, cache_hit_tokens=800_000, _now=_bj(20))
check("无 cache_input → 命中部分仍按 input 全价", abs(c3 - 3.0) < 1e-9, c3)

print("\n== 4. 峰谷倍率（北京时间 9-12 / 14-18 = 2x）==")
c_off = harness.call_cost_cny(CFG, "ds", 1_000_000, 100_000, cache_hit_tokens=800_000, _now=_bj(20))
c_peak = harness.call_cost_cny(CFG, "ds", 1_000_000, 100_000, cache_hit_tokens=800_000, _now=_bj(10))
check("空闲时段（20 点）不加倍", abs(c_off - 0.766) < 1e-9, c_off)
check("★ 高峰时段（10 点）×2", abs(c_peak - 1.532) < 1e-9, c_peak)
check("高峰边界 14-18（15 点）也加倍",
      abs(harness.call_cost_cny(CFG, "ds", 1_000_000, 0, _now=_bj(15)) - 3.0) < 1e-9)
check("12-14 点午休属空闲", abs(
    harness.call_cost_cny(CFG, "ds", 1_000_000, 0, _now=_bj(13)) - 1.5) < 1e-9)
check("★ usd_plain 无 peak_multiplier → 高峰也不加倍",
      abs(harness.call_cost_cny(CFG, "usd_plain", 1_000_000, 0, _now=_bj(10)) - 21.6) < 1e-9)

print("\n== 5. record_model_call：totals 记录命中数 ==")
tr = harness.TraceRecorder("conv-test", CFG, user_text="t", run_id="x")
tr.record_model_call("ds", 1_000_000, 100_000, 1.0, "stop", cache_hit_tokens=800_000)
node = tr.steps[-1]
check("step 带缓存命中字段", node.get("cache_hit_tokens") == 800_000, node)
# ★ 这里是"记账口径"测试：要验的是【分档计价】有没有生效，不是【时钟】。
#   而我们这份 CFG 的 ds 档带 peak_multiplier=2，record_model_call() 内部走真实
#   time.time() → 在北京时间 9-12 / 14-18 跑就会自动 ×2，期望值 0.766 直接落空
#   （2026-09-19 实测：上午 11 点跑整份测试红 2 条，纯属时钟副作用，与分档无关）。
#   所以把"分档价"和"峰谷后价"分开断言：只要两者一致且基准价对，分档就是好的。
_pk = harness._peak_now()
_expect = round(0.766 * (2 if _pk else 1), 6)
check(f"★ trace 成本按分档计（基准价 0.766{'，高峰×2' if _pk else ''}）",
      abs(node["cost"] - _expect) < 1e-6, (node["cost"], _expect))
check("totals 累积命中数", tr.totals.get("cache_hit_tokens") == 800_000, tr.totals)

print("\n== 6. providers：OpenAI 兼容路径透传缓存字段 ==")
_orig_stream = providers._stream_openai


def _fake_openai_stream(url, headers, payload, proxy=None):
    yield {"choices": [{"delta": {"content": "好"}, "finish_reason": None}]}
    yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
    yield {"usage": {"prompt_tokens": 1000, "completion_tokens": 50,
                     "total_tokens": 1050, "prompt_cache_hit_tokens": 900}}


providers._stream_openai = _fake_openai_stream
try:
    cfg_ds = {"provider": "openai-compatible", "api_key": "x", "base_url": "http://localhost:9",
              "model": "m", "id": "ds", "pricing": CFG["models"][0]["pricing"]}
    evs = list(providers.chat(cfg_ds, [{"role": "user", "content": "hi"}]))
    u = next((e["usage"] for e in evs if e["type"] == "usage"), None)
    check("usage 透传 prompt_cache_hit_tokens", u and u.get("prompt_cache_hit_tokens") == 900, u)
finally:
    providers._stream_openai = _orig_stream

print("\n== 7. providers：Anthropic 路径把 cache_read/write 计入总输入 ==")
_orig_anth = providers._stream_anthropic


def _fake_anth_stream(url, headers, payload, proxies=None):
    yield {"type": "message_start", "usage": {"input_tokens": 100,
                                              "cache_read_input_tokens": 5000,
                                              "cache_creation_input_tokens": 200}}
    yield {"type": "content_block_delta", "index": 0,
           "delta": {"type": "text_delta", "text": "ok"}}
    yield {"type": "message_delta", "usage": {"output_tokens": 30},
           "delta": {"stop_reason": "end_turn"}}


providers._stream_anthropic = _fake_anth_stream
try:
    cfg_cl = {"provider": "anthropic", "api_key": "x", "base_url": "http://localhost:9",
              "model": "m", "id": "usd_plain"}
    evs = list(providers.chat(cfg_cl, [{"role": "user", "content": "hi"}]))
    u = next((e["usage"] for e in evs if e["type"] == "usage"), None)
    check("★ 总输入含 cache_read/write（100+5000+200=5300，旧代码只算 100）",
          u and u.get("prompt_tokens") == 5300, u)
    check("cache_read 计入命中数（走 0.1x 档）", u and u.get("prompt_cache_hit_tokens") == 5000, u)
    check("cache_write 单独可查", u and u.get("prompt_cache_write_tokens") == 200, u)
finally:
    providers._stream_anthropic = _orig_anth

print("\n== 8. run_agent 端到端：turn_usage 带命中率且成本分档 ==")
E2E_CFG = {
    "main": {"provider": "openai-compatible", "api_key": "x", "base_url": "http://localhost:9",
             "model": "m", "id": "ds"},
    "agent": {"max_turns": 2, "max_tokens": 100, "auto_context": False,
              "max_context_tokens": 90000, "auto_code_review": False,
              "permission_mode": "auto", "usd_to_cny": 7.2},
    "helper": {"provider": "openai-compatible", "api_key": "x",
               "base_url": "http://localhost:9", "model": "h", "id": "helper"},
    "models": CFG["models"],
}


def _fake_e2e(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
    # 1M 输入其中 800k 命中（模拟长任务第 N 轮的重发前缀）
    yield {"type": "text", "text": "完成"}
    yield {"type": "usage", "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 100_000,
                                      "total_tokens": 1_100_000,
                                      "prompt_cache_hit_tokens": 800_000}}
    yield {"type": "done", "finish_reason": "stop"}


providers.chat = _fake_e2e
events = []
with contextlib.redirect_stderr(io.StringIO()):
    loop.run_agent({"content": "测试", "images": []}, [], ROOT, E2E_CFG, events.append,
                   permission_callback=None, abort_check=None, conv_id="cache-cost-test")
tu = next((e for e in events if e["type"] == "turn_usage"), None)
check("turn_usage 带 cache_hit_tokens", tu and tu.get("cache_hit_tokens") == 800_000, tu)
# 同上：run_agent 内部的成本累计也走真实时钟，高峰期会 ×2。用预测值断言，
# 保证这条测试在一天 24 小时内跑都是绿的（否则等于白天全红、晚上才绿）。
_pk2 = harness._peak_now()
_expect2 = 0.766 * (2 if _pk2 else 1)
check("★ turn_usage 成本按分档计（≈0.766 而非全价 1.95）",
      tu and abs(tu["cost_cny"] - _expect2) < 0.001, tu and tu.get("cost_cny"))

print(f"\n结果: {ok} 通过 / {fail} 失败")
sys.exit(1 if fail else 0)

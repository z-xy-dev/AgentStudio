# -*- coding: utf-8 -*-
"""usage_store 的缓存命中记账测试（2026-09-23）。

背景（实测缺口）：
  providers 层一直在 usage 里返回 prompt_cache_hit_tokens，traces 也逐 step 记了，
  但聚合层（server.py 的 3 个 usage_store.record 调用点）把它丢了，
  usage_store.record() 的签名里根本没有这个参数。
  → /api/usage 无法反映缓存收益，界面显示的成本会按全价虚高。
  缓存命中价约为全价 1/30，所以这个偏差不是小数点问题。

本测试锁定：
  1. record 能累加 cache_hit_tokens
  2. 命中量被夹到 prompt_tokens 以内（上游错报不能把命中算得比总量大）
  3. 负数/None/垃圾输入不会污染计数
  4. 老记录（没有该字段）继续累加不炸 —— 向后兼容

运行：python tests/_test_usage_cache.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  PASS  " if cond else "  FAIL  ") + name + (("   " + extra) if extra else ""))


# 隔离：把 usage_store 的落盘路径指到临时文件，绝不碰真实 data/usage.json
import agent.usage_store as US

TMP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_tmp_usage_cache.json")
US._PATH = TMP
US._cache = None
if os.path.exists(TMP):
    os.remove(TMP)

print("=== 1. 基本累加 ===")
r = US.record("m1", prompt_tokens=1000, completion_tokens=50, total_tokens=1050,
              cache_hit_tokens=800)
check("cache_hit_tokens 被记录", r.get("cache_hit_tokens") == 800, str(r))
check("prompt_tokens 正常", r.get("prompt_tokens") == 1000)
check("requests 正常", r.get("requests") == 1)

r = US.record("m1", prompt_tokens=1000, completion_tokens=50, total_tokens=1050,
              cache_hit_tokens=600)
check("跨次累加", r.get("cache_hit_tokens") == 1400, str(r.get("cache_hit_tokens")))
check("prompt 也累加", r.get("prompt_tokens") == 2000)

print()
print("=== 2. 夹到 prompt_tokens 以内（上游错报防护）===")
US._cache = {}
r = US.record("m2", prompt_tokens=100, completion_tokens=1, total_tokens=101,
              cache_hit_tokens=99999)
check("命中量不超过 prompt", r["cache_hit_tokens"] == 100, str(r["cache_hit_tokens"]))

print()
print("=== 3. 垃圾输入 ===")
US._cache = {}
r = US.record("m3", prompt_tokens=500, cache_hit_tokens=None)
check("None → 0", r["cache_hit_tokens"] == 0)
r = US.record("m3", prompt_tokens=500, cache_hit_tokens=-50)
check("负数 → 0", r["cache_hit_tokens"] == 0)
r = US.record("m3", prompt_tokens=500, cache_hit_tokens="abc")
check("非数字 → 0（不抛异常）", r["cache_hit_tokens"] == 0)
r = US.record("m3", prompt_tokens=0, cache_hit_tokens=500)
check("prompt=0 时命中夹成 0", r["cache_hit_tokens"] == 0)

print()
print("=== 4. 向后兼容：老记录没有该字段 ===")
US._cache = {"legacy": {"prompt_tokens": 700, "completion_tokens": 10,
                        "total_tokens": 710, "requests": 3}}
r = US.record("legacy", prompt_tokens=300, cache_hit_tokens=200)
check("老记录能继续累加", r["prompt_tokens"] == 1000 and r["cache_hit_tokens"] == 200, str(r))
check("老记录 requests 递增", r["requests"] == 4)

print()
print("=== 5. 不传该参数时行为不变（不破坏既有调用）===")
US._cache = {}
r = US.record("m4", prompt_tokens=10, completion_tokens=2, total_tokens=12)
check("默认值为 0", r["cache_hit_tokens"] == 0)
check("返回结构含该键", "cache_hit_tokens" in r)

# 清理
try:
    if os.path.exists(TMP):
        os.remove(TMP)
    print("\n(temp file cleaned)")
except Exception as e:
    print("cleanup warn:", e)

print()
print("=" * 50)
print(f"PASS {len(PASS)}   FAIL {len(FAIL)}")
if FAIL:
    for f in FAIL:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")

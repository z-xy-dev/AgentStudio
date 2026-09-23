# -*- coding: utf-8 -*-
"""一次性回填：把 traces 里逐 step 的 cache_hit_tokens 汇总进 data/usage.json。

背景：usage_store.record() 旧版没有 cache_hit_tokens 参数，
      而 traces（harness 写的）一直在逐 step 记录该字段。
      因此历史 usage.json 里命中量全是缺失的 —— 前端累计花费因此虚高。
      本脚本按 (model_id) 聚合 traces 的命中量写回。

安全性：
  - 先备份 data/usage.json → data/usage.json.bak-<ts>
  - 只**补写** cache_hit_tokens，不动 prompt/completion/total/requests
  - 幂等：重复运行结果一致（按 traces 聚合值直接赋值，不是累加）
  - 夹到已有 prompt_tokens 以内，不会算出命中比总量还大
  - --dry 只看不写

运行：python scripts/backfill_cache_usage.py [--dry]
"""
import datetime
import glob
import json
import os
import shutil
import sys
import collections

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USAGE = os.path.join(ROOT, "data", "usage.json")
TRACES = os.path.join(ROOT, "data", "traces", "*", "*.json")

dry = "--dry" in sys.argv

# 聚合 traces：只统计有真实用量的 step（排除 1,000,000 那种占位合成件）
agg = collections.defaultdict(int)
skipped_synth = 0
for f in glob.glob(TRACES):
    try:
        with open(f, "r", encoding="utf-8") as fh:
            d = json.load(fh)
    except Exception:
        continue
    mid = d.get("model_id") or "main"
    if mid == "usd_m":          # 合成/测试夹具
        skipped_synth += 1
        continue
    steps = [s for s in (d.get("steps") or []) if s.get("kind") == "model"]
    for s in steps:
        p = int(s.get("prompt_tokens", 0) or 0)
        h = int(s.get("cache_hit_tokens", 0) or 0)
        if p >= 900_000:        # 占位合成 step，不参与
            continue
        agg[mid] += max(0, min(h, p))

print("traces 聚合出的命中量：")
for k, v in sorted(agg.items(), key=lambda x: -x[1])[:12]:
    print(f"  {k:<22} {v:>14,}")
if skipped_synth:
    print(f"  （跳过 {skipped_synth} 个 usd_m 合成 trace）")

if not os.path.exists(USAGE):
    print("usage.json 不存在，没什么可补的")
    sys.exit(0)

with open(USAGE, "r", encoding="utf-8") as f:
    store = json.load(f)

print()
print("补写计划：")
changed = 0
for mid, hit in agg.items():
    rec = store.get(mid)
    if not rec:
        continue
    ptok = int(rec.get("prompt_tokens", 0) or 0)
    old = int(rec.get("cache_hit_tokens", 0) or 0)
    new = min(hit, ptok)
    # 已有值更大时不回退（人工/新版本可能已写更新的数）
    if new <= old:
        print(f"  {mid:<22} 现有 {old:,} >= 聚合 {new:,}，保留现有")
        continue
    print(f"  {mid:<22} {old:,} → {new:,}   (prompt {ptok:,})")
    if not dry:
        rec["cache_hit_tokens"] = new
    changed += 1

if dry:
    print(f"\n[dry] 会改 {changed} 个模型；未写入。")
    sys.exit(0)

if not changed:
    print("\n无需改动。")
    sys.exit(0)

bak = USAGE + ".bak-" + datetime.datetime.now().strftime("%Y%m%d%H%M%S")
shutil.copy2(USAGE, bak)
print(f"\n已备份 → {os.path.basename(bak)}")

tmp = USAGE + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(store, f, ensure_ascii=False, indent=2)
os.replace(tmp, USAGE)
print(f"已写入 {changed} 个模型的 cache_hit_tokens。")

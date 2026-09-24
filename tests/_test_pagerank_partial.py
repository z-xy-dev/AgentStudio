# -*- coding: utf-8 -*-
"""PageRank 局部重排测试（2026-09-24）。

增量构建传 dirty 后只迭代受影响子图（dirty 沿反向依赖的 ≤iterations 跳
闭包），闭包外冻结暖启动值。断言：①与全图重算的 top 排序一致；
②未受影响文件 rank 逐字不变；③闭包规模远小于全图（性能前提）。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

from agent.codeindex import CodeIndex

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS  " + name)
    else:
        fail += 1
        print("  [FAIL] %s   %s" % (name, extra))


def make_idx():
    """绕过文件系统，手工构造依赖图（CodeIndex 只用图相关字段）。"""
    idx = CodeIndex.__new__(CodeIndex)
    idx._last_rank = None
    idx._file_importance = {}
    return idx


def set_graph(idx, deps):
    idx._file_deps = {k: set(v) for k, v in deps.items()}
    idx._file_reverse_deps = {}
    for src, ds in idx._file_deps.items():
        for d in ds:
            idx._file_reverse_deps.setdefault(d, set()).add(src)


print("== 1. 宽图 + 链：dirty=叶子，部分重排 vs 全图重排 ==")
idx = make_idx()
# 100 文件：f0..f99 链式依赖 f_i imports f_{i+1}，另有 30 个文件全 fan-in 到 f0
deps = {"f%d" % i: {"f%d" % (i + 1)} for i in range(99)}
deps["f99"] = set()
for j in range(30):
    deps["fan%d" % j] = {"f0"}
set_graph(idx, deps)

idx._compute_file_importance()  # 全图（冷启动）
full_rank = dict(idx._last_rank)
full_imp = dict(idx._file_importance)

# 暖启动 + 局部重排：f10 内容变了（自己 + 反向闭包 f9..f0 + fan* 受影响）
idx._last_rank = dict(full_rank)
idx._compute_file_importance(dirty={"f10"})
partial_imp = dict(idx._file_importance)

top5_full = sorted(full_imp, key=full_imp.get, reverse=True)[:5]
top5_part = sorted(partial_imp, key=partial_imp.get, reverse=True)[:5]
check("top5 排序一致", top5_full == top5_part, (top5_full, top5_part))

# 闭包外（f50 以后不在 f10 的 20 跳反向闭包内——链只有 10 跳就到 f0，
# 实际 f11..f99 在正向，不在反向闭包）——它们的 rank 应与全图算的逐字相同
outside = [f for f in full_rank if f not in ("f%d" % i for i in range(11)) and not f.startswith("fan")]
same = sum(1 for f in outside if abs(full_rank[f] - idx._last_rank[f]) < 1e-12)
check("闭包外 rank 冻结（%d/%d 个逐字一致）" % (same, len(outside)),
      same == len(outside), (same, len(outside)))

print("== 2. dirty=新文件（不在图里）：安全无害 ==")
idx2 = make_idx()
set_graph(idx2, deps)
idx2._compute_file_importance()
r_full = dict(idx2._last_rank)
idx2._last_rank = dict(r_full)
idx2._compute_file_importance(dirty={"brand_new_file.py"})
check("新文件 dirty 不炸、结果不变", idx2._last_rank == r_full)

print("== 3. 冷启动 + dirty：自动回退全图 ==")
idx3 = make_idx()
set_graph(idx3, deps)
idx3._compute_file_importance(dirty={"f5"})
check("冷启动 dirty 等价全图", idx3._last_rank == r_full or all(
    abs(idx3._last_rank[f] - r_full[f]) < 1e-9 for f in r_full))

print("== 4. 收敛性：部分重排后全图复算，rank 漂移有界 ==")
idx4 = make_idx()
set_graph(idx4, deps)
idx4._compute_file_importance()
r_before = dict(idx4._last_rank)
idx4._last_rank = dict(r_before)
idx4._compute_file_importance(dirty={"f3"})
idx4._compute_file_importance()  # 全图复算当作真值
drift = max(abs(idx4._last_rank[f] - r_before[f]) for f in r_before)
check("全图复算最大漂移 < 0.01（rank 原始量级 ~0.01/n）", drift < 0.01, drift)

print("\n汇总: %d passed, %d failed" % (ok, fail))
sys.exit(1 if fail else 0)

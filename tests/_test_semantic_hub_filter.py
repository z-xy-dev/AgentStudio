# -*- coding: utf-8 -*-
"""语义检索 hubness 过滤测试：短内容 chunk 不得顶掉真代码块。

背景（2026-09-24 Django 实测）：13 字节 fixture（内容 "django/django"）的嵌入
向量漂向嵌入空间中心，跟任何查询余弦都偏高（0.55 > 真代码 0.44），中文纯语义
查询 top1 全是垃圾文件。修复 = 建向量时跳过过短块 + 查询时过滤短内容候选。
本测试用真实临时文件 + 桩向量，不打网络。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

from agent import codeindex

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS  " + name)
    else:
        fail += 1
        print("  [FAIL] %s   %s" % (name, extra))


tmp = tempfile.mkdtemp(prefix="_sem_hub_")

# 建三个文件：垃圾短文件、正常短代码（2 行也算合法内容长的行）、真代码
junk = os.path.join(tmp, "file.txt")
open(junk, "w", encoding="utf-8").write("django/django")  # 13 字节，去空白 < 32

real = os.path.join(tmp, "version.py")
open(real, "w", encoding="utf-8").write(
    "def get_complete_version(version=None):\n"
    "    \"\"\"Return a tuple of (major, minor, micro, releaselevel, serial).\"\"\"\n"
    "    if version is None:\n"
    "        version = VERSION\n"
    "    assert len(version) == 5\n"
    "    assert version[3] in ('alpha', 'beta', 'rc', 'final')\n"
    "    return version\n")

borderline = os.path.join(tmp, "borderline.py")
open(borderline, "w", encoding="utf-8").write("x = 1  " + "a" * 40 + "\n")  # 去空白 45，应保留

idx = codeindex.CodeIndex(tmp, config={})
idx._docs = {
    "j": {"path": "file.txt", "start_line": 1, "num_lines": 1, "chunk_idx": 0},
    "r": {"path": "version.py", "start_line": 1, "num_lines": 7, "chunk_idx": 0},
    "b": {"path": "borderline.py", "start_line": 1, "num_lines": 1, "chunk_idx": 0},
}
# 桩向量：构造让垃圾块余弦最高（复现 hubness），真块次之，边界块最低
idx._vectors = {
    "j": [1.0, 0.0],
    "r": [0.9, 0.1],
    "b": [0.5, 0.5],
}

print("== 1. _filter_short_chunks ==")
kept = idx._filter_short_chunks([("j", 0.55), ("r", 0.44), ("b", 0.30)], keep=10)
ids = [d for d, _ in kept]
check("垃圾短块被剔除", "j" not in ids, ids)
check("真代码块保留", "r" in ids, ids)
check("边界长度块保留（45 字符 > 32）", "b" in ids, ids)
check("按余弦降序", ids == ["r", "b"], ids)

print("== 2. keep 截断 ==")
kept2 = idx._filter_short_chunks([("j", 0.9), ("r", 0.8), ("b", 0.5)], keep=1)
check("keep=1 时只留首个有效块", [d for d, _ in kept2] == ["r"], kept2)

print("== 3. build 侧门槛（stub encode） ==")


class _StubBackend:
    name = "stub"
    calls = []

    def encode(self, texts):
        _StubBackend.calls = list(texts)
        return [[1.0, 0.0] for _ in texts]


orig_get = codeindex.embeddings.get_backend if hasattr(codeindex, "embeddings") else None
from agent import embeddings as _emb_mod
orig_get = _emb_mod.get_backend
_emb_mod.get_backend = lambda cfg=None, refresh=False: _StubBackend()
idx._vectors = {}  # 清掉测试预置的桩向量，验证"新编码"不会收录过短块
try:
    n = idx._build_vectors(pending=[("j", "django/django"), ("r", open(real, encoding="utf-8").read())],
                           force=True)
finally:
    _emb_mod.get_backend = orig_get
check("过短块不进向量库", "j" not in idx._vectors, idx._vectors.keys())
check("正常块进向量库", "r" in idx._vectors, idx._vectors.keys())
# n=2：r 是 pending 直接编，b 由补齐路径从盘上读到 45 字符合法内容后补编
check("编码条数 = 2（r + 补齐的 b，垃圾 j 被跳过）", n == 2, n)

print("== 4. 判据常量 ==")
check("_SEM_MIN_CHARS 合理（24~64）", 24 <= codeindex._SEM_MIN_CHARS <= 64, codeindex._SEM_MIN_CHARS)

print("\n结果: %d 通过 / %d 失败" % (ok, fail))
sys.exit(0 if fail == 0 else 1)

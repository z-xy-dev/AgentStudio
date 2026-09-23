# -*- coding: utf-8 -*-
"""企业级规模加固回归（2026-09-23）：

覆盖 codeindex 五项加固的行为契约，每条断言契约不绑实现细节：
  1. 指纹 (mtime, size)：同 mtime 改内容必须检出（旧实现漏检）
  2. meta 边车：新鲜度检查不整读 pickle
  3. 原子落盘：save 后无 .tmp 残留、版本可被 load
  4. path 倒排：增量删文件 O(1) 且与全量等价
  5. 并行分词：与串行结果严格一致（FakePool + 真进程池冒烟）
  6. 自产目录排除：.agentstudio/index 不进索引（防永久增量churn）
  7. 污染自愈：旧索引里混入 meta.json 的记录，build 一次后清干净
"""
import os
import sys
import json
import shutil
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import agent.codeindex as ci
CodeIndex = ci.CodeIndex

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")


def write(proj, rel, text, mtime=None):
    p = os.path.join(proj, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


tmp = tempfile.mkdtemp(prefix="cidx_scale_")
proj = os.path.join(tmp, "proj")
os.makedirs(proj)
for i in range(6):
    body = "\n".join("    x%d = %d" % (j, j) for j in range(30))
    write(proj, "mod%d.py" % i, "def alpha_%d():\n%s\n    return %d\n" % (i, body, i), mtime=1000 + i)

print("== 1. 指纹 (mtime, size) ==")
idx = CodeIndex(proj, max_files=100)
idx.build()
# 同 mtime、不同 size：旧 mtime-only 指纹会判"新鲜"（漏检）
write(proj, "mod2.py", "def totally_new():\n    return 'brand new content'\n", mtime=1002)
idx2 = CodeIndex(proj, max_files=100)
check("同 mtime 改 size 仍检出变更", idx2.is_index_fresh() is False)
check("检出后走增量", idx2._try_incremental() is True)
check("新内容可检索", any("mod2" in x.get("path", "") for x in idx2.search("brand new content", top_k=5)))

print("== 2. meta 边车：新鲜度检查不整读 pickle ==")
check("meta 边车存在", os.path.isfile(idx2._meta_path()))
meta = idx2._read_meta()
check("meta 含指纹表且条数一致", meta is not None and len(meta.get("fingerprints", {})) == len(idx2._file_mtimes),
      meta if meta is None else len(meta.get("fingerprints", {})))
idx3 = CodeIndex(proj, max_files=100)
orig_load = CodeIndex.load_from_disk


def _no_load(self):
    raise AssertionError("is_index_fresh 不应整读 pickle（meta 边车已覆盖）")


CodeIndex.load_from_disk = _no_load
try:
    fresh = idx3.is_index_fresh()
    check("新鲜判定零 pickle 读取", fresh is True)
except AssertionError:
    check("新鲜判定零 pickle 读取", False, "仍走了 pickle 加载")
finally:
    CodeIndex.load_from_disk = orig_load

print("== 3. 原子落盘 ==")
check("save 后无 .tmp 残留",
      not os.path.exists(idx2._index_path() + ".tmp")
      and not os.path.exists(idx2._meta_path() + ".tmp"))
idx4 = CodeIndex(proj, max_files=100)
check("原子落盘的索引可正常 load", idx4.load_from_disk() is True and idx4._built)
check("load 后 path 倒排与 docs 一致",
      all(idx4._path_doc_ids.get(d.get("path")) is not None for d in idx4._docs.values()))

print("== 4. path 倒排与增量等价 ==")
os.remove(os.path.join(proj, "mod4.py"))
idx5 = CodeIndex(proj, max_files=100)
check("删除走增量", idx5._try_incremental() is True)
idx6 = CodeIndex(proj, max_files=100)
idx6.build(force=True)
a = sorted(x.get("path", "") for x in idx5.search("alpha_1", top_k=8))
b = sorted(x.get("path", "") for x in idx6.search("alpha_1", top_k=8))
check("增量删文件后与全量检索等价", a == b, f"增量={a} 全量={b}")
check("被删文件无残留 doc", not any(d.get("path") == "mod4.py" for d in idx5._docs.values()))
check("被删文件无残留倒排", "mod4.py" not in idx5._path_doc_ids)

print("== 5. 并行分词与串行严格一致 ==")
texts = ["def alpha():\n    return 1\n", "class Beta:\n    pass\n", "", "plain text words here"]
serial = [ci._tokenize_with_fields(t) for t in texts]


class FakePool:
    def map(self, fn, items, chunksize=1):
        return [fn(x) for x in items]


orig_min = ci._PARALLEL_TOKENIZE_MIN_CHUNKS
orig_pool = ci._get_token_pool
ci._PARALLEL_TOKENIZE_MIN_CHUNKS = 0
ci._get_token_pool = lambda: FakePool()
try:
    par = ci._tokenize_many(texts)
    check("并行路径结果与串行一致", par == serial)
finally:
    ci._PARALLEL_TOKENIZE_MIN_CHUNKS = orig_min
    ci._get_token_pool = orig_pool
check("小批量走串行（不建池）", ci._tokenize_many(texts) == serial)
# 真进程池冒烟（一次性 spawn 成本 ~2s；AGENTSTUDIO_SKIP_SPAWN=1 可跳过）
if os.environ.get("AGENTSTUDIO_SKIP_SPAWN") != "1":
    try:
        ci._PARALLEL_TOKENIZE_MIN_CHUNKS = 0
        par2 = ci._tokenize_many(texts)
        check("真进程池结果与串行一致", par2 == serial)
    except Exception as e:
        check("真进程池结果与串行一致", False, repr(e))
    finally:
        ci._PARALLEL_TOKENIZE_MIN_CHUNKS = orig_min

print("== 6. 自产目录不进索引 ==")
write(proj, os.path.join(".agentstudio", "index", "rogue.json"), '{"not":"source"}')
idx7 = CodeIndex(proj, max_files=100)
idx7.build()
check("index 目录下的 json 不进索引",
      not any("rogue" in (d.get("path") or "") for d in idx7._docs.values()))
check("index 目录不进指纹表",
      not any(r.startswith(".agentstudio/index/") for r in idx7._file_mtimes))

print("== 7. 污染自愈 ==")
# 模拟被旧版污染的索引：fingerprints/pickle 里混着 meta.json 的记录
meta = idx7._read_meta()
polluted = dict(meta["fingerprints"])
polluted[".agentstudio/index/code_index.meta.json"] = [12345.0, 678]
idx8 = CodeIndex(proj, max_files=100)
idx8.build(force=True)
idx8._file_mtimes[".agentstudio/index/code_index.meta.json"] = (12345.0, 678)
idx8._docs[999] = {"path": ".agentstudio/index/code_index.meta.json", "term_tf": {"zzz": 1.0},
                   "field_tokens": {}, "doc_len": 1, "size": 1, "start_line": 1, "num_lines": 1,
                   "chunk_idx": 0}
idx8._path_doc_ids[".agentstudio/index/code_index.meta.json"] = [999]
idx8.save_to_disk()
idx9 = CodeIndex(proj, max_files=100)
check("污染索引判不新鲜", idx9.is_index_fresh() is False)
check("污染走增量清除（而非全量）", idx9._try_incremental() is True)
check("自愈后无 meta.json 残留",
      not any((d.get("path") or "").startswith(".agentstudio/index/") for d in idx9._docs.values())
      and ".agentstudio/index/code_index.meta.json" not in idx9._file_mtimes)

shutil.rmtree(tmp, ignore_errors=True)
print(f"\n结果: {ok} 通过 / {fail} 失败")
sys.exit(1 if fail else 0)

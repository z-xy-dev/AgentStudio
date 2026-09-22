# -*- coding: utf-8 -*-
"""验证 codeindex 真增量：增量重建的结果必须与全量重建等价。"""
import os
import shutil
import tempfile
import time

import sys

# 本文件在 tests/ 下；把仓库根加入 sys.path，使 import agent.* 与位置无关
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.codeindex import CodeIndex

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

tmp = tempfile.mkdtemp(prefix="cidx_")
proj = os.path.join(tmp, "proj")
os.makedirs(proj)

print("== 准备 8 个文件（首次全量）==")
for i in range(8):
    body = "\n".join(f"    x{j} = {j}  # filler" for j in range(30))
    write(proj, f"mod{i}.py", f"def alpha_{i}():\n{body}\n    return {i}\n", mtime=1000 + i)

idx = CodeIndex(proj, max_files=100)
idx.build()
base_docs = len(idx._docs)
check("全量建出 chunk", base_docs > 0, base_docs)
r = idx.search("alpha_3", top_k=5)
check("能搜到 alpha_3", any("mod3" in x.get("path", "") for x in r), r)

print("\n== 修改 1 个文件：应走增量 ==")
write(proj, "mod3.py", "def beta_3():\n" +
      "\n".join(f"    y{j} = {j}  # filler" for j in range(30)) + "\n    return 3\n",
      mtime=2000)

idx2 = CodeIndex(proj, max_files=100)
went_incremental = idx2._try_incremental()
check("_try_incremental 返回 True（走增量而非全量）", went_incremental is True)

r_new = idx2.search("beta_3", top_k=5)
check("增量后能搜到新词 beta_3", any("mod3" in x.get("path", "") for x in r_new), r_new)
r_old = idx2.search("alpha_3", top_k=5)
check("旧词 alpha_3 不再命中 mod3", not any("mod3" in x.get("path", "") for x in r_old), r_old)
paths_in_idx = {d.get("path") for d in idx2._docs.values()}
check("未变文件仍在索引中", "mod7.py" in paths_in_idx and "mod3.py" in paths_in_idx, sorted(paths_in_idx))

print("\n== 与全量重建等价 ==")
idx3 = CodeIndex(proj, max_files=100)
idx3.build(force=True)
for q in ["beta_3", "alpha_7", "filler"]:
    a = sorted(x.get("path", "") for x in idx2.search(q, top_k=8))
    b = sorted(x.get("path", "") for x in idx3.search(q, top_k=8))
    check(f"检索 '{q}' 增量与全量结果一致", a == b, f"增量={a} 全量={b}")

print("\n== 删除文件 ==")
os.remove(os.path.join(proj, "mod5.py"))
idx4 = CodeIndex(proj, max_files=100)
check("删除后仍走增量", idx4._try_incremental() is True)
r5 = idx4.search("alpha_5", top_k=5)
check("已删除文件的词搜不到", not any("mod5" in x.get("path", "") for x in r5), r5)
check("doc 数减少", len(idx4._docs) < base_docs, f"{len(idx4._docs)} vs {base_docs}")

print("\n== 变更过大时应退回全量 ==")
for i in range(8):
    if os.path.isfile(os.path.join(proj, f"mod{i}.py")):
        write(proj, f"mod{i}.py", f"def gamma_{i}():\n    return 'rewritten'\n", mtime=3000 + i)
idx5 = CodeIndex(proj, max_files=100)
check("大批量变更时 _try_incremental 返回 False", idx5._try_incremental() is False)
idx5.build()
check("退回全量后仍能检索", any("mod1" in x.get("path", "") for x in idx5.search("gamma_1", top_k=5)))

print("\n== 容量预算可配置 ==")
from agent.codeindex import DEFAULT_MAX_FILES, DEFAULT_MAX_CHUNKS
# 断言属性而非写死数字：默认值会随模型/仓库规模调整，绑死数字是定时炸弹
check("默认文件上限够企业级仓库（>=10000）", DEFAULT_MAX_FILES >= 10000, DEFAULT_MAX_FILES)
# chunk 预算必须独立于文件数：旧实现的 max_files*10 把两层预算耦合死了，
# 文件上限一提，chunk 上限跟着变，等于换了个隐形天花板
check("chunk 预算独立于文件上限", DEFAULT_MAX_CHUNKS > DEFAULT_MAX_FILES,
      f"files={DEFAULT_MAX_FILES} chunks={DEFAULT_MAX_CHUNKS}")
i6 = CodeIndex(proj, max_files=2)
check("可显式传入上限", i6.max_files == 2, i6.max_files)
i6.build()
check("小上限时截断被记进台账", i6.truncation_info()["walk_truncated"] is True,
      i6.truncation_info())

shutil.rmtree(tmp, ignore_errors=True)
print(f"\n结果: {ok} 通过 / {fail} 失败")

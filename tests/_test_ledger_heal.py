# -*- coding: utf-8 -*-
"""账实核对与残缺自愈回归（2026-09-24 企业级探针发现）。

场景：撞过 chunks 上限的索引会"记指纹、不建 chunk"——指纹全部新鲜，
纯指纹比对永远发现不了 73% 文件的检索盲区。防线：
  1. meta 边车记 chunked_files（实际有 chunk 的文件数）+ chunks_truncated；
  2. 意外残缺（无截断记录却账实不符）→ build 转全量自愈；
  3. 预算内已知截断 → 台账吭声但不自愈（否则预算不够的项目每次 build
     都白付一次全量重建，死循环浪费）。
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import codeindex  # noqa: E402

_results = []


def check(name, cond, extra=""):
    _results.append(cond)
    print("  %s  %s%s" % ("ok  " if cond else "FAIL", name, ("  [%s]" % extra) if extra else ""))


def make_project(root, n_files, n_funcs=8):
    for i in range(n_files):
        fns = "\n".join("def fn_%d_%d():\n    return %d\n" % (i, j, j)
                        for j in range(n_funcs))
        with open(os.path.join(root, "mod_%03d.py" % i), "w", encoding="utf-8") as f:
            f.write("mod %d docstring words here\n%s" % (i, fns))


def main():
    tmp = tempfile.mkdtemp(prefix="cidx_ledger_")
    try:
        proj = os.path.join(tmp, "proj")
        os.makedirs(proj)
        make_project(proj, 40)
        cfg = {"agent": {"code_index_max_files": 1000, "code_index_max_chunks": 100000,
                         "code_index_scan_limit": 10000}}

        print("[1] 正常建索引：账实一致")
        idx = codeindex.CodeIndex(proj, config=cfg)
        idx.build()
        mt = len(idx._file_mtimes)
        paths = set(d["path"] for d in idx._docs.values())
        check("全部文件都有 chunk", len(paths) == mt, "%d/%d" % (len(paths), mt))
        check("健康索引账实核对通过", idx._check_ledger_consistency())
        check("预算未截断", not idx.stats()["truncation"]["chunks_truncated"])

        print("[2] 意外残缺（人为删 docs 不改指纹）→ build 自愈")
        # 模拟历史 bug：库里的 chunk 没了，但指纹/mtimes 还在
        victims = sorted(idx._file_mtimes)[:10]
        for rel in victims:
            for did in [d for d, dd in idx._docs.items() if dd["path"] == rel]:
                del idx._docs[did]
        idx.save_to_disk()  # 残缺状态落盘（模拟残缺版本被持久化）
        idx2 = codeindex.CodeIndex(proj, config=cfg)
        idx2.build()  # 不 force：应检测账实不符 → 自愈
        paths2 = set(d["path"] for d in idx2._docs.values())
        missing2 = sum(1 for rel in idx2._file_mtimes if rel not in paths2)
        check("自愈后账实一致", missing2 == 0, "missing=%d" % missing2)
        check("自愈后可正常检索被删文件", len(idx2.search("fn_000_1", top_k=5)) > 0)

        print("[3] 预算内截断：台账吭声但不触发自愈死循环")
        proj3 = os.path.join(tmp, "proj3")
        os.makedirs(proj3)
        make_project(proj3, 40, n_funcs=60)  # 大文件，确保撞小 chunks 上限
        cfg3 = {"agent": {"code_index_max_files": 1000, "code_index_max_chunks": 300,
                          "code_index_scan_limit": 10000}}
        idx3 = codeindex.CodeIndex(proj3, config=cfg3)
        idx3.build()
        tr = idx3.stats()["truncation"]
        check("chunks_truncated 台账如实上报", tr["chunks_truncated"])
        t0 = __import__("time").time()
        idx3b = codeindex.CodeIndex(proj3, config=cfg3)
        idx3b.build()  # 第二次 build：预算截断应被放行（不白付全量重建）
        dt = __import__("time").time() - t0
        check("预算截断的二次 build 走快路径（<5s，未转全量）", dt < 5, "%.1fs" % dt)
        check("二次 build 台账仍如实上报",
              idx3b.stats()["truncation"]["chunks_truncated"])

        print("[4] remove 兜底自愈：_path_doc_ids 不同步时一次 O(N) 重建")
        idx4 = codeindex.CodeIndex(proj, config=cfg)
        idx4.load_from_disk()
        idx4._path_doc_ids = codeindex.defaultdict(list)  # 模拟 map 丢失
        rel = sorted(idx4._file_mtimes)[0]
        n = idx4._remove_file_docs(rel)
        check("兜底全扫找回并删除该文件 chunks", n > 0, "removed=%d" % n)
        check("自愈重建的 map 覆盖其余文件", len(idx4._path_doc_ids) > 30)

    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n结果: %d 通过 / %d 失败" % (sum(_results), len(_results) - sum(_results)))
    return 0 if all(_results) else 1


if __name__ == "__main__":
    sys.exit(main())

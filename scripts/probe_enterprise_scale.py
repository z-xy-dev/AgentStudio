# -*- coding: utf-8 -*-
"""企业级规模探针：生成合成大仓库，实测 AgentStudio 全链路在规模下的表现。

测什么（每项都是"什么输入让它看似工作实则不工作"）：
  1. walk+ignore 全量扫描        —— ignore 规则在 10 万文件下走不走得动
  2. CodeIndex 冷建              —— 时间 / chunks / 内存 / 截断台账是否如实上报
  3. search_codebase 热查询      —— 延迟 + 结果是否被噪声污染
  4. 增量重建（改 200 文件）      —— 增量路径在规模下是否还是毫秒级
  5. build_repo_map              —— PageRank + 骨架的时间预算是否兜得住

用法（必须 if __name__ == "__main__"，分词并行会 spawn 子进程）：
  python scripts/probe_enterprise_scale.py --files 20000
  python scripts/probe_enterprise_scale.py --files 100000 --regen
  # 配合预算放大（参数往大配）：
  AGENTSTUDIO_INDEX_MAX_FILES=120000 AGENTSTUDIO_INDEX_MAX_CHUNKS=300000 \
  AGENTSTUDIO_INDEX_SCAN_LIMIT=200000 python scripts/probe_enterprise_scale.py --files 100000
"""
import argparse
import ctypes
import os
import random
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import codeindex  # noqa: E402
from agent.repomap import build_repo_map  # noqa: E402

REPO_ROOT = r"D:\probe_repos"

WORDS = [
    "user", "auth", "token", "cache", "queue", "order", "payment", "report",
    "export", "sync", "grid", "panel", "worker", "router", "schema", "widget",
    "stream", "buffer", "policy", "ledger", "session", "profile", "invite",
    "webhook", "billing", "invoice", "catalog", "inventory", "shipment",
    "refund", "coupon", "audit", "alert", "metric", "trace", "config",
]

# 混入 ignore 噪声目录（相对项目根）
NOISE_DIRS = ["node_modules", ".venv", "dist", "vendor"]


def working_set_bytes():
    """当前进程工作集（Windows psapi），拿不到返回 -1。"""
    try:

        class PMC(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        h = ctypes.windll.kernel32.GetCurrentProcess()
        # Win7+ 实际导出在 kernel32（K32 前缀）；老 psapi.dll 只在旧系统
        ok = ctypes.windll.kernel32.K32GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb)
        if not ok:
            ok = ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb)
        return pmc.WorkingSetSize if ok else -1
    except Exception:
        return -1


def mb(n):
    return "%.0f MB" % (n / 1048576.0) if n > 0 else "n/a"


def _count_source(root):
    """数 src/ 下的 .py 文件，判断已有仓库是否完整（避免误用半途仓库）。"""
    n = 0
    src = os.path.join(root, "src")
    for dirpath, _dirs, files in os.walk(src):
        n += sum(1 for f in files if f.endswith(".py"))
    return n


def _fname(rng, i):
    return "%s_%s_handler_%d" % (rng.choice(WORDS), rng.choice(WORDS), i)


def _cname(rng, i):
    return "".join(w.capitalize() for w in rng.sample(WORDS, 2)) + str(i)


def _py_body(rng, siblings, idx, big=False):
    """一个有真实感的模块：import 同包兄弟模块 + 类 + 函数 + 中文注释。"""
    n_lines = rng.randint(600, 1200) if big else rng.randint(80, 200)
    lines = [
        '"""%s 模块：自动生成的企业风格代码，用于规模探针。"""' % ("模块" + str(idx)),
        "import os",
        "import json",
    ]
    imports = rng.sample(siblings, min(3, len(siblings))) if siblings else []
    for sib in imports:
        lines.append("from .%s import %s" % (sib, _fname(rng, hash(sib) % 1000)))
    lines.append("")
    defined = []
    ci = 0
    while len(lines) < n_lines:
        ci += 1
        fn = _fname(rng, idx * 100 + ci)
        cls = _cname(rng, idx * 100 + ci)
        defined.append(fn)
        lines += [
            "",
            "class %s:" % cls,
            '    """%s 相关的处理器，状态保留在实例内。"""' % rng.choice(WORDS),
            "    def __init__(self):",
            "        self._cache = {}",
            "        self._policy = %r" % rng.choice(WORDS),
            "",
            "    def apply(self, payload):",
            "        # 归一化入参，缺省值兜底（见文档 第%d节）" % ci,
            "        if not isinstance(payload, dict):",
            "            raise ValueError('payload must be dict')",
            "        key = payload.get('id') or self._policy",
            "        if key in self._cache:",
            "            return self._cache[key]",
            "        result = self._compute(payload)",
            "        self._cache[key] = result",
            "        return result",
            "",
            "    def _compute(self, payload):",
            "        return {'ok': True, 'n': len(payload)}",
            "",
            "",
            "def %s(items, *, strict=False):" % fn,
            '    """批处理入口：严格模式逐条校验，否则跳过坏行。"""',
            "    out = []",
            "    for it in items or []:",
            "        try:",
            "            out.append(_transform(it))",
            "        except Exception:",
            "            if strict:",
            "                raise",
            "            continue",
            "    return out",
            "",
            "",
            "def _transform(item):",
            "    return {k: v for k, v in item.items() if v is not None}",
        ]
    return "\n".join(lines), defined


def generate_repo(root, target_files, seed=42):
    """生成合成企业仓库。返回实际可索引源文件数。"""
    rng = random.Random(seed)
    t0 = time.time()
    os.makedirs(root, exist_ok=True)
    # 根级文档
    with open(os.path.join(root, "README.md"), "w", encoding="utf-8") as f:
        f.write("# 合成企业仓库（探针用，%d 文件目标）\n" % target_files)
    made = 0
    pkg_i = 0
    while made < target_files:
        pkg_i += 1
        pkg = "src/services/service_%03d" % pkg_i
        os.makedirs(os.path.join(root, pkg), exist_ok=True)
        n_here = min(rng.randint(20, 60), target_files - made)
        siblings = ["sib_%d" % j for j in range(n_here)]
        for j in range(n_here):
            rel = os.path.join(pkg, "sib_%d.py" % j)
            body, _ = _py_body(rng, siblings, j, big=(j % 50 == 7))
            with open(os.path.join(root, rel), "w", encoding="utf-8") as f:
                f.write(body)
            made += 1
            if made >= target_files:
                break
    # ignore 噪声：约源文件 30% 的 junk（应被 ignore 挡住，不进索引）
    noise_target = int(target_files * 0.3)
    per_dir = noise_target // len(NOISE_DIRS)
    for nd in NOISE_DIRS:
        ndir = os.path.join(root, nd, "pkg_a")
        os.makedirs(ndir, exist_ok=True)
        ext = ".py" if nd in (".venv",) else ".js"
        for j in range(per_dir):
            with open(os.path.join(ndir, "junk_%d%s" % (j, ext)), "w",
                      encoding="utf-8") as f:
                f.write("// junk noise %d\nvar x%d=%d;\n" % (j, j, j))
    print("[gen] %d source files + %d noise files, %.1fs"
          % (made, noise_target, time.time() - t0))
    return made


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", type=int, default=20000)
    ap.add_argument("--regen", action="store_true")
    ap.add_argument("--skip-gen", action="store_true")
    args = ap.parse_args()

    repo = os.path.join(REPO_ROOT, "repo_%dk" % (args.files // 1000))
    print("=" * 64)
    print("[probe] repo=%s  budgets: max_files=%d max_chunks=%d scan_limit=%d"
          % (repo, codeindex.DEFAULT_MAX_FILES, codeindex.DEFAULT_MAX_CHUNKS,
             codeindex.DEFAULT_SCAN_LIMIT))

    if args.skip_gen:
        print("[gen] skipped (--skip-gen)")
    else:
        # 永不 rmtree（托管解释器有批量删除闸）：目录已存在且源文件数对得上就复用，
        # 否则生成到带序号的新目录，旧目录留给用户手动清理。
        base = os.path.join(REPO_ROOT, "repo_%dk" % (args.files // 1000))
        cand = base
        k = 1
        while os.path.isdir(cand) and _count_source(cand) != args.files:
            if args.regen or k >= 5:
                cand = "%s_r%d" % (base, k)
            else:
                break
            k += 1
        repo = cand
        if os.path.isdir(repo) and _count_source(repo) == args.files:
            print("[gen] reuse existing repo %s" % repo)
        else:
            os.makedirs(repo, exist_ok=True)
            generate_repo(repo, args.files)

    # ── 1. walk + ignore ──
    idx = codeindex.CodeIndex(repo, config={"agent": {}})
    t0 = time.time()
    files = idx._walk_files()
    t_walk = time.time() - t0
    print("[1] walk+ignore: %d files in %.2fs (%.0f files/s)"
          % (len(files), t_walk, len(files) / max(t_walk, 1e-9)))

    # ── 2. 冷建 ──
    idir = os.path.join(repo, ".agentstudio", "index")
    shutil.rmtree(idir, ignore_errors=True)
    t0 = time.time()
    idx.build()
    t_cold = time.time() - t0
    st = idx.stats()
    tr = st.get("truncation") or {}
    print("[2] cold build: %.1fs (%.0f files/s)  docs=%d files=%d ws=%s"
          % (t_cold, st.get("num_files", 0) / max(t_cold, 1e-9),
             st.get("num_docs", -1), st.get("num_files", -1),
             mb(working_set_bytes())))
    print("    ledger: files_total=%s files_kept=%s files_dropped=%s "
          "walk_trunc=%s chunks_trunc=%s scan_trunc=%s"
          % (tr.get("files_total", "?"), tr.get("files_kept", "?"),
             tr.get("files_dropped", "?"), tr.get("walk_truncated", "?"),
             tr.get("chunks_truncated", "?"), tr.get("scan_truncated", "?")))

    # ── 3. 热查询 ──
    rng = random.Random(7)
    qs = ["payment invoice refund handler", "session token cache policy",
          "widget grid export", _fname(rng, 42), "不存在的符号zzz"]
    lat = []
    for q in qs:
        t0 = time.time()
        hits = idx.search(q, top_k=10)
        lat.append((time.time() - t0) * 1000)
        print("[3] query %r -> %d hits in %.1fms" % (q[:30], len(hits), lat[-1]))
    print("    latency avg=%.1fms max=%.1fms" % (sum(lat) / len(lat), max(lat)))

    # ── 4. 增量重建：改 200 个文件 ──
    victims = files[:: max(1, len(files) // 200)][:200]
    t0 = time.time()
    for fp, _rel in victims:
        with open(fp, "a", encoding="utf-8") as f:
            f.write("\n\ndef hotfix_probe_%d():\n    return 1\n"
                    % (time.time_ns() % 100000))
    n_victims = len(victims)
    idx._fp_cache = None
    t0 = time.time()
    idx.build()
    t_incr = time.time() - t0
    print("[4] incremental rebuild after %d file changes: %.2fs"
          % (n_victims, t_incr))

    # ── 5. repo map ──
    t0 = time.time()
    rmap = build_repo_map(repo, config={"agent": {}})
    t_map = time.time() - t0
    print("[5] repo_map: %.2fs, %d chars, head=%r"
          % (t_map, len(rmap), rmap[:80] if rmap else ""))

    print("[final] working set: %s" % mb(working_set_bytes()))
    print("=" * 64)


if __name__ == "__main__":
    main()

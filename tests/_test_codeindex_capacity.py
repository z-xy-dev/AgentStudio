"""代码索引容量预算回归（2026-09-22）

针对的缺陷：`_walk_files()` 原来在 `len(files) >= max_files` 时直接 break，
按 os.walk 的**遍历顺序**砍掉整个子目录，而且一声不吭。表现是"某个模块
凭空消失"，检索看着正常、其实残缺，模型会拿着不完整的证据下结论。

改后两层预算独立（文件数 / 切块数），真要截断时按启发式保留主干源码，
并且必须记进 truncation_info() 并对用户吭声。

反向用例说明见 E 节：不做对照的话，"把所有文件都留下"也能全绿。
"""
import os
import sys
import time
import shutil
import atexit

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from agent import codeindex
from agent.codeindex import CodeIndex, _file_priority, _resolve_int
from agent.tools.codebase import _truncation_warning

_ok = 0
_fail = 0


def check(name, cond, extra=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print("  PASS  " + name)
    else:
        _fail += 1
        print("  FAIL  " + name + (("  " + str(extra)) if extra else ""))


# ── 运行容器：所有沙盒塞在一个目录下，退出时一次 rmtree ──
# （本机桌面路径删除 0.4~0.9s/次，分多次删会把测试拖到几十秒）
BASE = os.path.join(HERE, "_tmp_codeindex")
RUN = os.path.join(BASE, "run_%d_%d" % (os.getpid(), int(time.time())))
os.makedirs(RUN, exist_ok=True)


def _reap_stale():
    """回收上次跑到一半留下的容器（进程被杀时 atexit 可能没跑完）。"""
    try:
        if not os.path.isdir(BASE):
            return
        now = time.time()
        for name in os.listdir(BASE):
            p = os.path.join(BASE, name)
            if not os.path.isdir(p) or p == RUN:
                continue
            try:
                if now - os.path.getmtime(p) > 300:
                    shutil.rmtree(p, ignore_errors=True)
            except Exception:
                pass
    except Exception:
        pass


def _cleanup():
    shutil.rmtree(RUN, ignore_errors=True)


_reap_stale()
atexit.register(_cleanup)


def make_project(name, spec):
    """spec: {目录前缀: 文件数}。每个文件写入唯一标识符便于检索验证。"""
    proj = os.path.join(RUN, name)
    os.makedirs(proj, exist_ok=True)
    for d, n in spec.items():
        sub = os.path.join(proj, d)
        os.makedirs(sub, exist_ok=True)
        for i in range(n):
            token = "%s_%s_%03d" % (d.replace("/", "_").strip("_"), d.replace("/", "_").strip("_"), i)
            with open(os.path.join(sub, "f%03d.py" % i), "w", encoding="utf-8") as f:
                f.write("def %s():\n    return %d\n" % (token, i))
    return proj


def count_prefix(idx, prefix):
    return sum(1 for rel in idx._file_mtimes if rel.startswith(prefix))


print("== A. 默认预算不再截断常规仓库 ==")
proj_a = make_project("a_normal", {"src/": 40, "tests/": 30, "docs/": 20})
idx_a = CodeIndex(proj_a)
check("默认文件上限 >= 10000", idx_a.max_files >= 10000, idx_a.max_files)
check("默认切块上限 > 文件上限", idx_a.max_chunks > idx_a.max_files,
      (idx_a.max_files, idx_a.max_chunks))
idx_a.build()
t_a = idx_a.truncation_info()
check("90 个文件的仓库不被截断", t_a["walk_truncated"] is False, t_a)
check("文件全部入索引", t_a["files_kept"] == 90, t_a)
check("台账记录了扫描总数", t_a["files_total"] == 90, t_a)

print("\n== B. 真要截断时保留主干源码（核心改进）==")
# spec/ 字典序在 src/ 之前：若退回"按遍历顺序砍"，主干会被测试文件挤掉
proj_b = make_project("b_trunc", {"spec/": 80, "src/": 60})
idx_good = CodeIndex(proj_b, max_files=100)
idx_good.build()
good_src = count_prefix(idx_good, "src/")
good_spec = count_prefix(idx_good, "spec/")
tg = idx_good.truncation_info()
check("主干源码全部保留（60/60）", good_src == 60, {"src": good_src, "spec": good_spec})
check("测试目录被裁掉一部分", good_spec < 80, good_spec)
check("台账：扫描 140 / 保留 100 / 丢弃 40",
      (tg["files_total"], tg["files_kept"], tg["files_dropped"]) == (140, 100, 40), tg)
check("台账标记 walk_truncated", tg["walk_truncated"] is True, tg)
check("能检索到主干源码里的符号",
      any("src" in r.get("path", "") for r in idx_good.search("src_src_059", top_k=5)),
      idx_good.search("src_src_059", top_k=3))

print("\n== C. 截断必须吭声 ==")
warn = _truncation_warning(tg)
check("有裁剪时给出警告文案", bool(warn), warn)
check("警告里说明保留/总数", ("140" in warn) and ("100" in warn), warn)
check("警告里给出可执行建议", ("code_index_max_files" in warn) or ("agentstudioignore" in warn), warn)
check("没裁剪时不吭声", _truncation_warning(idx_a.truncation_info()) == "",
      _truncation_warning(idx_a.truncation_info()))
check("空输入不吭声", _truncation_warning(None) == "")
check("stats 里带 truncation 段", idx_good.stats().get("truncation", {}).get("walk_truncated") is True)
check("切块上限也会进话术",
      "切块数已达上限" in _truncation_warning({"chunks_truncated": True, "max_chunks": 77}),
      _truncation_warning({"chunks_truncated": True, "max_chunks": 77}))

print("\n== D. 切块预算独立于文件数 ==")
# 用独立目录，确保走全量重建而不是增量（增量会复用磁盘上已有的 chunk）
proj_d = make_project("d_chunks", {"src/": 20})
idx_d = CodeIndex(proj_d, config={"agent": {"code_index_max_chunks": 5}})
check("config 里的切块上限生效", idx_d.max_chunks == 5, idx_d.max_chunks)
idx_d.build()
check("撞到切块上限会被记账", idx_d.truncation_info()["chunks_truncated"] is True,
      idx_d.truncation_info())
check("切块截断不等于文件截断", idx_d.truncation_info()["walk_truncated"] is False,
      idx_d.truncation_info())
# 重启/换进程后索引是从磁盘加载的，那时同样要记账，
# 否则"第一次搜索不报、第二次才报"，最难排查
idx_d2 = CodeIndex(proj_d, config={"agent": {"code_index_max_chunks": 5}})
loaded = idx_d2.load_from_disk()
check("磁盘索引能被加载", loaded is True)
check("磁盘索引超预算也记账", idx_d2.truncation_info()["chunks_truncated"] is True,
      idx_d2.truncation_info())

print("\n== E. 反向用例：不按重要性排序就保不住主干 ==")
_orig_priority = codeindex._file_priority
try:
    codeindex._file_priority = lambda rel: 0.0  # 退化为"只看路径字典序"
    idx_bad = CodeIndex(proj_b, max_files=100)
    idx_bad.build()
    bad_src = count_prefix(idx_bad, "src/")
finally:
    codeindex._file_priority = _orig_priority
check("退化后主干源码保不住（明显少于 60）", bad_src < good_src,
      {"good_src": good_src, "bad_src": bad_src})
check("还原后打分函数恢复", codeindex._file_priority is _orig_priority)

print("\n== F. 配置解析不吞合法值 ==")
check("None 回落默认", _resolve_int(None, 7) == 7)
check("空串回落默认", _resolve_int("", 7) == 7)
check("非法字符串回落默认", _resolve_int("abc", 7) == 7)
check("字符串数字生效", _resolve_int("3000", 7) == 3000)
check("小于下限回落默认", _resolve_int(0, 7) == 7)
check("config 里的文件上限生效",
      CodeIndex(proj_a, config={"agent": {"code_index_max_files": 11}}).max_files == 11)

print("\n== G. 打分函数本身 ==")
check("主干目录优先于测试目录", _file_priority("src/a.py") > _file_priority("tests/a.py"),
      (_file_priority("src/a.py"), _file_priority("tests/a.py")))
check("测试目录优先于构建产物", _file_priority("tests/a.py") > _file_priority("dist/a.py"),
      (_file_priority("tests/a.py"), _file_priority("dist/a.py")))
check("压缩产物被降权", _file_priority("a.min.js") < _file_priority("a.js"),
      (_file_priority("a.min.js"), _file_priority("a.js")))
check("同分时浅路径优先", _file_priority("a.py") > _file_priority("x/y/z/a.py"),
      (_file_priority("a.py"), _file_priority("x/y/z/a.py")))

print("\n== H. 源码留痕 ==")
src = open(os.path.join(ROOT, "agent", "codeindex.py"), encoding="utf-8").read()
check("不再有按文件数硬砍的 break", "if len(files) >= self.max_files:" not in src)
check("切块上限不再耦合文件数", "self.max_files * 10" not in src)
check("truncation_info 已定义", "def truncation_info(self)" in src)
check("stats 对外暴露 truncation", "'truncation': self.truncation_info()" in src)
cb = open(os.path.join(ROOT, "agent", "tools", "codebase.py"), encoding="utf-8").read()
check("搜索结果里带截断警告", "_truncation_warning" in cb and "out.append(warn)" in cb)

print("\n结果: %d 通过 / %d 失败" % (_ok, _fail))
sys.exit(1 if _fail else 0)

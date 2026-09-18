#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""一键跑完项目全部回归测试。

用法：
    python _run_all_tests.py            # 跑全部
    python _run_all_tests.py render     # 只跑名字含 render 的

解释器与 node 的查找顺序（不写死机器专属路径）：
    Python : 环境变量 AGENTSTUDIO_PYTHON → 当前解释器 sys.executable
    Node   : 环境变量 AGENTSTUDIO_NODE / NODE_BIN → PATH 上的 node
             → 各平台常见安装位置
    找不到 node 时 JS 测试会**显式跳过**并提示（不静默算作通过）。

JS 测试需要 jsdom：把含 jsdom 的 node_modules 目录设进 NODE_PATH，
或设 AGENTSTUDIO_NODE_PATH 环境变量。
"""
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
TESTS_DIR = os.path.join(ROOT, "tests")


def _find_python():
    for k in ("AGENTSTUDIO_PYTHON", "AGENTSTUDIO_PY"):
        v = os.environ.get(k)
        if v and os.path.isfile(v):
            return v
    return sys.executable


def _find_node():
    for k in ("AGENTSTUDIO_NODE", "NODE_BIN", "NODE_EXE"):
        v = os.environ.get(k)
        if v and os.path.isfile(v):
            return v
    for name in ("node", "nodejs"):
        v = shutil.which(name)
        if v:
            return v
    for c in (r"C:\Program Files\nodejs\node.exe",
              r"C:\Program Files (x86)\nodejs\node.exe",
              "/usr/local/bin/node", "/usr/bin/node"):
        if os.path.isfile(c):
            return c
    return None


PY = _find_python()
NODE = _find_node()


def _find_node_path():
    """含 jsdom 的 node_modules 目录。"""
    for k in ("AGENTSTUDIO_NODE_PATH", "NODE_PATH"):
        v = os.environ.get(k)
        if v and os.path.isdir(v):
            return v
    # 常见布局：<某根>/workspace/node_modules，而 node.exe 在
    # <某根>/<发行版>/node.exe 或 <某根>/versions/<版本>/node.exe。
    # 所以从 node.exe 逐级向上找 workspace/node_modules。
    if NODE:
        d = os.path.dirname(os.path.abspath(NODE))
        for _ in range(4):
            guess = os.path.join(d, "workspace", "node_modules")
            if os.path.isdir(os.path.join(guess, "jsdom")):
                return guess
            parent = os.path.dirname(d)
            if parent == d:
                break
            d = parent
    local = os.path.join(ROOT, "node_modules")   # 用户自己 npm i 的情况
    if os.path.isdir(local):
        return local
    return None


NODE_PATH = _find_node_path()

SUMMARY = re.compile(
    r"(结果\s*[:：].*"
    r"|PASS\s+\d+\s*/\s*FAIL\s+\d+"
    r"|共\s*\d+\s*项.*"
    r"|全部通过.*"
    r"|\d+\s*通过\s*/\s*\d+\s*失败.*)"
)
# 有些脚本即使有失败也返回 0，必须从结果行里再判一次
FAILED_N = re.compile(r"(?:/\s*|FAIL\s+)(\d+)\s*失败|FAIL\s+(\d+)")


def is_failed(code, summary):
    """退出码非 0，或结果行里失败数 > 0，都算失败。"""
    if code != 0:
        return True
    m = FAILED_N.search(summary or "")
    return bool(m) and int(m.group(1) or m.group(2) or 0) > 0


def discover(kw):
    """按 (目录, 文件名) 返回测试脚本。

    主目录是 tests/；同时兼容仍留在仓库根的 _test_*（便于渐进迁移）。
    返回相对仓库根的路径（如 "tests/_test_budget.py"），便于打印与定位。
    """
    out = []
    roots = [TESTS_DIR, ROOT]
    for d in roots:
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if not (f.startswith("_test_") and (f.endswith(".py") or f.endswith(".js"))):
                continue
            if kw and not any(k in f for k in kw):
                continue
            rel = os.path.relpath(os.path.join(d, f), ROOT)
            if rel not in out:
                out.append(rel)
    return out


def _containers_snapshot():
    """快照 tests/_tmp_*/run_* 下的容器目录名（集合）。

    ★ 为什么需要它：用 `capture_output=True` 抓子进程输出时，子进程的 `atexit`
      会**跑不完**（管道先关），于是测试自建的"运行容器"会留下来。
      本机 Desktop 下删一个目录要 0.4~0.9 秒，不清理会越积越多。
      测试自己的 120 秒自愈在交互式使用下够用，但**批量跑完立刻又跑下一轮**
      时会积压 —— 运行器层面顺手清是最省事的一处修。
    """
    out = set()
    try:
        tmps = [d for d in os.listdir(TESTS_DIR) if d.startswith("_tmp_")]
    except OSError:
        return out
    for t in tmps:
        p = os.path.join(TESTS_DIR, t)
        try:
            for n in os.listdir(p):
                if n.startswith("run_") and os.path.isdir(os.path.join(p, n)):
                    out.add(os.path.join(t, n))
        except OSError:
            continue
    return out


_SWEEP_MIN_AGE = 5.0      # 只清理"新产生且已存在这么久"的容器，见 _sweep_new_containers


def _sweep_new_containers(before):
    """删掉"本次执行新产生的、且已经跑完的"容器。

    ★★ 并行下必须加**年龄门槛**（2026-09-19 踩到，导致 3 个脚本假失败）：
      最初只比 `before/after` 快照就删，结果并行时脚本 A 刚建好容器、
      脚本 B 的 finally 把它当"新产生的"删掉 → A 随后
      `FileNotFoundError: [Errno 3] 系统找不到指定的路径` 直接崩。
      快照在并行下**根本不可靠**：B 的 before 是在 A 建容器之前拍的。

      所以只删"新产生 **且** 超过 `_SWEEP_MIN_AGE` 秒"的 —— 一个正常的测试脚本
      不会让容器空置这么久，而真正遗留的容器很快就够龄。实时性让位给正确性：
      删不掉的交给测试自己的 120 秒自愈，只是延后一点。
    """
    now = time.time()
    for rel in _containers_snapshot() - before:
        p = os.path.join(TESTS_DIR, rel)
        try:
            if now - os.path.getmtime(p) < _SWEEP_MIN_AGE:
                continue          # 太新：可能是并发兄弟进程正在用，绝不动
        except OSError:
            continue
        shutil.rmtree(p, ignore_errors=True)


def run(rel):
    """rel 是相对仓库根的路径。cwd 固定为仓库根，让脚本内相对资源可解析。"""
    full = os.path.join(ROOT, rel)
    if rel.endswith(".js"):
        if not NODE:
            return 127, "跳过：未找到 node（设 AGENTSTUDIO_NODE 或安装 node）"
        cmd = [NODE, full]
        env = dict(os.environ)
        if NODE_PATH:
            env["NODE_PATH"] = NODE_PATH
    else:
        cmd = [PY, full]
        env = dict(os.environ)
    before = _containers_snapshot()
    try:
        p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600, env=env)
        out = (p.stdout or "") + "\n" + (p.stderr or "")
        lines = [l.strip() for l in out.splitlines() if SUMMARY.search(l)]
        if lines:
            summary = lines[-1]
        else:
            tail = [l.strip() for l in out.splitlines() if l.strip()]
            summary = tail[-1][:70] if tail else "(无输出)"
        return p.returncode, summary
    except subprocess.TimeoutExpired:
        return 124, "超时（>600s）"
    finally:
        # 无论成败都清（超时/崩溃时进程可能被强杀，更会留容器）
        _sweep_new_containers(before)


def _parse_jobs(argv):
    """解析并行度。

    默认 = CPU 核数，夹在 2~8 之间。这组边界是有依据的：
      · 下界 2：脚本里 90% 的耗时是"等子进程"（Python/node 启动 + 网络 timeout），
        并行 2 路就能拿到接近一半的收益，且对资源几乎无压力。
      · 上界 8：这些测试里有若干会真起进程、真扫端口、真读写临时目录，
        并发过高会互相争抢（尤其端口类测试）反而更慢，还可能诱发偶发失败。
    `--serial` / `-s` 强制串行（排障时用，输出与旧版逐行一致）；
    `--jobs N` / `-j N` 显式指定。显式值不受 2~8 夹取，只兜底到 >=1。
    """
    jobs = None
    serial = False
    args = list(argv)
    for i, a in enumerate(args):
        if a in ("--serial", "-s"):
            serial = True
        elif a in ("--jobs", "-j") and i + 1 < len(args):
            try:
                jobs = int(args[i + 1])
            except ValueError:
                pass
        elif a.startswith("--jobs=") or a.startswith("-j="):
            try:
                jobs = int(a.split("=", 1)[1])
            except ValueError:
                pass
    if serial:
        return 1
    if jobs is not None:
        return max(1, jobs)
    try:
        n = os.cpu_count() or 4
    except Exception:
        n = 4
    return max(2, min(8, n))


def _run_parallel(files, jobs):
    """并行跑，但**返回结果严格保持 files 的原顺序**。

    为什么要保序：回归输出是要跟历史日志逐行对比的（找"哪个脚本从 OK 变 FAIL"），
    顺序一乱这个对比就废了。所以并行只影响执行，不影响呈现。

    另一个要点：并行度靠 semaphore 限流，不用"切片分批"——切片会让慢脚本
    （port_doctor 56s）拖住整批末尾，而限流是"谁先完谁先领下一个"，更趋近最优。
    """
    import threading
    out = [None] * len(files)
    sem = threading.Semaphore(jobs)
    lock = threading.Lock()

    def worker(idx, rel):
        with sem:
            try:
                code, summary = run(rel)
            except Exception as e:  # 子进程层意外，别拖垮整批
                code, summary = 1, "运行器异常：%s" % type(e).__name__
            with lock:
                out[idx] = (rel, code, summary)

    threads = []
    for i, rel in enumerate(files):
        t = threading.Thread(target=worker, args=(i, rel), daemon=False)
        t.start()
        threads.append(t)
    for t in threads:
        t.join()
    # 兜底：极端情况下某条没落值，标成失败而不是静默丢失
    for i, rel in enumerate(files):
        if out[i] is None:
            out[i] = (rel, 1, "（未收集到结果）")
    return out


def main():
    kw = [a for a in sys.argv[1:] if not a.startswith("-")]
    # 并行度：默认 CPU 核数（夹在 2~8），--serial / -s 强制串行，--jobs N / -j N 指定
    jobs = _parse_jobs(sys.argv[1:])
    files = discover(kw)
    if not files:
        print("没有匹配的测试脚本")
        return 1
    print("AgentStudio 回归测试 · 共 %d 个脚本" % len(files))
    print("  测试目录   : %s" % TESTS_DIR)
    print("  解释器     : %s" % PY)
    print("  node       : %s" % (NODE or "（未找到，JS 测试将跳过）"))
    print("  NODE_PATH  : %s" % (NODE_PATH or "（未设置，jsdom 测试可能失败）"))
    print("  并行度     : %s" % (jobs if jobs > 1 else "1（串行）"))
    print()

    if jobs <= 1:
        results = [(f,) + run(f) for f in files]
    else:
        results = _run_parallel(files, jobs)

    bad = []
    skipped = []
    for f, code, summary in results:
        if code == 127:
            skipped.append(f)
            print("  [SKIP] %-30s %s" % (f, summary))
            continue
        failed = is_failed(code, summary)
        flag = "FAIL" if failed else "OK  "
        print("  [%s] %-30s %s" % (flag, f, summary))
        if failed:
            bad.append(f)
    print()
    if bad:
        print("失败 %d 个：%s" % (len(bad), ", ".join(bad)))
        return 1
    if skipped:
        print("通过 %d 个脚本，跳过 %d 个（%s）"
              % (len(files) - len(skipped), len(skipped), ", ".join(skipped)))
    else:
        print("全部通过（%d 个脚本）" % len(files))
    return 0


if __name__ == "__main__":
    sys.exit(main())

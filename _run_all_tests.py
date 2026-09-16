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


def main():
    kw = [a for a in sys.argv[1:] if not a.startswith("-")]
    files = discover(kw)
    if not files:
        print("没有匹配的测试脚本")
        return 1
    print("AgentStudio 回归测试 · 共 %d 个脚本" % len(files))
    print("  测试目录   : %s" % TESTS_DIR)
    print("  解释器     : %s" % PY)
    print("  node       : %s" % (NODE or "（未找到，JS 测试将跳过）"))
    print("  NODE_PATH  : %s" % (NODE_PATH or "（未设置，jsdom 测试可能失败）"))
    print()
    bad = []
    skipped = []
    for f in files:
        code, summary = run(f)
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

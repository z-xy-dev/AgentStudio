#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""工具卡高度测试的"元测试"：守住它的两个前提，防止测试自己悄悄失效。

背景：`_test_toolcard_height.py` 用 headless Chrome 量真实盒模型，它依赖两件事：
    A. harness 页要能加载到项目根的 `static/css/app.css`（否则量到的全是默认样式，
       所有断言要么恒真要么恒假 —— 测试变成摆设）；
    B. 它必须**真的对 CSS 退化敏感**（把 `.tool-block` 的 `white-space: normal`
       改回 `pre-wrap` 就应该红）。只验证"现在是绿的"是不够的。

这个脚本就是来证明这两点，外加守住 harness 的落盘位置：
    C. harness 不许再写进项目根目录（历史 bug：每跑一次根目录多一个 `_tc_*.html`）；
    D. 运行容器要能自愈（`atexit` 没跑完留下的旧容器，下次运行自动回收）。

用法：python _test_toolcard_meta.py    （会临时改 app.css 再还原，字节级校验还原结果）
"""
import io
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))     # .../AgentStudio/tests
ROOT = os.path.dirname(HERE)                           # .../AgentStudio
TARGET = os.path.join(HERE, "_test_toolcard_height.py")
CSS = os.path.join(ROOT, "static", "css", "app.css")
CONTAINER_BASE = os.path.join(HERE, "_tmp_toolcard")

PASS = 0
FAIL = 0
FAILED_NAMES = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok]   %s" % name)
    else:
        FAIL += 1
        FAILED_NAMES.append(name)
        print("  [FAIL] %s  %s" % (name, detail))


def run_target():
    """跑被测脚本，返回 (退出码, 结果行)。

    ★ 为什么跑完要顺手清容器：本脚本用 `capture_output=True` 抓子进程输出，
      子进程的 `atexit` 会**跑不完**（管道先关），于是 `_test_toolcard_height.py`
      每被调用一次就留下一个容器目录。元测试要调它 7~8 次 → 残留会积一片。
      「等 120 秒让自愈回收」在交互式使用下够用，但在**一次性跑很多次**的场景会
      明显积压，所以这里主动清掉"本次调用新产生的"容器。
    """
    before = set(_containers())
    p = subprocess.run([sys.executable, "-X", "utf8", TARGET], cwd=ROOT,
                       capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=300)
    # 只删"这次新冒出来的"，绝不动别的（并发兄弟进程的容器在 before 里，天然被保护）
    for name in set(_containers()) - before:
        shutil.rmtree(os.path.join(CONTAINER_BASE, name), ignore_errors=True)
    lines = [l.strip() for l in (p.stdout or "").splitlines() if "结果:" in l]
    return p.returncode, (lines[-1] if lines else "(无结果行)")


def _containers():
    """当前存在的容器目录名列表（容器根不存在时返回空）。"""
    try:
        return [n for n in os.listdir(CONTAINER_BASE)
                if n.startswith("run_") and os.path.isdir(os.path.join(CONTAINER_BASE, n))]
    except OSError:
        return []


def _toolblock_ws_span(src):
    """定位 `.tool-block { ... }` 块内 `white-space: normal` 的 (start, end)。

    必须用花括号配平切块 —— 全文件里有 6 处 `white-space: normal`，
    先前拿"第一处"当修复点改，结果改错了地方，反向用例假通过。
    """
    m = re.search(r"(?m)^\.tool-block\s*\{", src)
    if not m:
        return None
    i = src.index("{", m.start())
    depth = 0
    j = i
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                break
    w = re.search(r"white-space:\s*normal", src[i:j])
    if not w:
        return None
    return i + w.start(), i + w.end()


def main():
    # ---------- 前提 B：修复点必须存在且唯一可定位 ----------
    src = io.open(CSS, encoding="utf-8").read()
    span = _toolblock_ws_span(src)
    check("app.css 里能定位到 .tool-block 的 white-space 修复点", span is not None,
          "找不到 `.tool-block { ... white-space: normal }`，元测试无法继续")
    if span is None:
        print()
        print("结果: %d 通过 / %d 失败" % (PASS, FAIL))
        return 1
    line_no = src[:span[0]].count("\n") + 1
    print("       修复点位置: app.css:%d" % line_no)

    all_normal = re.findall(r"white-space:\s*normal", src)
    check("全文件有多个 white-space: normal（所以必须按块定位，不能取第一处）",
          len(all_normal) > 1, "只有 %d 处" % len(all_normal))

    # ---------- 前提 A/B：基线绿 + 改坏必红 + 还原复绿 ----------
    rc0, r0 = run_target()
    check("基线（未改坏）通过", rc0 == 0, "rc=%d %s" % (rc0, r0))

    patched = src[:span[0]] + "white-space: pre-wrap" + src[span[1]:]
    try:
        io.open(CSS, "w", encoding="utf-8", newline="").write(patched)
        rc1, r1 = run_target()
    finally:
        io.open(CSS, "w", encoding="utf-8", newline="").write(src)
    restored = io.open(CSS, encoding="utf-8").read() == src

    check("把修复点改回 pre-wrap 时测试会红（对退化敏感）", rc1 != 0,
          "改坏后仍 rc=0 —— 测试是摆设，CSS 退化抓不到")
    check("app.css 已按字节还原", restored, "还原后内容与原始不一致！")
    print("       改坏后: rc=%d %s" % (rc1, r1))

    rc2, r2 = run_target()
    check("还原后恢复通过（证明确实是改动导致的红）", rc2 == 0, "rc=%d %s" % (rc2, r2))

    # ---------- 前提 C：harness 不再落到项目根目录 ----------
    stray_before = set(f for f in os.listdir(ROOT) if f.startswith("_tc_"))
    run_target()
    stray_after = set(f for f in os.listdir(ROOT) if f.startswith("_tc_"))
    new_stray = stray_after - stray_before
    check("跑一次不会往项目根目录新增 _tc_*.html", not new_stray,
          "新增了 %s —— harness 还在往根目录写" % sorted(new_stray))

    check("harness 落盘在 tests/_tmp_toolcard 下", os.path.isdir(CONTAINER_BASE),
          "容器根目录不存在：%s" % CONTAINER_BASE)

    # ---------- 前提 C-2：元测试自己也不许积容器 ----------
    # 元测试要调被测脚本 7~8 次；捕获输出会让子进程 atexit 跑不完、每次留一个容器。
    # run_target() 现在会顺手清掉"本次新产生的"，这条断言就是守住它别退化。
    n_before = len(_containers())
    run_target()
    n_after = len(_containers())
    check("元测试调完被测脚本后不留新容器", n_after <= n_before,
          "容器数 %d → %d，run_target 的顺手清理失效了" % (n_before, n_after))

    # ---------- 前提 D：容器自愈 ----------
    # 伪造一个"5 分钟前"的旧容器 + 一个"刚建"的新容器
    old = os.path.join(CONTAINER_BASE, "run_111111_%d" % int(time.time() - 300))
    fresh = os.path.join(CONTAINER_BASE, "run_222222_%d" % int(time.time()))
    os.makedirs(old, exist_ok=True)
    os.makedirs(fresh, exist_ok=True)
    try:
        with io.open(os.path.join(old, "junk.html"), "w", encoding="utf-8") as f:
            f.write("stale")
        run_target()
        check("超过 120 秒的旧容器被自动回收", not os.path.isdir(old),
              "旧容器还在：%s" % old)
        check("刚建的容器不会被误删（避免踩到并发兄弟进程）", os.path.isdir(fresh),
              "新容器被误删了：%s" % fresh)
    finally:
        shutil.rmtree(old, ignore_errors=True)
        shutil.rmtree(fresh, ignore_errors=True)

    # ---------- 收尾：元测试自己不许留下任何容器 ----------
    # 前面的 run_target() 保护了"年龄 <5 秒的新容器"（那是给并发兄弟进程留的），
    # 所以本脚本结束时可能还留着几个自己的。测试跑完就该收拾干净。
    for _ in range(3):
        left = _containers()
        if not left:
            break
        for n in left:
            shutil.rmtree(os.path.join(CONTAINER_BASE, n), ignore_errors=True)
        time.sleep(1.0)      # 给文件系统一点时间，再复查一次
    check("元测试结束时容器目录已清空", not _containers(),
          "仍残留 %s" % _containers())

    print()
    if FAIL:
        print("失败用例：%s" % ", ".join(FAILED_NAMES))
    print("结果: %d 通过 / %d 失败" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

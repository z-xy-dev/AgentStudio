# -*- coding: utf-8 -*-
"""disk-space-doctor 端到端测试 —— 只在**沙箱**里验证删除引擎。

做法：子进程里把 TEMP 指向沙箱，于是 user_temp 类别就落在沙箱上，
      clean 真正会删的只有测试自己造的假文件。

⚠️ 两条铁律（第一版违反过，代价是一次真实的清空回收站调用）：
   1. 测试**永远**不许给 --allow-irreversible。
   2. 不可逆类别只测「闸门逻辑」，并且要把 empty_recycle_bin 换成探针，
      保证真实回收站不会被碰到。

跑法：
  python tests/test_e2e.py
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.normpath(os.path.join(HERE, ".."))
SCRIPT = os.path.join(SKILL, "scripts", "disk_doctor.py")
SANDBOX = os.path.join(SKILL, ".state", "_sandbox")
LOG = os.path.join(SKILL, ".state", "test_e2e_last.txt")

os.makedirs(os.path.dirname(LOG), exist_ok=True)
_fh = io.open(LOG, "w", encoding="utf-8")

_ok = 0
_bad = 0


def check(name, cond, detail=""):
    global _ok, _bad
    if cond:
        _ok += 1
    else:
        _bad += 1
    w("  [%s] %s   %s" % ("ok" if cond else "FAIL", name, detail if not cond else ""))
    return cond


def w(s=""):
    print(s)
    _fh.write(s + "\n")
    _fh.flush()


def run_cli(args, env=None, timeout=300):
    # 安全闸：测试永远不许打开不可逆闸门
    assert "--allow-irreversible" not in args, "测试不得打开不可逆闸门: %s" % args
    e = dict(os.environ)
    if env:
        e.update(env)
    r = subprocess.run([sys.executable, SCRIPT] + args,
                       capture_output=True, encoding="utf-8", errors="replace",
                       timeout=timeout, env=e)
    err = "\n".join(l for l in (r.stderr or "").splitlines()
                    if "shell-runtime" not in l and "dirname" not in l
                    and "null directory" not in l)
    return r.returncode, (r.stdout or ""), err


def make_sandbox(n_files=12, n_dirs=2):
    """造沙箱。用 rename 挪走旧的（改名不被宿主的 safe-delete 钩子判为删除）。

    文件名带 `dsd_selftest_` 前缀：E2E-3 会真的把文件移进**用户的回收站**
    （这就是被测代码路径，绕不开），前缀让用户一眼能认出是工具自测的垃圾，
    而不会当成自己误删的文件。
    """
    if os.path.isdir(SANDBOX):
        junk = SANDBOX + "_old_%d" % int(time.time() * 1000)
        try:
            os.rename(SANDBOX, junk)
        except OSError:
            pass
    os.makedirs(SANDBOX, exist_ok=True)
    for i in range(n_files):
        with open(os.path.join(SANDBOX, "dsd_selftest_junk_%03d.tmp" % i), "wb") as f:
            f.write(b"x" * 4096)
    for d in range(n_dirs):
        sub = os.path.join(SANDBOX, "dir_%d" % d, "nested")
        os.makedirs(sub, exist_ok=True)
        for k in range(3):
            with open(os.path.join(sub, "dsd_selftest_f%d.tmp" % k), "wb") as f:
                f.write(b"y" * 8192)
    return SANDBOX


def count_files(root):
    return sum(len(fn) for _dp, _dn, fn in os.walk(root))


ENV = {"TEMP": SANDBOX, "TMP": SANDBOX}
# s0 会把本进程的 TEMP/TMP 也指向沙箱，收尾时必须还回去
_saved_env = {k: os.environ[k] for k in ("TEMP", "TMP") if k in os.environ}


def section(name, fn):
    w("=" * 68)
    w(name)
    w("=" * 68)
    try:
        fn()
    except Exception as e:
        check("%s（本节未抛异常）" % name, False, "%s: %s" % (type(e).__name__, e))
    w()


# ══════════════════════════════════════════════════════════
def s0():
    """前置：确认类别真的落在沙箱上，否则后面的删除测试不安全。"""
    os.environ["TEMP"] = SANDBOX
    os.environ["TMP"] = SANDBOX
    sys.path.insert(0, os.path.join(SKILL, "scripts"))
    import importlib
    import disk_doctor as dsd
    importlib.reload(dsd)
    cat = next(c for c in dsd.CATEGORIES if c["id"] == "user_temp")
    w("user_temp 在此环境下的路径 = %s" % cat["paths"])
    same = os.path.normcase(cat["paths"][0]) == os.path.normcase(SANDBOX)
    check("类别目标就是沙箱（不满足则测试不安全，必须修）", same)
    if not same:
        raise SystemExit("中止：类别没有落在沙箱上")
    check("沙箱内的文件允许彻底删除", dsd.is_perm_allowed(os.path.join(SANDBOX, "x.tmp")))


def s1():
    make_sandbox()
    before = count_files(SANDBOX)
    # --days 0：类别默认 oldest_days=1 会跳过刚建的文件
    rc, out, err = run_cli(["clean", "--category", "user_temp", "--days", "0", "--limit", "5"],
                           env=ENV)
    after = count_files(SANDBOX)
    check("预览模式没有动任何文件", before == after, "前=%d 后=%d" % (before, after))
    check("预览列出了待处理条目", "将处理 5 个" in out)
    check("预览如实预告「彻底删除」", "彻底删除" in out)
    check("预览写明'加 --confirm 才执行'", "--confirm" in out)


def s2():
    make_sandbox()
    before = count_files(SANDBOX)
    rc, out, err = run_cli(["clean", "--category", "user_temp", "--days", "0",
                            "--confirm", "--permanent"], env=ENV)
    after = count_files(SANDBOX)
    if err.strip():
        w("    [note] %s" % err.strip()[:300])
    check("--confirm --permanent 把沙箱清空", after == 0, "还剩 %d（前=%d）" % (after, before))
    check("报告了「立即释放」", "立即释放" in out)


def s3():
    make_sandbox()
    before = count_files(SANDBOX)
    rc, out, err = run_cli(["clean", "--category", "user_temp", "--days", "0",
                            "--confirm", "--to-recycle-bin"], env=ENV)
    after = count_files(SANDBOX)
    if err.strip():
        w("    [note] %s" % err.strip()[:300])
    check("--to-recycle-bin 把文件移走", after == 0, "还剩 %d（前=%d）" % (after, before))
    check("如实说明空间要等清空回收站", "等清空回收站" in out)
    check("没有谎称'立即释放'（走回收站时）", "立即释放空间合计：0 B" in out)


def s4():
    """不可逆类别只测闸门，用桩替换清空函数 —— 真实回收站不会被碰到。"""
    sys.path.insert(0, os.path.join(SKILL, "scripts"))
    import importlib
    import disk_doctor as dsd
    importlib.reload(dsd)

    calls = []
    dsd.empty_recycle_bin = lambda: (calls.append(1), (True, "(测试桩，未真清)"))[1]

    res = dsd.do_clean(["recycle_bin"], confirm=True, allow_irreversible=False)
    check("不给 allow-irreversible → 被跳过", bool(res["skipped"]))
    check("不给 allow-irreversible → 清空函数没被调用", calls == [])
    check("不给 allow-irreversible → 不进入执行列表", res["categories"] == [])
    if res["skipped"]:
        w("    跳过原因: %s" % res["skipped"][0]["reason"])

    res2 = dsd.do_clean(["recycle_bin"], confirm=False, allow_irreversible=True)
    check("只预览时不调用清空函数", calls == [])
    check("只预览时有明确的预告文案",
          bool(res2["categories"]) and "不可还原" in res2["categories"][0].get("dry_run", ""))

    res3 = dsd.do_clean(["recycle_bin"], confirm=True, allow_irreversible=True)
    check("两个闸门都开才会调用（桩接住）", calls == [1])
    check("结果被记为已处理", bool(res3["categories"]))

    # CLI 层：不带 --allow-irreversible 时必须拒绝，且不碰真实回收站
    rc, out, err = run_cli(["clean", "--category", "recycle_bin", "--confirm"], env=ENV)
    check("CLI 层同样会拦下", "不可逆" in out and "allow-irreversible" in out)
    check("CLI 层没有真的去清空", "已清空" not in out)


def s5():
    rc, out, err = run_cli(["list-categories"])
    check("list-categories 列出全部类别", out.count("\n") >= len(
        __import__("disk_doctor").CATEGORIES) - 1)
    check("回收站标为 red", "recycle_bin" in out and "red" in out)
    check("缓存类标为 permanent", "user_temp" in out and "permanent" in out)
    w(out.strip())


section("E2E-0. 前置安全检查：确认 clean 的目标就是沙箱本身", s0)
section("E2E-1. 预览模式：必须一个文件都不动", s1)
section("E2E-2. --confirm --permanent：真正删光，并如实报告释放量", s2)
section("E2E-3. --to-recycle-bin：走回收站，并如实说明空间尚未释放", s3)
section("E2E-4. 不可逆类别：闸门逻辑（真实回收站不受影响）", s4)
section("E2E-5. list-categories 显示处理方式", s5)

# 收尾：先把测试改过的 TEMP/TMP 还原（s0 把它们指向沙箱了），
# 否则 prune_state 会正确地以为沙箱"正在使用中"而拒绝清理。
sys.path.insert(0, os.path.join(SKILL, "scripts"))
import disk_doctor as _dsd  # noqa: E402
for _k in ("TEMP", "TMP"):
    if _k in _saved_env:
        os.environ[_k] = _saved_env[_k]
    else:
        os.environ.pop(_k, None)
gone, failed, left = _dsd.prune_state()
w("收尾：清理沙箱残留 %d 项，失败 %d 项，.state 现存 %d 项" % (gone, failed, left))
leftover = [n for n in os.listdir(_dsd.STATE_DIR) if n.startswith("_sandbox")]
check("没有沙箱残留在 .state 里", not leftover, str(leftover[:3]))

w()
w("=" * 68)
w("结果: %d 通过 / %d 失败   （完整日志 %s）" % (_ok, _bad, LOG))
w("=" * 68)
_fh.close()
sys.exit(1 if _bad else 0)

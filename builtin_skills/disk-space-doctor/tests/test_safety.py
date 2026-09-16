# -*- coding: utf-8 -*-
"""disk-space-doctor 安全边界测试（只读 + 纯逻辑，不删任何真实文件）。

验证的是"这个工具不会乱删东西"，分三类：
  A. 禁区必须被拒绝（负向对照）
  B. 白名单缓存必须仍然允许（**正向对照** —— 少了这半边，把一切都禁掉也能"通过"）
  C. 不可逆删除的闸门
  D. 异常翻译（环境安全策略拦截时要说人话，不能崩）

跑法：
  python tests/test_safety.py
"""
from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.normpath(os.path.join(HERE, "..", "scripts", "disk_doctor.py"))
sys.path.insert(0, os.path.dirname(SCRIPT))

import disk_doctor as dsd  # noqa: E402

HOME = os.path.expanduser("~")
TEMP = os.environ.get("TEMP", r"C:\Windows\Temp")
LOCAL = os.environ.get("LOCALAPPDATA", "")
ROAMING = os.environ.get("APPDATA", "")
# 系统目录一律从实际系统盘推导，不写死 C: —— 换台机器（系统装在别的盘）也能跑
WIN = dsd.WINDIR
SYSDRIVE = dsd.SYSDRIVE

_ok = 0
_bad = 0
_fails = []


def check(name, cond, detail=""):
    global _ok, _bad
    if cond:
        _ok += 1
        print("  [ok] %s" % name)
    else:
        _bad += 1
        _fails.append(name)
        print("  [FAIL] %s   %s" % (name, detail))


def run_cli(args, timeout=300):
    r = subprocess.run([sys.executable, SCRIPT] + args,
                       capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)
    return r.returncode, (r.stdout or ""), (r.stderr or "")


# ══════════════════════════════════════════════════════════════
print("=" * 66)
print("A. 禁区必须被拒绝（负向对照）")
print("=" * 66)
FORBIDDEN = [
    WIN,
    os.path.join(WIN, "System32"),
    os.path.join(WIN, "Installer"),
    os.path.join(SYSDRIVE, "Users"),
    HOME,
    os.path.join(HOME, "AppData"),
    os.path.join(HOME, "AppData", "Local"),
    os.path.join(HOME, "AppData", "Roaming"),
    os.path.join(HOME, "Desktop"),
    os.path.join(HOME, "Documents"),
    os.path.join(HOME, "Downloads"),
    os.path.join(HOME, "Pictures"),
    os.path.join(HOME, "Documents", "Tencent Files"),
    SYSDRIVE,
    os.path.join(SYSDRIVE, "Program Files"),
    os.path.join(SYSDRIVE, "ProgramData"),
    os.path.join(HOME, ".ssh"),
    os.path.join(HOME, ".gnupg"),
]
for p in FORBIDDEN:
    bad, why = dsd.is_forbidden(p)
    check("拒绝 %s" % p, bad, "(被放行了！)")

# 末尾三个是最容易漏的：AppData 在"中间"、.git 在项目里
check("AppData 位于路径中段也要拦（旧版只查末段，漏过）",
      dsd.is_forbidden(os.path.join(HOME, "AppData", "Local"))[0])
check("项目内的 .git 也要拦（旧版被'主目录规则'提前放行）",
      dsd.is_forbidden(os.path.join(HOME, "Desktop", "AgentStudio", ".git"))[0])
check("个人目录整体要拦",
      dsd.is_forbidden(os.path.join(HOME, "Desktop", "AgentStudio"))[0])

# ══════════════════════════════════════════════════════════════
print()
print("=" * 66)
print("B. 白名单缓存必须仍然允许（正向对照）")
print("=" * 66)
ALLOWED = [
    os.path.join(TEMP, "somefile.tmp"),
    os.path.join(TEMP, "subdir", "file.bin"),
    os.path.join(WIN, "Temp", "x.tmp"),
    os.path.join(WIN, "SoftwareDistribution", "Download", "abc"),
    os.path.join(LOCAL, "npm-cache", "pkg"),
    os.path.join(LOCAL, "pip", "Cache", "wheels"),
    os.path.join(LOCAL, "Google", "Chrome", "User Data", "Default", "Cache", "f_001"),
    os.path.join(LOCAL, "Microsoft", "Windows", "Explorer", "thumbcache_96.db"),
    os.path.join(HOME, ".gradle", "caches", "modules-2"),
    os.path.join(HOME, ".m2", "repository", "org", "x"),
    os.path.join(HOME, "Desktop", "AgentStudio", "node_modules"),
    r"D:\big-old-installer.exe",
]
for p in ALLOWED:
    bad, why = dsd.is_forbidden(p)
    check("允许 %s" % p, not bad, "被误判成禁区: " + why)

# ══════════════════════════════════════════════════════════════
print()
print("=" * 66)
print("C. 「彻底删除」的硬不变量：只能在白名单缓存内部")
print("=" * 66)
PERM = [
    (os.path.join(TEMP, "a.tmp"), True),
    (os.path.join(LOCAL, "npm-cache", "x"), True),
    (os.path.join(WIN, "Temp", "y.tmp"), True),
    (os.path.join(HOME, "Desktop", "重要.txt"), False),
    (os.path.join(HOME, "Documents", "x.docx"), False),
    (os.path.join(HOME, "Desktop", "AgentStudio", "src", "app.js"), False),
    (r"D:\anything.exe", False),
]
for p, want in PERM:
    got = dsd.is_perm_allowed(p)
    check("is_perm_allowed(%s) == %s" % (os.path.basename(p), want), got == want,
          "got=%s" % got)

# ══════════════════════════════════════════════════════════════
print()
print("=" * 66)
print("D. 不可逆操作（清空回收站）的闸门")
print("=" * 66)
calls = []
dsd.empty_recycle_bin = lambda: (calls.append(1), (True, "(测试桩)"))[1]

res = dsd.do_clean(["recycle_bin"], confirm=True, allow_irreversible=False)
check("不给 allow_irreversible → 被跳过", bool(res["skipped"]))
check("不给 allow_irreversible → 清空函数没被调用", calls == [])
check("不给 allow_irreversible → 不进入执行列表", res["categories"] == [])

res = dsd.do_clean(["recycle_bin"], confirm=False, allow_irreversible=True)
check("只预览（confirm=False）→ 清空函数没被调用", calls == [])
check("只预览 → 有明确的预告文案",
      bool(res["categories"]) and "不可还原" in res["categories"][0].get("dry_run", ""))

res = dsd.do_clean(["recycle_bin"], confirm=True, allow_irreversible=True)
check("两个闸门都开 → 才会调用清空函数", calls == [1])

# 回收站不能出现在"可以直接回收"里
rep = {"green": [], "opt_in": [], "report_only": [], "user_content": [],
       "chat_apps": [], "warnings": [], "disks": []}
cat = next(c for c in dsd.CATEGORIES if c["id"] == "recycle_bin")
check("回收站标记为 opt_in_only（默认清理不碰它）", bool(cat.get("opt_in_only")))
check("回收站 zone 是 red，不是 green", cat["zone"] == "red")

# ══════════════════════════════════════════════════════════════
print()
print("=" * 66)
print("E. 非白名单类别 / 异常翻译")
print("=" * 66)
rc, out, err = run_cli(["clean", "--category", "not_a_real_category", "--confirm"])
check("非白名单类别被跳过", "不是白名单" in out, out[:120])

# 模拟宿主 safe-delete 钩子抛异常 → 必须翻译成人话，不能崩。
# 需要一个**真实存在**且位于白名单缓存内的文件，才能走到删除那一步。
_probe = os.path.join(TEMP, "dsd_probe_guard.tmp")
try:
    with open(_probe, "w", encoding="utf-8") as f:
        f.write("probe")
except OSError:
    _probe = None

if _probe is None:
    check("探测文件可创建（%TEMP% 可写）", False, "无法在 %TEMP% 下建文件，跳过该用例")
else:
    _real_remove = os.remove

    def _boom(p, *a, **k):
        raise RuntimeError("SAFE_DELETE_BULK_CONFIRM_REQUIRED: too many deletions")

    os.remove = _boom
    try:
        ok, msg = dsd.perm_delete(_probe)
    except BaseException as e:            # noqa: BLE001
        ok, msg = None, "抛异常了: %r" % e
    finally:
        os.remove = _real_remove
    check("环境安全策略拦截时能优雅降级（不抛异常）", ok is not None, str(msg))
    check("拦截后返回失败状态", ok is False, "ok=%r" % (ok,))
    check("拦截后给的是人话提示", ("安全策略" in str(msg)) or ("分批" in str(msg)), str(msg))
    # 收尾（用原始 os.remove，此时钩子已还原）
    try:
        if os.path.exists(_probe):
            _real_remove(_probe)
    except OSError:
        pass

# ══════════════════════════════════════════════════════════════
print()
print("=" * 66)
print("G. 自我清理 prune 的边界（只许在自己 .state 里动手）")
print("=" * 66)

import shutil                                            # noqa: E402
import tempfile                                          # noqa: E402

_real_state = dsd.STATE_DIR
_root = tempfile.mkdtemp(prefix="dsd_prune_")
try:
    dsd.STATE_DIR = os.path.join(_root, ".state")
    os.makedirs(dsd.STATE_DIR, exist_ok=True)

    # G1. 包含判定：自己的家里放行，外面一律拒绝（含前缀伪装）
    check("_inside_state 接受 .state 子项",
          dsd._inside_state(os.path.join(dsd.STATE_DIR, "x.json")))
    check("_inside_state 认为 .state 本身在范围内（连根删由 _prune_one 拦）",
          dsd._inside_state(dsd.STATE_DIR))
    check("_inside_state 拒绝前缀伪装目录（.state_evil）",
          not dsd._inside_state(os.path.join(_root, ".state_evil", "x.json")))
    check("_inside_state 拒绝上级目录",
          not dsd._inside_state(os.path.join(_root, "x.json")))
    check("_inside_state 拒绝 HOME", not dsd._inside_state(os.path.join(HOME, "x")))
    check("_inside_state 拒绝 TEMP", not dsd._inside_state(os.path.join(TEMP, "x")))

    # G2. 真的去调用 _prune_one 删外面的文件 → 必须原封不动
    _outside = os.path.join(_root, "outside_keepme.txt")
    with open(_outside, "w", encoding="utf-8") as f:
        f.write("must survive")
    check("_prune_one 对 .state 外的文件返回 False", dsd._prune_one(_outside) is False)
    check("_prune_one 没有删掉 .state 外的文件", os.path.exists(_outside))
    check("_prune_one 拒绝删 .state 根目录", dsd._prune_one(dsd.STATE_DIR) is False)

    # G3. 轮转残留（_old_ / _done_）必须被清掉
    for junk in ("_sandbox_old_111", "_sandbox_done_222"):
        d = os.path.join(dsd.STATE_DIR, junk)
        os.makedirs(os.path.join(d, "nested"), exist_ok=True)
        with open(os.path.join(d, "nested", "j.tmp"), "w") as f:
            f.write("junk")
    gone, failed, left = dsd.prune_state()
    check("prune 清掉了轮转残留", not any(
        n.startswith("_sandbox") for n in os.listdir(dsd.STATE_DIR)),
        str(os.listdir(dsd.STATE_DIR)))
    check("prune 没有误报失败", failed == 0, "failed=%d" % failed)

    # G4. 正在被当作 TEMP 用的沙箱 → 绝不能删（踩过这个坑）
    _live = os.path.join(dsd.STATE_DIR, "_sandbox")
    os.makedirs(_live, exist_ok=True)
    with open(os.path.join(_live, "live.tmp"), "w") as f:
        f.write("in use")
    _old_temp = os.environ.get("TEMP")
    os.environ["TEMP"] = _live
    try:
        dsd.prune_state()
        check("prune 不会删掉正在使用的 TEMP 目录", os.path.isdir(_live))
        check("  该目录里的文件也还在",
              os.path.exists(os.path.join(_live, "live.tmp")))
    finally:
        if _old_temp is None:
            os.environ.pop("TEMP", None)
        else:
            os.environ["TEMP"] = _old_temp
    # 不再使用时应当可以被清掉
    dsd.prune_state()
    check("不再作为 TEMP 后可以被清理", not os.path.isdir(_live))

    # G5. 日志只保留最近 N 份
    for i in range(5):
        with open(os.path.join(dsd.STATE_DIR, "clean_2020010%d_000000.json" % i),
                  "w", encoding="utf-8") as f:
            f.write("{}")
    dsd.prune_state(keep_logs=2)
    _left = [n for n in os.listdir(dsd.STATE_DIR) if n.endswith(".json")]
    check("prune 把日志裁到 keep_logs 份", len(_left) == 2, "剩 %d 份" % len(_left))

    # G6. 空 .state 不炸
    shutil.rmtree(dsd.STATE_DIR, ignore_errors=True)
    check(" .state 不存在时 prune 安全返回",
          dsd.prune_state() == (0, 0, 0), str(dsd.prune_state()))
finally:
    dsd.STATE_DIR = _real_state
    shutil.rmtree(_root, ignore_errors=True)

# ══════════════════════════════════════════════════════════════
print()
print("=" * 66)
print("F. 报告结构")
print("=" * 66)
check("CATEGORIES 每条都有 disposal", all("disposal" in c for c in dsd.CATEGORIES))
check("CATEGORIES 每条都有 why（要能给用户解释）", all(c.get("why") for c in dsd.CATEGORIES))
check("所有 permanent 类别都在缓存白名单内",
      all(dsd.is_perm_allowed(c["paths"][0]) for c in dsd.CATEGORIES
          if c.get("disposal") == "permanent" and c.get("paths")))

print()
print("=" * 66)
print("结果: %d 通过 / %d 失败" % (_ok, _bad))
if _fails:
    print("失败项:")
    for f in _fails:
        print("   -", f)
print("=" * 66)
sys.exit(1 if _bad else 0)

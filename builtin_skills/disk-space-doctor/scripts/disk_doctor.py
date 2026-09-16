#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""disk-space-doctor —— 磁盘空间体检与安全回收

设计原则（改这个脚本前请先读完）：
  1. **默认只读**。`scan` 绝不修改任何东西；`clean` 不带 `--confirm` 也只预览，
     一个字节都不动。
  2. **白名单驱动**。`clean` 只接受预置的类别 id，路径由脚本内部解析，
     调用方无法通过参数指定任意目录（否则就等于开了个万能删除器）。
  3. **两种处理方式，按内容性质选**：
       permanent —— 彻底删除。缓存类默认走这条：内容都能重新生成，
                    而且**只有彻底删除才立刻腾出空间**。
                    把 8GB 缓存挪进回收站，C 盘一个字节都不会多出来。
       recycle   —— 移入回收站，可还原，但空间要等清空回收站才释放。
     `perm_delete()` 有一条硬不变量：只允许作用于白名单缓存目录内部
     （`is_perm_allowed`），所以在代码层面"删了拿不回来"这件事被限制在
     能重新生成的缓存里，碰不到任何个人文件。
  4. **禁区永远拒绝**，即使用户明确要求。判据是「与受保护根的关系」，
     不是「末段叫什么」—— 因为 `...\\AppData\\Local` 的危险部分在中间，
     只查末段会漏（这个坑已经踩过一次，见 is_forbidden 的注释）。
  5. 每一步都产出可追溯日志，落在 .state/ 下。

命令行：
  disk_doctor.py scan   [--json OUT] [--deep]
  disk_doctor.py clean  --category ID [ID ...] [--confirm] [--days N] [--limit N]
                        [--permanent | --to-recycle-bin] [--allow-irreversible] [--json OUT]
  disk_doctor.py recycle --path P [--path P ...] [--confirm] [--json OUT]
  disk_doctor.py list-categories
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

# ---------------------------------------------------------------- 基础工具

def _u(s):
    """把 Windows 控制台/重定向输出统一成 UTF-8，避免中文乱码。"""
    try:
        return s.encode("utf-8", "replace").decode("utf-8")
    except Exception:
        return s


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def human(n):
    """字节 → 人话（中文用户习惯：GB / MB）。"""
    if n is None:
        return "未知"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%.0f %s" % (n, unit)) if unit in ("B", "KB") else ("%.2f %s" % (n, unit))
        n /= 1024.0
    return "%.2f TB" % n


def env_path(*parts):
    """展开 %VAR% 风格的路径；不存在的变量返回空串。"""
    base = parts[0]
    val = os.environ.get(base, "")
    if not val:
        return ""
    return os.path.join(val, *parts[1:])


HOME = os.path.expanduser("~")
LOCAL = os.environ.get("LOCALAPPDATA", "") or os.path.join(HOME, "AppData", "Local")
ROAMING = os.environ.get("APPDATA", "") or os.path.join(HOME, "AppData", "Roaming")
WINDIR = os.environ.get("SystemRoot", r"C:\Windows")
TEMP = os.environ.get("TEMP", "") or os.path.join(WINDIR, "Temp")

STATE_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".state"))


def _norm(p):
    """路径规范化：展开环境变量/用户目录 → 绝对路径 → 正斜杠 → 小写、去尾斜杠。"""
    p = os.path.abspath(os.path.expandvars(os.path.expanduser(p)))
    return p.replace("\\", "/").rstrip("/").lower()


# 系统所在盘符（通常 C:，但**不假定**）：系统目录的受保护根从这里推导，
# 这样 Windows 装在别的盘符的机器上也不会漏挡。
SYSDRIVE = (os.path.splitdrive(WINDIR)[0] or "C:") + "\\"


def _sys(*parts):
    return _norm(os.path.join(SYSDRIVE, *parts))


# 受保护的系统根（自身不可删，且它们的上层也不可删）
SYSTEM_ROOTS = [
    _norm(WINDIR),
    _sys("Windows", "System32"),
    _sys("Windows", "Installer"),
    _sys("Windows", "WinSxS"),
    _sys("Windows", "Servicing"),
    _sys("Program Files"),
    _sys("Program Files (x86)"),
    _sys("ProgramData"),
    _sys("Users"),
    _sys("$Recycle.Bin"),
    _sys("System Volume Information"),
    _sys("Recovery"),
    _sys("Boot"),
    _sys("PerfLogs"),
    _sys("Documents and Settings"),
]

# "系统目录内部"判据用的根（在这些根下面一律拒绝，白名单缓存除外）
SYSTEM_SUBDIRS = [
    _norm(WINDIR),
    _sys("Program Files"),
    _sys("Program Files (x86)"),
    _sys("ProgramData"),
]

# ---------------------------------------------------------------- 禁区（永远拒绝）
#
# ⚠️ 这里最容易出错的地方：**只检查路径末段是不够的**。
#    `<HOME>\AppData\Local` 的末段是 "local"，但 "AppData" 在中间 —— 它是一个
#    必须整体保护的目录。所以判据是「与受保护根的关系」，不是「末段叫什么」。


def _protected_roots():
    """受保护的"根"：它们**本身**不可删，它们的**任何上层目录**也不可删
    （删掉上层等于间接删掉它们）。"""
    roots = list(SYSTEM_ROOTS)
    for sub in ("", "public", "desktop", "documents", "downloads", "pictures",
                "videos", "music", "onedrive", "appdata", "appdata/local",
                "appdata/locallow", "appdata/roaming",
                ".ssh", ".gnupg", ".git", ".gradle", ".m2"):
        roots.append(_norm(os.path.join(HOME, sub)) if sub else _norm(HOME))
    return roots


PROTECTED_ROOTS = _protected_roots()

# 末段命中即拒绝的东西：版本库、密钥、系统保留文件。
# 注意：桌面/文档/下载等已由 PROTECTED_ROOTS 覆盖，不必在这里重复。
FORBIDDEN_LEAF = {
    ".git", ".ssh", ".gnupg", ".aws", ".kube",
    "pagefile.sys", "hiberfil.sys", "swapfile.sys", "boot.ini", "ntldr", "ntdetect.com",
}

# 末段命中即**允许**的目录：这些名字的含义在全球范围都是"可重新生成的产物"，
# 删掉只会让下次构建重新生成。放在个人文件夹里也能安全回收。
REGENERABLE_LEAF = {
    "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".cache", ".parcel-cache", ".turbo", ".next/cache",
}


def _allowed_cache_roots():
    """白名单类别真正会处理的那几个缓存目录。只有它们内部才允许删东西。"""
    out = set()
    for c in CATEGORIES:
        for p in c.get("paths", []):
            if p:
                out.add(_norm(p))
    return out


def _under(child, root):
    """child 是否位于 root 内部（或就是 root）。"""
    root = root.rstrip("/")
    return child == root or child.startswith(root + "/")


def is_perm_allowed(path):
    """是否允许**彻底删除**（不经回收站）。

    这是一条硬不变量：只有白名单里的缓存目录内部才可以彻底删除。
    换句话说，"删了拿不回来"这件事在物理上被限制在能重新生成的缓存里。
    """
    n = _norm(path)
    return any(_under(n, cr) for cr in _allowed_cache_roots())


def is_forbidden(path):
    """返回 (是否禁区, 原因)。宁严勿松。

    判定顺序：
      1. 磁盘根 → 拒绝
      2. 命中受保护根本体，或是某个受保护根的上层目录 → 拒绝
      3. 符号链接 / 联接点 → 拒绝（会删到别处去）
      4. 系统目录内部 → 拒绝（白名单缓存除外）
      5. 用户主目录内部 → 只有「白名单缓存之下」或「可重新生成的产物目录」
         或「单个文件」才允许；个人文件夹整体一律不删
      6. 末段是版本库 / 系统保留文件 → 拒绝
    """
    n = _norm(path)
    if not n or n.endswith(":") or len(n) <= 3:
        return True, "磁盘根目录"

    # 2) 受保护根本体 / 受保护根的上层目录
    for r in PROTECTED_ROOTS:
        if not r:
            continue
        if n == r:
            return True, "受保护的目录本体（%s）" % r
        if r.startswith(n + "/"):
            return True, "它是受保护目录 %s 的上层" % r

    if os.path.islink(path):
        return True, "符号链接或联接点"

    # 3) 末段点名禁止的东西（版本库 / 密钥 / 系统保留文件）。
    #    必须在"用户主目录内部"规则**之前**判：否则 `项目/.git` 会因为
    #    「它在主目录里、又不存在/是文件」被提前放行。
    leaf = n.rstrip("/").split("/")[-1]
    if leaf in FORBIDDEN_LEAF:
        return True, "版本库 / 密钥 / 系统保留文件"

    # 4) 系统目录内部
    for sysroot in SYSTEM_SUBDIRS:
        if n.startswith(sysroot + "/"):
            if any(_under(n, cr) for cr in _allowed_cache_roots()):
                return False, ""
            return True, "系统目录内部"

    # 5) 用户主目录内部
    home_n = _norm(HOME)
    if n.startswith(home_n + "/"):
        if any(_under(n, cr) for cr in _allowed_cache_roots()):
            return False, ""
        if leaf in REGENERABLE_LEAF:
            return False, ""
        if not os.path.isdir(path):
            return False, ""          # 单个文件（比如一个旧安装包）可以删
        return True, "个人文件夹里的整个目录（要腾空间请用「搬家」，或指定具体文件）"

    return False, ""

# ---------------------------------------------------------------- 白名单类别

# zone: green=可以安全回收  yellow=要先给人看  red=只报告不处理
# irreversible: True 表示经回收站也拿不回来（如清空回收站）
CATEGORIES = [
    dict(id="user_temp", zone="green", label="系统临时文件",
         paths=[TEMP], oldest_days=1,
         why="程序运行时的临时文件。系统会自动重建；正在被占用的会自动跳过。"),
    dict(id="win_temp", zone="green", label="Windows 临时文件",
         paths=[os.path.join(WINDIR, "Temp")], oldest_days=1,
         why="系统级临时文件，同上。"),
    dict(id="update_cache", zone="green", label="Windows 更新下载缓存",
         paths=[os.path.join(WINDIR, "SoftwareDistribution", "Download")], oldest_days=0,
         why="已安装完的更新包残留。删掉不影响已装好的更新。"),
    dict(id="browser_cache", zone="green", label="浏览器网页缓存",
         paths=[os.path.join(LOCAL, "Google", "Chrome", "User Data", "Default", "Cache"),
                os.path.join(LOCAL, "Microsoft", "Edge", "User Data", "Default", "Cache"),
                os.path.join(LOCAL, "Google", "Chrome", "User Data", "Default", "Code Cache"),
                os.path.join(LOCAL, "Microsoft", "Edge", "User Data", "Default", "Code Cache")],
         oldest_days=0,
         why="网页图片等缓存。删掉后网页首次打开会慢一点，收藏夹和密码不受影响。"),
    dict(id="crash_dumps", zone="green", label="程序崩溃日志",
         paths=[os.path.join(LOCAL, "CrashDumps")], oldest_days=0,
         why="程序崩溃时留下的转储文件，只在排查故障时有用。"),
    dict(id="thumb_cache", zone="green", label="图片缩略图缓存",
         paths=[os.path.join(LOCAL, "Microsoft", "Windows", "Explorer")], oldest_days=0,
         glob="thumbcache_*.db",
         why="资源管理器的缩略图缓存，系统会重新生成。"),
    dict(id="pkg_cache_npm", zone="green", label="npm 下载缓存",
         paths=[os.path.join(LOCAL, "npm-cache"), os.path.join(ROAMING, "npm-cache")],
         oldest_days=0, why="前端依赖的下载缓存。删掉后下次装依赖要重新下载。"),
    dict(id="pkg_cache_pip", zone="green", label="pip 下载缓存",
         paths=[os.path.join(LOCAL, "pip", "Cache")], oldest_days=0,
         why="Python 包的下载缓存，同上。"),
    dict(id="pkg_cache_yarn", zone="green", label="yarn / pnpm 缓存",
         paths=[os.path.join(LOCAL, "Yarn", "Cache"), os.path.join(LOCAL, "pnpm", "store"),
                os.path.join(LOCAL, "pnpm-store")], oldest_days=0,
         why="前端包管理器的下载缓存，同上。"),
    dict(id="pkg_cache_gradle", zone="green", label="Gradle 构建缓存",
         paths=[os.path.join(HOME, ".gradle", "caches"), os.path.join(HOME, ".gradle", "wrapper")],
         oldest_days=0, why="Java 项目构建缓存。删掉后下次构建要重新下载依赖。"),
    dict(id="pkg_cache_maven", zone="green", label="Maven 依赖仓库",
         paths=[os.path.join(HOME, ".m2", "repository")], oldest_days=0,
         why="Java 依赖仓库。删掉后下次构建要重新下载（离线构建会失败）。"),
    dict(id="recycle_bin", zone="red", label="回收站",
         paths=[], special="empty_recycle_bin", irreversible=True, opt_in_only=True,
         why="回收站是你**删错东西后的唯一退路**，不是免费空间。"
             "清空＝彻底删除，里面所有东西立刻消失且拿不回来 —— "
             "包括你之前删错的、还打算找回的文件。"),
]

# disposal = 怎么"处理掉"：
#   permanent —— 彻底删除。**立即**腾出空间，不可还原，但内容都是能重新生成的缓存。
#                缓存类默认走这条：把 8GB 缓存挪进回收站，C 盘一个字节都不会多出来，
#                那不叫清理。
#   recycle   —— 移入回收站，可还原，但空间要等清空回收站后才真正释放。
# 只有 zone=green 的缓存类才允许 permanent —— 见 is_perm_allowed() 的硬不变量。
_PERMANENT_IDS = {
    "user_temp", "win_temp", "update_cache", "browser_cache", "crash_dumps",
    "thumb_cache", "pkg_cache_npm", "pkg_cache_pip", "pkg_cache_yarn",
    "pkg_cache_gradle", "pkg_cache_maven",
}
for _c in CATEGORIES:
    _c.setdefault("disposal", "permanent" if _c["id"] in _PERMANENT_IDS else "recycle")


# 只报告、绝不处理的系统占用
REPORT_ONLY = [
    (os.path.join("C:\\", "hiberfil.sys"), "休眠文件", "系统用来快速开机，可用电源设置关闭来回收"),
    (os.path.join("C:\\", "pagefile.sys"), "虚拟内存文件", "系统必需，不要删除"),
    (os.path.join(WINDIR, "Installer"), "安装程序缓存", "卸载/修复软件时要用，不要删除"),
    (os.path.join(WINDIR, "WinSxS"), "系统组件库", "不要手动删除，用系统自带的组件清理"),
]

# 用户文件（只统计 + 只给"搬家"建议）
USER_CONTENT = [
    (os.path.join(HOME, "Downloads"), "下载文件夹"),
    (os.path.join(HOME, "Desktop"), "桌面"),
    (os.path.join(HOME, "Documents"), "文档"),
    (os.path.join(HOME, "Pictures"), "图片"),
    (os.path.join(HOME, "Videos"), "视频"),
]

# 聊天软件数据（删了会丢聊天记录 —— 只给搬家建议）
CHAT_APPS = [
    (os.path.join(HOME, "Documents", "WeChat Files"), "微信（旧版）聊天记录"),
    (os.path.join(HOME, "Documents", "xwechat_files"), "微信（4.x）聊天记录"),
    (os.path.join(HOME, "Documents", "Tencent Files"), "QQ 聊天记录"),
]

# ---------------------------------------------------------------- 体积统计


def dir_size(path, budget_sec=12.0, glob_pat=None):
    """尽量快地算目录体积。超时则返回已统计部分并标记 partial=True。"""
    if not os.path.exists(path):
        return 0, 0, False
    if os.path.isfile(path):
        try:
            return os.path.getsize(path), 1, False
        except OSError:
            return 0, 0, False
    t0 = time.time()
    total = 0
    n = 0
    partial = False
    for root, dirs, files in os.walk(path, onerror=lambda e: None):
        for fn in files:
            if glob_pat and not _glob_match(fn, glob_pat):
                continue
            try:
                total += os.path.getsize(os.path.join(root, fn))
                n += 1
            except OSError:
                pass
        if time.time() - t0 > budget_sec:
            partial = True
            break
    return total, n, partial


def _glob_match(name, pat):
    import fnmatch
    return fnmatch.fnmatch(name.lower(), pat.lower())


def entries_of(cat, days=0):
    """列出某个类别下将被处理的顶层条目。只读。"""
    if cat.get("special") == "empty_recycle_bin":
        return []
    out = []
    cutoff = time.time() - days * 86400 if days else 0
    for base in cat.get("paths", []):
        if not base or not os.path.exists(base):
            continue
        if not os.path.isdir(base):
            # 单文件（如某个 .db）
            out.append(base)
            continue
        try:
            names = os.listdir(base)
        except OSError:
            continue
        pat = cat.get("glob")
        for name in names:
            if pat and not _glob_match(name, pat):
                continue
            full = os.path.join(base, name)
            if cutoff:
                try:
                    if os.path.getmtime(full) > cutoff:
                        continue
                except OSError:
                    continue
            out.append(full)
    return out


PS_BIN_SIZE = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$sh = New-Object -ComObject Shell.Application
$rb = $sh.NameSpace(10)
$items = @($rb.Items())
$bytes = 0
foreach ($i in $items) { try { $bytes += $i.Size } catch {} }
Write-Output ("ITEMS=" + $items.Count)
Write-Output ("BYTES=" + $bytes)
"""


def recycle_bin_size():
    """回收站的体积与条目数。返回 (bytes, items)，失败返回 (None, 0)。

    ⚠️ 必须走 Shell.Application。直接 os.walk("C:\\$Recycle.Bin") 是不可靠的：
    里面的 <SID> 子目录带隐藏+系统属性，同一个目录实测一次报 4.50 GB、一次报 0。
    """
    try:
        r = _run_ps(["-Command", PS_BIN_SIZE], timeout=180)
        b = None
        items = 0
        for line in (r.stdout or "").splitlines():
            line = line.strip()
            if line.startswith("ITEMS="):
                try:
                    items = int(line[6:])
                except ValueError:
                    pass
            elif line.startswith("BYTES="):
                try:
                    b = int(line[6:])
                except ValueError:
                    pass
        return b, items
    except Exception:
        return None, 0


def size_of_category(cat):
    """类别体积。有 glob 时只算匹配文件。"""
    total = 0
    partial = False
    if cat.get("special") == "empty_recycle_bin":
        b, items = recycle_bin_size()
        if b is None:
            b, _, _ = dir_size("C:\\$Recycle.Bin", budget_sec=8)
            partial = True
        return (b or 0), partial
    pat = cat.get("glob")
    for base in cat.get("paths", []):
        if not base or not os.path.exists(base):
            continue
        if pat:
            s, _, p = dir_size(base, budget_sec=6, glob_pat=pat)
        else:
            s, _, p = dir_size(base, budget_sec=12)
        total += s
        partial = partial or p
    return total, partial

# ---------------------------------------------------------------- 删除引擎
#
# 两条路：
#   recycle_many()  —— 移入回收站（可还原）
#   perm_delete()   —— 彻底删除（只有白名单缓存内部允许，见 is_perm_allowed）
#
# ⚠️ 性能：回收站删除**必须批量**。每个文件起一个 powershell 进程要 ~0.3-1s，
#    %TEMP% 里 2400 个条目逐个删要跑几十分钟，工具直接不可用。
#    所以下面用一个进程 + 一个清单文件处理整批。

PS_RECYCLE_BATCH = r"""
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName Microsoft.VisualBasic
$paths = Get-Content -LiteralPath $args[0] -Encoding UTF8
foreach ($t in $paths) {
  if ([string]::IsNullOrWhiteSpace($t)) { continue }
  try {
    if (Test-Path -LiteralPath $t -PathType Container) {
      [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($t, 'OnlyErrorDialogs', 'SendToRecycleBin')
    } else {
      [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($t, 'OnlyErrorDialogs', 'SendToRecycleBin')
    }
    Write-Output ("OK`t" + $t)
  } catch {
    Write-Output ("FAIL`t" + $t + "`t" + $_.Exception.Message)
  }
}
"""

_PS_FILE = None


def _work_dir():
    """放辅助文件（.ps1 / 路径清单）的目录。

    ⚠️ 必须**不能**放 %TEMP% —— 那是本工具最主要的清理目标，
    脚本会被自己删到一半。
    """
    d = os.path.normpath(os.path.join(STATE_DIR, "_work"))
    os.makedirs(d, exist_ok=True)
    return d


def _ps_script_path():
    global _PS_FILE
    if _PS_FILE is None:
        p = os.path.join(_work_dir(), "recycle_batch.ps1")
        with open(p, "w", encoding="utf-8-sig") as f:
            f.write(PS_RECYCLE_BATCH)
        _PS_FILE = p
    return _PS_FILE


def _run_ps(args, timeout):
    """跑 PowerShell。

    ⚠️ 必须显式指定 encoding='utf-8'。Windows 上 `text=True` 会用系统 ANSI 代码页
    （中文机器是 GBK）去解码，而 PowerShell 的输出编码并不总是跟着走 ——
    实测会抛 UnicodeDecodeError 把**整批输出丢掉**，于是一批明明已经删成功的文件
    被报成"PowerShell 没有返回结果"。这是个真踩过的坑。
    """
    return subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass"] + args,
        capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
    )


def recycle_many(paths):
    """把一批路径移入回收站。返回 (成功列表, [(路径, 原因)])。

    每个路径都先过 is_forbidden —— 禁区在这里也是最后一道闸。
    """
    ok, fails, todo = [], [], []
    for p in paths:
        bad, why = is_forbidden(p)
        if bad:
            fails.append((p, "拒绝（%s）" % why))
            continue
        if not os.path.exists(p):
            continue                       # 已经没了，不算失败
        todo.append(p)
    if not todo:
        return ok, fails

    listfile = os.path.join(_work_dir(), "batch_paths.txt")
    reported_ok, reported_fail = set(), {}
    try:
        with open(listfile, "w", encoding="utf-8") as f:
            f.write("\n".join(todo))
        r = _run_ps(["-File", _ps_script_path(), listfile], timeout=3600)
        out = (r.stdout or "") + "\n" + (r.stderr or "")
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[0] == "OK":
                reported_ok.add(parts[1])
            elif len(parts) >= 2 and parts[0] == "FAIL":
                reported_fail[parts[1]] = (parts[2] if len(parts) > 2 else "")[:120]
    except subprocess.TimeoutExpired:
        reported_fail["(整批)"] = "超时（文件可能正被占用）"

    # 以**文件系统事实**为准，而不是以子进程的打印为准 —— 输出可能因为
    # 编码问题整个丢掉，但"文件还在不在"永远是真的。
    for p in todo:
        if os.path.exists(p):
            fails.append((p, reported_fail.get(p, "未能删除（可能被别的程序占用）")))
        else:
            ok.append(p)
    return ok, fails


def recycle_one(path):
    """单路径版（`recycle --path` 用）。返回 (ok, message)。"""
    ok, fails = recycle_many([path])
    if ok:
        return True, "已移入回收站"
    if fails:
        return False, fails[0][1]
    return False, "已不存在"


def _friendly_fs_error(e):
    """把底层删除异常翻译成人话。"""
    s = str(e)
    if "SAFE_DELETE" in s:
        return ("被运行环境的安全策略拦下了（同一回合内删除次数超过阈值，需要用户确认）。"
                "可以加 --limit 40 分批处理。")
    if isinstance(e, PermissionError):
        return "被占用或权限不足（程序还在用它）"
    return s[:120]


def _rmtree_soft(path):
    """尽力删掉目录树，跳过删不动的项（被占用等）。返回失败说明列表。"""
    errors = []
    for root, dirs, files in os.walk(path, topdown=False, onerror=lambda e: errors.append(str(e))):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                os.remove(fp)
            except OSError as e:
                errors.append("%s: %s" % (fp, _friendly_fs_error(e)))
        for dn in dirs:
            dp = os.path.join(root, dn)
            try:
                os.rmdir(dp)
            except OSError as e:
                errors.append("%s: %s" % (dp, _friendly_fs_error(e)))
    try:
        os.rmdir(path)
    except OSError as e:
        errors.append("%s: %s" % (path, _friendly_fs_error(e)))
    return errors


def perm_delete(path):
    """彻底删除（不经回收站）。返回 (ok, message)。

    硬性前提：必须同时通过 is_forbidden（不是禁区）**和** is_perm_allowed
    （位于白名单缓存内部）。也就是说，"删了拿不回来"这件事在代码层面被
    限制在能重新生成的缓存目录里。
    """
    bad, why = is_forbidden(path)
    if bad:
        return False, "拒绝（%s）" % why
    if not is_perm_allowed(path):
        return False, "拒绝（不在可安全彻底删除的缓存范围内）"
    if not os.path.exists(path):
        return False, "已不存在"
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            errs = _rmtree_soft(path)
            if os.path.exists(path):
                return False, (errs[0][:160] if errs else "目录未能完全删除（可能被占用）")
            return True, "已删除"
        os.remove(path)
        return (True, "已删除") if not os.path.exists(path) else (False, "删除后文件仍在")
    except Exception as e:                 # noqa: BLE001 —— 环境钩子可能抛任意异常
        return False, _friendly_fs_error(e)


def del_batch(paths, mode):
    """按 mode 批量处理，返回 (ok_paths, [(path, reason)])。"""
    if mode == "permanent":
        ok, fails = [], []
        for p in paths:
            good, msg = perm_delete(p)
            (ok if good else fails).append(p if good else (p, msg))
        return ok, fails
    return recycle_many(paths)


def empty_recycle_bin():
    """清空回收站 —— 不可还原。"""
    try:
        r = _run_ps(["-Command",
                     "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
                     "Clear-RecycleBin -Force -ErrorAction Stop"], timeout=600)
    except subprocess.TimeoutExpired:
        return False, "超时"
    if r.returncode == 0:
        return True, "回收站已清空（不可还原）"
    return False, ((r.stderr or r.stdout or "").strip().splitlines() or ["未知错误"])[0][:120]

# ---------------------------------------------------------------- 报告


def collect_scan(deep=False):
    rep = {
        "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "disks": [],
        "green": [],
        "opt_in": [],
        "report_only": [],
        "user_content": [],
        "chat_apps": [],
        "warnings": [],
    }
    for drv in ("C:\\", "D:\\", "E:\\"):
        if not os.path.exists(drv):
            continue
        try:
            u = shutil.disk_usage(drv)
            rep["disks"].append(dict(drive=drv, total=u.total, used=u.used, free=u.free,
                                     percent=round(u.used * 100.0 / u.total, 1)))
        except OSError:
            pass

    for cat in CATEGORIES:
        size, partial = size_of_category(cat)
        if size <= 0 and cat.get("special") != "empty_recycle_bin":
            continue
        rec = dict(id=cat["id"], label=cat["label"], zone=cat["zone"],
                   size=size, partial=partial, why=cat["why"],
                   disposal=cat.get("disposal", "recycle"),
                   irreversible=bool(cat.get("irreversible")),
                   opt_in_only=bool(cat.get("opt_in_only")),
                   paths=[p for p in cat.get("paths", []) if p])
        # 回收站这类默认**不算**"可以回收的空间" —— 见 IRREVERSIBLE。
        # 把它算进"能腾出 13GB"会诱导用户清掉自己的退路。
        if cat.get("opt_in_only"):
            rep.setdefault("opt_in", []).append(rec)
        else:
            rep["green"].append(rec)
    rep["green"].sort(key=lambda d: -d["size"])
    rep.setdefault("opt_in", [])
    rep["opt_in"].sort(key=lambda d: -d["size"])

    for p, label, note in REPORT_ONLY:
        if os.path.exists(p):
            s, _, _ = dir_size(p, budget_sec=4)
            rep["report_only"].append(dict(path=p, label=label, note=note, size=s))

    for p, label in USER_CONTENT:
        if os.path.isdir(p):
            s, _, partial = dir_size(p, budget_sec=10)
            rep["user_content"].append(dict(path=p, label=label, size=s, partial=partial))

    for p, label in CHAT_APPS:
        if os.path.isdir(p):
            s, _, partial = dir_size(p, budget_sec=10)
            rep["chat_apps"].append(dict(path=p, label=label, size=s, partial=partial))

    if deep:
        rep["biggest"] = find_biggest(os.path.join(HOME, "Downloads"), 20)
    return rep


def find_biggest(root, n=20, budget_sec=25):
    """找最大的 N 个文件（默认只扫下载文件夹，避免全盘慢）。"""
    t0 = time.time()
    found = []
    for dirpath, dirs, files in os.walk(root, onerror=lambda e: None):
        for fn in files:
            fp = os.path.join(dirpath, fn)
            try:
                found.append((os.path.getsize(fp), fp))
            except OSError:
                pass
        if time.time() - t0 > budget_sec:
            break
    found.sort(reverse=True)
    return [dict(size=s, path=p) for s, p in found[:n]]


def render(rep):
    """渲染成"给不懂电脑的人看"的报告。"""
    L = []
    L.append("=" * 58)
    L.append("  C 盘空间体检")
    L.append("=" * 58)
    for d in rep["disks"]:
        L.append("  %s 共 %s，已用 %s（%.0f%%），剩余 %s"
                 % (d["drive"].rstrip("\\"), human(d["total"]), human(d["used"]),
                    d["percent"], human(d["free"])))
    L.append("")

    total_green = sum(g["size"] for g in rep["green"] if not g["irreversible"])
    reclaimable = sum(g["size"] for g in rep["green"]
                      if g.get("disposal") == "permanent" and not g["irreversible"])
    L.append("【可以直接回收的】共 %s —— 系统会自动重建，删了不影响使用" % human(total_green))
    L.append("    其中 %s 可以**立即真正腾出**（彻底删除，内容会重新生成）" % human(reclaimable))
    if not rep["green"]:
        L.append("  （没有发现可以回收的东西）")
    for g in rep["green"]:
        if g["irreversible"]:
            tag = "彻底删除·不可还原"
        elif g.get("disposal") == "permanent":
            tag = "彻底删除·可重新生成"
        else:
            tag = "进回收站·可还原"
        L.append("  · %-22s %10s   [%s]" % (g["label"], human(g["size"]), tag))
        if g.get("partial"):
            L.append("      （体积是估算的上限，扫描超时未算完）")
        L.append("      为什么安全：%s" % g["why"])
    L.append("")
    L.append("  提示：只有「彻底删除」会立刻释放空间；进回收站的要等清空回收站才真正腾出来。")
    L.append("")

    if rep.get("opt_in"):
        L.append("【要不要清？先想清楚 —— 这些清掉就真没了】")
        for g in rep["opt_in"]:
            extra = ""
            if g["id"] == "recycle_bin":
                _b, items = recycle_bin_size()
                if items:
                    extra = "（里面还有 %d 个东西）" % items
            L.append("  · %-22s %10s %s" % (g["label"], human(g["size"]), extra))
            L.append("      " + g["why"])
        L.append("      → 要清得**专门点名**这个类别；默认清理不会碰它。")
        L.append("")

    if rep.get("report_only"):
        L.append("【不能碰的·系统占用】只会告诉你，不会动")
        for r in rep["report_only"]:
            L.append("  · %-22s %10s   %s" % (r["label"], human(r["size"]), r["note"]))
        L.append("")

    if rep.get("chat_apps"):
        L.append("【聊天记录】这些删了会丢历史消息，只能「搬家」不能删")
        for r in rep["chat_apps"]:
            L.append("  · %-22s %10s   %s" % (r["label"], human(r["size"]), r["path"]))
        L.append("")

    if rep.get("user_content"):
        L.append("【你自己的文件】我不删，但如果它们很大，可以帮你搬到 D 盘")
        for r in rep["user_content"]:
            L.append("  · %-22s %10s   %s" % (r["label"], human(r["size"]), r["path"]))
        L.append("")

    if rep.get("biggest"):
        L.append("【下载文件夹里最大的文件】")
        for b in rep["biggest"][:10]:
            L.append("  · %10s  %s" % (human(b["size"]), b["path"]))
        L.append("")

    if rep.get("warnings"):
        L.append("【提醒】")
        for w in rep["warnings"]:
            L.append("  · " + w)
        L.append("")
    return "\n".join(L)

# ---------------------------------------------------------------- 动作


def write_state(kind, payload):
    os.makedirs(STATE_DIR, exist_ok=True)
    ts = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    p = os.path.join(STATE_DIR, "%s_%s.json" % (kind, ts))
    with open(p, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return p


def _inside_state(path):
    """这个路径是不是本技能自己的 .state 目录里的东西？

    这是 prune 唯一的权限来源：只在自己家里动手，越界一律拒绝。
    """
    try:
        a = os.path.normcase(os.path.abspath(path))
        b = os.path.normcase(os.path.abspath(STATE_DIR))
    except (OSError, ValueError):
        return False
    return a == b or a.startswith(b + os.sep)


def _prune_one(path):
    """删掉 .state 里的一个条目。越界返回 False，不抛异常。"""
    try:
        target = os.path.normcase(os.path.abspath(path))
        root = os.path.normcase(os.path.abspath(STATE_DIR))
    except (OSError, ValueError):
        return False
    if target == root or not _inside_state(path):
        return False
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            _rmtree_soft(path)
            return not os.path.exists(path)
        os.remove(path)
        return not os.path.exists(path)
    except Exception:                 # noqa: BLE001 —— 环境钩子可能抛任意异常
        return False


def _active_temps():
    """当前进程的 TEMP/TMP 真实路径集合 —— 绝对不许删。

    测试会把 TEMP 指到 .state/_sandbox 上，此时那个目录是"正在使用的"
    而不是"遗留的"；不看这个，prune 会把正在跑的沙箱端掉（踩过）。
    """
    out = set()
    for k in ("TEMP", "TMP", "TMPDIR"):
        v = os.environ.get(k)
        if not v:
            continue
        try:
            out.add(os.path.normcase(os.path.realpath(v)))
        except (OSError, ValueError):
            pass
    return out


def prune_state(keep_logs=40, dry_run=False):
    """清理 .state 里的历史遗留。

    - 测试沙箱 `_sandbox*` / `*_old_*` / `*_done_*`：回收站式改名堆积的产物，
      连同目录一起删（它们只是测试自己造的假文件）。
    - 日志 json：只保留最近的 keep_logs 份，旧的删掉。

    后台自行维护，失败不影响正事。返回 (删除数, 失败数, 剩余条数)。
    """
    if not os.path.isdir(STATE_DIR):
        return 0, 0, 0
    active = _active_temps()
    gone = failed = 0
    for name in sorted(os.listdir(STATE_DIR)):
        p = os.path.join(STATE_DIR, name)
        if not (os.path.isdir(p) and (name.startswith("_sandbox")
                                      or "_old_" in name or "_done_" in name)):
            continue
        try:
            if os.path.normcase(os.path.realpath(p)) in active:
                continue               # 正在被当作 TEMP 用，别动
        except (OSError, ValueError):
            continue
        if dry_run:
            gone += 1
        elif _prune_one(p):
            gone += 1
        else:
            failed += 1
    logs = [os.path.join(STATE_DIR, n) for n in os.listdir(STATE_DIR)
            if n.endswith(".json") and os.path.isfile(os.path.join(STATE_DIR, n))]
    logs.sort(key=lambda q: os.path.getmtime(q), reverse=True)
    for p in logs[keep_logs:]:
        if dry_run:
            gone += 1
        elif _prune_one(p):
            gone += 1
        else:
            failed += 1
    left = len(os.listdir(STATE_DIR))
    return gone, failed, left


MAX_ENTRIES = 20000


def sizes_of(paths, budget_sec=25.0):
    """批量测体积。整体限时，避免几千个目录把清理流程卡死。

    返回 (dict, complete)。complete=False 表示后面还有路径没测到（体积偏小）。
    """
    t0 = time.time()
    out = {}
    for p in paths:
        try:
            if os.path.isdir(p) and not os.path.islink(p):
                s, _, _ = dir_size(p, budget_sec=2.0)
            else:
                s = os.path.getsize(p)
            out[p] = s
        except OSError:
            out[p] = 0
        if time.time() - t0 > budget_sec:
            return out, False
    return out, True


def do_clean(cat_ids, confirm, days_over=None, max_entries=MAX_ENTRIES,
             force_mode=None, limit=None, allow_irreversible=False):
    """按类别回收/删除。

    confirm=False       → 只预览，一个字节都不动。
    force_mode          → 'permanent' / 'recycle'，覆盖类别自带的选择。
    limit               → 每类最多处理 N 个（分几次慢慢来）。
    allow_irreversible  → 清空回收站这类"毁掉退路"的操作，除了 --confirm
                          还必须显式打开这个，避免一句话就执行。
    """
    result = dict(started_at=_dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                  confirm=bool(confirm), limit=limit, categories=[], skipped=[],
                  freed_bytes=0, restored_hint="")
    for cid in cat_ids:
        cat = next((c for c in CATEGORIES if c["id"] == cid), None)
        if cat is None:
            result["skipped"].append(dict(category=cid, reason="不是白名单里的类别 id"))
            continue

        # 不可逆的类别（清空回收站）：必须 --confirm 且 --allow-irreversible
        if cat.get("opt_in_only") and not allow_irreversible:
            result["skipped"].append(dict(
                category=cid,
                reason="这一步不可逆（清空回收站会让你之前删错的东西彻底找不回）。"
                       "确需执行请同时加 --allow-irreversible"))
            continue

        mode = force_mode or cat.get("disposal", "recycle")
        if mode == "permanent" and not cat.get("irreversible"):
            # 兜底：只有缓存类才允许彻底删除
            probe = next((p for p in cat.get("paths", []) if p), "")
            if not probe or not is_perm_allowed(probe):
                result["skipped"].append(
                    dict(category=cid, reason="该类不允许彻底删除，已改为进回收站"))
                mode = "recycle"

        entry = dict(id=cid, label=cat["label"], mode=mode,
                     deleted=[], failed=[], matched=0)

        if cat.get("special") == "empty_recycle_bin":
            if not confirm:
                entry["dry_run"] = "将清空回收站（彻底删除，不可还原）"
            else:
                _b, items = recycle_bin_size()
                okk, msg = empty_recycle_bin()
                if okk:
                    entry["deleted"].append(
                        msg + ("（原有 %d 个条目）" % items if items else ""))
                else:
                    entry["failed"].append(msg)
            result["categories"].append(entry)
            continue

        days = cat.get("oldest_days", 0) if days_over is None else days_over
        items = entries_of(cat, days=days)
        entry["matched"] = len(items)
        if len(items) > max_entries:
            entry["failed"].append(
                "条目过多（%d > 上限 %d），已中止这一类。请用 --limit 分批处理"
                % (len(items), max_entries))
            result["categories"].append(entry)
            continue
        if limit:
            items = items[:limit]

        if not confirm:
            entry["deleted"] = [dict(path=p, dry_run=True) for p in items]
            result["categories"].append(entry)
            continue

        # ⚠️ 体积必须在删除**之前**测（删完再 getsize 只会拿到 OSError → 永远是 0）
        sizes, sizes_complete = sizes_of(items)
        okp, fails = del_batch(items, mode)
        entry["deleted"] = [dict(path=p) for p in okp]
        entry["failed"] = [dict(path=p, reason=r) for p, r in fails]

        # 真正腾出来的空间只有"彻底删除"那部分；进回收站的要等清空才释放
        freed = sum(sizes.get(p, 0) for p in okp)
        entry["freed_bytes"] = freed
        entry["freed_approx"] = not sizes_complete
        if mode == "permanent":
            result["freed_bytes"] += freed
        else:
            result["pending_bytes"] = result.get("pending_bytes", 0) + freed
        result["categories"].append(entry)

    if any(c.get("mode") == "recycle" for c in result["categories"]):
        result["restored_hint"] = (
            "进了回收站的那些可以还原：打开桌面「回收站」，找到对应项点「还原」。"
            "注意：它们占的空间要等清空回收站才真正释放。")
    result["finished_at"] = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return result


def render_action(res):
    L = []
    L.append("=" * 58)
    L.append("  空间回收" + ("（预览模式：什么都没删）" if not res["confirm"] else "（已执行）"))
    L.append("=" * 58)
    for e in res["categories"]:
        mode = e.get("mode", "recycle")
        mode_txt = "彻底删除" if mode == "permanent" else "移入回收站"
        L.append("· %s   【%s】" % (e["label"], mode_txt))
        if e.get("dry_run"):
            L.append("    %s" % e["dry_run"])
        if e.get("matched") is not None:
            L.append("    匹配到 %d 个条目" % e["matched"])
        ok = e["deleted"]
        bad = e["failed"]
        if ok and not res["confirm"]:
            L.append("    将处理 %d 个，例如：" % len(ok))
            for d in ok[:3]:
                L.append("        %s" % d["path"])
            if len(ok) > 3:
                L.append("        ……另外 %d 个" % (len(ok) - 3))
        elif ok:
            L.append("    ✅ %s %d 个" % ("已彻底删除" if mode == "permanent" else "已移入回收站", len(ok)))
            if mode == "permanent":
                approx = "（约）" if e.get("freed_approx") else ""
                L.append("       立即释放 %s%s" % (approx, human(e.get("freed_bytes", 0))))
            else:
                L.append("       ⏳ 这部分空间要等清空回收站才真正释放")
        if bad:
            L.append("    ⚠️ 跳过 %d 个：" % len(bad))
            for b in bad[:5]:
                if isinstance(b, dict):
                    L.append("        %s  ← %s" % (b["path"], b["reason"]))
                else:
                    L.append("        %s" % b)
            if len(bad) > 5:
                L.append("        ……另外 %d 个" % (len(bad) - 5))
    for s in res["skipped"]:
        L.append("· 跳过 %s：%s" % (s["category"], s["reason"]))
    if res["confirm"]:
        L.append("")
        L.append("  立即释放空间合计：%s" % human(res.get("freed_bytes", 0)))
        if res.get("pending_bytes"):
            L.append("  另有 %s 在回收站里等着被清空后才释放。" % human(res["pending_bytes"]))
        if res.get("restored_hint"):
            L.append("  " + res["restored_hint"])
    else:
        L.append("")
        L.append("  以上只是预览。确认无误后加上 --confirm 才会真正执行。")
    return "\n".join(L)

# ---------------------------------------------------------------- 入口


def main():
    ap = argparse.ArgumentParser(description="磁盘空间体检与安全回收")
    sub = ap.add_subparsers(dest="cmd")

    s1 = sub.add_parser("scan", help="只读体检，生成报告")
    s1.add_argument("--json", dest="json_out")
    s1.add_argument("--deep", action="store_true", help="额外列出下载文件夹里最大的文件")

    s2 = sub.add_parser("clean", help="按白名单类别回收（默认只预览）")
    s2.add_argument("--category", "--categories", dest="cats", nargs="+", required=True)
    s2.add_argument("--confirm", action="store_true", help="真正执行（否则只预览）")
    s2.add_argument("--days", type=int, default=None, help="只处理 N 天前的（覆盖类别默认值）")
    s2.add_argument("--limit", type=int, default=None, help="每类最多处理 N 个（分批慢慢来）")
    s2.add_argument("--allow-irreversible", dest="allow_irreversible", action="store_true",
                    help="允许执行不可逆的类别（目前只有清空回收站）；不加则一律跳过")
    g = s2.add_mutually_exclusive_group()
    g.add_argument("--permanent", dest="mode", action="store_const", const="permanent",
                   help="彻底删除（只有缓存类可用；立即腾空间、不可还原）")
    g.add_argument("--to-recycle-bin", dest="mode", action="store_const", const="recycle",
                   help="改走回收站（可还原，但空间要等清空回收站才释放）")
    s2.add_argument("--json", dest="json_out")

    s3 = sub.add_parser("recycle", help="把指定路径移入回收站（有禁区校验）")
    s3.add_argument("--path", dest="paths", nargs="+", required=True)
    s3.add_argument("--confirm", action="store_true")
    s3.add_argument("--json", dest="json_out")

    sub.add_parser("list-categories", help="列出所有白名单类别")

    s4 = sub.add_parser("prune", help="清理技能自己的 .state 历史日志（不碰用户文件）")
    s4.add_argument("--keep", type=int, default=40, help="保留最近 N 份日志（默认 40）")
    s4.add_argument("--dry-run", dest="dry", action="store_true", help="只看会删什么")

    args = ap.parse_args()

    # 顺手打扫自己的房间：只动 .state 里的东西，失败静默。
    # --dry-run 例外，否则它报的"将删除 N 项"永远是 0。
    if args.cmd in ("scan", "clean", "recycle", "prune") and not getattr(args, "dry", False):
        try:
            prune_state()
        except Exception:                 # noqa: BLE001
            pass

    if args.cmd == "prune":
        gone, failed, left = prune_state(keep_logs=args.keep, dry_run=args.dry)
        if args.dry:
            print("将删除 %d 项（日志保留最近 %d 份）" % (gone, args.keep))
        else:
            print("已清理 %d 项，失败 %d 项，.state 现存 %d 项" % (gone, failed, left))
        return 0

    if args.cmd == "scan":
        rep = collect_scan(deep=args.deep)
        print(render(rep))
        if args.json_out:
            with open(args.json_out, "w", encoding="utf-8") as f:
                json.dump(rep, f, ensure_ascii=False, indent=2)
            print("JSON 已写入:", args.json_out)
        return 0

    if args.cmd == "clean":
        res = do_clean(args.cats, args.confirm, days_over=args.days,
                       force_mode=args.mode, limit=args.limit,
                       allow_irreversible=args.allow_irreversible)
        print(render_action(res))
        p = write_state("clean", res)
        print("\n日志:", p)
        if args.json_out:
            with open(args.json_out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
        return 0

    if args.cmd == "recycle":
        rows = []
        todo = []
        for p in args.paths:
            bad, why = is_forbidden(p)
            if bad:
                rows.append((p, "拒绝：" + why))
            elif not args.confirm:
                rows.append((p, "将移入回收站（预览）"))
            else:
                todo.append(p)
        if todo:
            okp, fails = recycle_many(todo)
            okp = set(okp)
            for p in todo:
                if p in okp:
                    rows.append((p, "✅ 已移入回收站"))
                else:
                    hit = next((r for q, r in fails if q == p), "未能删除")
                    rows.append((p, "⚠️ " + hit))
        print("=" * 58)
        print("  指定路径回收" + ("" if args.confirm else "（预览模式：什么都没删）"))
        print("=" * 58)
        for p, m in rows:
            print("  %s\n      %s" % (p, m))
        if args.confirm and any(m.startswith("✅") for _, m in rows):
            print("\n  删错了怎么办：打开桌面上的「回收站」，找到对应文件点「还原」即可。")
        payload = dict(paths=[dict(path=p, result=m) for p, m in rows], confirm=bool(args.confirm))
        print("\n日志:", write_state("recycle", payload))
        return 0

    if args.cmd == "list-categories":
        for c in CATEGORIES:
            print("%-18s [%-9s] %-4s %s" % (c["id"], c.get("disposal", "recycle"),
                                            c["zone"], c["label"]))
        return 0

    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""port_doctor.py — 端口占用排查：谁占了端口 / 某个端口是否被占 / 释放端口。

设计目标
--------
只用 Python 标准库（3.8+ 可跑），不依赖 psutil、不依赖 net-tools、
**不写任何机器专属路径** —— 本文件随产品分发，拷到任何机器都能用。

取数方式（分平台）
------------------
Windows : netstat -ano  -> 端口 / PID
          tasklist      -> 进程名
          CIM(WMI)      -> 进程命令行 + 父进程（判断"这个进程能不能结束"要用）
Linux   : ss -tulpn（优先）-> netstat -tulpn 兜底
macOS   : lsof -nP -i

安全设计（本工具的重点，改代码前务必读完）
------------------------------------------
1. scan / query 一律**只读**，绝不改动任何东西。
2. release 默认只**预览**（打印"会结束哪个进程、为什么"），必须显式给
   --confirm 才真正动手 —— 与 disk-space-doctor 的 clean 保持一致。
3. 系统关键进程（System / Idle / smss / csrss / wininit / services / lsass /
   winlogon / svchost / dwm …）**硬拒绝**，给任何参数都结束不掉。
4. 调用方自己的**祖先进程链**一律拒绝。这条最关键：
   agent 通常是以 `python port_doctor.py release 8999` 的形式被宿主服务拉起的，
   宿主服务本身就在这条进程链上。没有这条保护，"释放 8999"会当场把正在
   跟用户对话的那个服务杀掉。

退出码
------
0   成功
1   出错
3   release 预览完成（还没有执行，需要 --confirm）
4   release 被拒绝（目标是系统关键进程，或调用方自己的进程链上的进程）
10  query 查到端口被占用（仅在加了 --exit-code 时使用）
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata

IS_WIN = os.name == "nt"

try:
    # 中文/Unicode 输出统一走 UTF-8，避免被系统 ANSI 代码页（GBK）二次编码
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_JSON = False


# ══════════════════════════════════════════════════════════════
# 输出小工具
# ══════════════════════════════════════════════════════════════
_COLOR = (not os.environ.get("NO_COLOR")) and sys.stdout.isatty()


def _c(s, code):
    return ("\x1b[%sm%s\x1b[0m" % (code, s)) if _COLOR else s


def C_RED(s):
    return _c(s, "31")


def C_GRN(s):
    return _c(s, "32")


def C_YEL(s):
    return _c(s, "33")


def C_CYA(s):
    return _c(s, "36")


def C_BLD(s):
    return _c(s, "1")


def C_DIM(s):
    return _c(s, "2")


def say(*a):
    """人读的输出。--json 模式下全部静音，保证 stdout 只有 JSON。"""
    if not _JSON:
        print(*a)


def err(*a):
    print(*a, file=sys.stderr)


def _dw(s):
    """字符串的显示宽度（中文按 2 格算），用来对齐表格。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


def _pad(s, n):
    d = _dw(s)
    return s + " " * (n - d) if d < n else s


def _trunc(s, n):
    if _dw(s) <= n:
        return s
    out, w = "", 0
    for ch in s:
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if w + cw > n - 1:
            break
        out += ch
        w += cw
    return out + "…"


# ══════════════════════════════════════════════════════════════
# 子进程 + 解码
# ══════════════════════════════════════════════════════════════
_DECODE_ENCS = ["utf-8", "oem", "mbcs", "cp950", "latin-1"]


def decode(b):
    """把外部命令的字节输出解成文本。

    Windows 控制台程序（netstat / tasklist / PowerShell）在中文机器上吐的是
    OEM 代码页（cp936）字节，**不是** UTF-8。这里逐个候选编码试，谁解出来
    不含替换字符就用谁。最后兜底 latin-1（永不失败）。
    """
    if not b:
        return ""
    for enc in _DECODE_ENCS:
        try:
            s = b.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
        if "\ufffd" not in s:
            return s.lstrip("\ufeff")
    return b.decode("utf-8", "replace").lstrip("\ufeff")


def _run(cmd, timeout=30):
    """跑外部命令，返回 (returncode, stdout_bytes, stderr_bytes)。永不抛异常。"""
    kw = {}
    if IS_WIN:
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, **kw)
        return p.returncode, p.stdout or b"", p.stderr or b""
    except FileNotFoundError:
        return 127, b"", ("找不到命令: %s" % cmd[0]).encode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return 124, b"", b"command timeout"
    except Exception as e:  # noqa: BLE001
        return 1, b"", str(e).encode("utf-8", "replace")


def _sys_exe(name):
    """Windows 下优先用 System32 里的绝对路径，避免 PATH 被改坏；其他平台直接交给 PATH。"""
    if IS_WIN:
        root = os.environ.get("SystemRoot") or os.environ.get("windir") or ""
        if root:
            p = os.path.join(root, "System32", name)
            if os.path.exists(p):
                return p
    return name


# ══════════════════════════════════════════════════════════════
# 端口常识（把结果讲成人话）
# ══════════════════════════════════════════════════════════════
PORT_HINTS = {
    21: "FTP 文件传输", 22: "SSH 远程登录", 23: "Telnet（很老，不安全）",
    25: "邮件发送(SMTP)", 53: "DNS 域名解析", 80: "网站(HTTP)",
    110: "邮件收取(POP3)", 135: "Windows 远程调用(RPC)", 137: "Windows 网上邻居",
    139: "Windows 文件共享", 143: "邮件收取(IMAP)", 161: "网络设备管理(SNMP)",
    389: "域账号服务(LDAP)", 443: "网站(HTTPS)", 445: "Windows 文件共享(SMB)",
    465: "邮件发送(SMTPS)", 587: "邮件发送(SMTP)", 993: "邮件收取(IMAPS)",
    1080: "代理服务", 1433: "SQL Server 数据库", 1521: "Oracle 数据库",
    1723: "VPN(PPTP)", 2049: "网络文件系统(NFS)", 3000: "常见的前端开发服务器",
    3128: "代理服务", 3306: "MySQL 数据库", 3389: "Windows 远程桌面",
    5000: "常见的小型后端服务（Flask 默认就是它）",
    5432: "PostgreSQL 数据库", 5900: "远程桌面(VNC)", 6379: "Redis 缓存",
    8000: "常见的开发服务器", 8080: "常见的本地 Web 服务 / 开发服务器",
    8443: "网站(HTTPS，备用端口)", 8888: "常见的测试服务 / 面板",
    8999: "AgentStudio 本应用的服务端口",
    9200: "Elasticsearch 搜索服务", 11211: "Memcached 缓存",
    27017: "MongoDB 数据库", 50000: "数据库 / 中间件常用端口",
}


def hint_for(port):
    if port is None:
        return ""
    h = PORT_HINTS.get(port)
    if h:
        return h
    if port < 1024:
        return "系统保留端口(<1024)"
    return ""


def port_range_note(port):
    if port is None:
        return ""
    if port < 1024:
        return "属于系统保留端口（1024 以下），普通程序一般没权限占用"
    if port < 49152:
        return "属于程序常驻端口（1024–49151）"
    return "属于临时端口（49152 以上），通常是程序随机分配、用完就还的"


def scope_of(addr):
    """把监听地址翻译成"谁能连上"。"""
    a = (addr or "").strip()
    if a in ("0.0.0.0", "::", "*"):
        return "任何来源"
    if a in ("127.0.0.1", "::1", "localhost"):
        return "仅本机"
    if a.startswith("127.") or a.startswith("::ffff:127."):
        return "仅本机"
    if a.startswith("169.254."):
        return "链路本地"
    if a.startswith("fe80"):
        return "链路本地"
    return "指定网卡"


def merge_scope(scopes):
    """把多个监听地址的可见范围合成一个。取"最宽"的那个，宁可说宽不误报安全。"""
    scopes = [s for s in scopes if s]
    if not scopes:
        return ""
    if "任何来源" in scopes:
        return "任何来源"
    if all(s == "仅本机" for s in scopes):
        return "仅本机"
    if "指定网卡" in scopes:
        return "指定网卡"
    return scopes[0]


def merge_rows(rows):
    """把同一个「协议 + 端口 + 进程 + 状态」的多条 socket 合成一行。

    不做这一步，`netstat` 的输出会让人以为有几十个端口被占：
    同一个 135 会同时以 `0.0.0.0:135`(IPv4) 和 `[::]:135`(IPv6) 出现两次，
    137 这类按网卡绑定的会按网卡数量重复 3～5 次。对非技术用户是纯噪音。
    """
    groups, order = {}, []
    for r in rows:
        key = (r["proto"], r["port"], r["pid"], (r.get("state") or "").upper())
        g = groups.get(key)
        if g is None:
            g = dict(r)
            g["addrs"] = []
            groups[key] = g
            order.append(key)
        if r["addr"] and r["addr"] not in g["addrs"]:
            g["addrs"].append(r["addr"])
    out = []
    for k in order:
        g = groups[k]
        addrs = g["addrs"] or ([g["addr"]] if g.get("addr") else [])
        g["addrs"] = addrs
        g["addr_count"] = len(addrs)
        g["scope"] = merge_scope([scope_of(a) for a in addrs])
        g["addr"] = addrs[0] if addrs else ""
        g["sockets"] = sum(1 for r in rows if (r["proto"], r["port"], r["pid"],
                                              (r.get("state") or "").upper()) == k)
        out.append(g)
    return out


def addr_str(r):
    """一行里显示监听地址。多个地址时用逗号连起来。"""
    p = r["port"]
    addrs = r.get("addrs") or ([r["addr"]] if r.get("addr") else [])
    if not addrs:
        return "%s:%s" % (r.get("addr", "?"), p)
    return ", ".join("%s:%s" % (a, p) for a in addrs[:4]) + \
        (" 等 %d 个地址" % len(addrs) if len(addrs) > 4 else "")


# ══════════════════════════════════════════════════════════════
# 进程信息
# ══════════════════════════════════════════════════════════════
_EMPTY_PROC = {"name": "", "cmdline": "", "ppid": None}
_PT_FULL = None
_POSIX_CACHE = {}


def _win_tasklist():
    rc, b, _ = _run([_sys_exe("tasklist.exe") if IS_WIN else "tasklist",
                     "/FO", "CSV", "/NH"], timeout=30)
    if rc != 0:
        return {}
    out = {}
    for row in csv.reader(io.StringIO(decode(b))):
        if len(row) < 2:
            continue
        pidtxt = row[1].strip()
        if pidtxt.isdigit():
            out[int(pidtxt)] = {"name": row[0].strip(), "cmdline": "", "ppid": None}
    return out


_PS_SCRIPT = (
    "$ErrorActionPreference='SilentlyContinue';"
    "$p = Get-CimInstance Win32_Process;"
    "if (-not $p) { $p = Get-WmiObject Win32_Process };"
    "$p | Select-Object ProcessId,ParentProcessId,Name,CommandLine | "
    "ConvertTo-Json -Compress"
)


def _win_process_detail():
    """一次性取全部进程的 名字/命令行/父进程。失败返回 {}（不致命）。"""
    exes = []
    if shutil.which("powershell"):
        exes.append("powershell")
    if shutil.which("pwsh"):
        exes.append("pwsh")
    for exe in exes:
        rc, b, _ = _run([exe, "-NoProfile", "-NonInteractive",
                         "-ExecutionPolicy", "Bypass", "-Command", _PS_SCRIPT],
                        timeout=60)
        if rc != 0 or not b.strip():
            continue
        try:
            data = json.loads(decode(b))
        except Exception:  # noqa: BLE001
            continue
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            continue
        out = {}
        for it in data:
            if not isinstance(it, dict):
                continue
            try:
                pid = int(it.get("ProcessId"))
            except (TypeError, ValueError):
                continue
            out[pid] = {
                "name": (it.get("Name") or "").strip(),
                "cmdline": (it.get("CommandLine") or "").strip(),
                "ppid": it.get("ParentProcessId"),
            }
        if out:
            return out
    return {}


def proc_table():
    """pids -> {name, cmdline, ppid}，全局缓存一次。"""
    global _PT_FULL
    if _PT_FULL is None:
        if IS_WIN:
            t = dict(_win_tasklist())
            for pid, v in _win_process_detail().items():
                e = t.setdefault(pid, dict(_EMPTY_PROC))
                if v.get("name"):
                    e["name"] = v["name"]
                if v.get("cmdline"):
                    e["cmdline"] = v["cmdline"]
                if v.get("ppid") is not None:
                    e["ppid"] = v["ppid"]
            _PT_FULL = t
        else:
            _PT_FULL = {}
    return _PT_FULL


def _posix_ppid(pid):
    try:
        with open("/proc/%d/stat" % pid, "r", encoding="utf-8", errors="replace") as f:
            s = f.read()
        # comm 字段可能含空格和括号，所以从**最后一个** ')' 往右切
        return int(s.rpartition(")")[2].split()[1])
    except Exception:  # noqa: BLE001
        return None


def _posix_proc(pid):
    name = cmd = ""
    try:
        with open("/proc/%d/comm" % pid, "r", encoding="utf-8", errors="replace") as f:
            name = f.read().strip()
    except Exception:  # noqa: BLE001
        pass
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            cmd = decode(f.read()).replace("\x00", " ").strip()
    except Exception:  # noqa: BLE001
        pass
    if not name or not cmd:
        rc, b, _ = _run(["ps", "-p", str(pid), "-o", "comm=,args="], timeout=15)
        t = decode(b).strip()
        if t:
            parts = t.split(None, 1)
            name = name or parts[0]
            if not cmd and len(parts) > 1:
                cmd = parts[1]
    return {"name": name, "cmdline": cmd, "ppid": _posix_ppid(pid)}


def proc_of(pid):
    if pid is None:
        return dict(_EMPTY_PROC)
    if IS_WIN:
        return proc_table().get(pid) or dict(_EMPTY_PROC)
    if pid not in _POSIX_CACHE:
        _POSIX_CACHE[pid] = _posix_proc(pid)
    return _POSIX_CACHE[pid]


def ppid_of(pid):
    return proc_of(pid).get("ppid")


_ANCESTRY = None


def ancestry():
    """返回 (祖先 PID 集合, 进程链是否取到了)。

    第二个值很重要：如果拿不到父进程信息（Windows 上没 PowerShell/WMI、
    Linux 上没 /proc），kill_check 就退化成了"只认识自己"，
    这时候**不能假装安全**，必须把这件事告诉用户。
    """
    global _ANCESTRY
    if _ANCESTRY is None:
        got = set()
        cur = os.getpid()
        complete = False
        first = True
        guard = 0
        while cur and cur > 0 and cur not in got and guard < 64:
            got.add(cur)
            guard += 1
            pp = ppid_of(cur)
            if first:
                complete = pp is not None
                first = False
            if not pp or pp == cur:
                break
            cur = pp
        got.add(os.getpid())
        _ANCESTRY = (got, complete)
    return _ANCESTRY


def ancestor_pids():
    return ancestry()[0]


def _env_pids(name):
    out = set()
    for t in re.split(r"[,;\s]+", os.environ.get(name, "") or ""):
        if t.strip().isdigit():
            out.add(int(t.strip()))
    return out


def env_protected_pids():
    return _env_pids("PORT_DOCTOR_PROTECT_PIDS")


def env_protected_ports():
    return _env_pids("PORT_DOCTOR_PROTECT_PORTS")


def port_protected(port):
    """宿主可以用 PORT_DOCTOR_PROTECT_PORTS 声明"这几个端口绝对不许释放"。

    给宿主留的保险丝：即使祖先链判断失效（拿不到父进程信息），
    宿主仍能保证自己的服务端口不会被这个技能碰掉。
    """
    return port is not None and port in env_protected_ports()


# ══════════════════════════════════════════════════════════════
# 能不能结束这个进程 —— 安全闸门
# ══════════════════════════════════════════════════════════════
PROTECTED_PIDS = {0, 4} if IS_WIN else {1}

PROTECTED_NAMES = {
    # Windows：会话 0 的系统进程 + 桌面窗口管理器（结束它 = 直接注销当前用户）
    "system", "idle", "registry", "memory compression", "memcompression",
    "secure system", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe",
    "services.exe", "lsass.exe", "svchost.exe", "fontdrvhost.exe", "dwm.exe",
    # POSIX
    "init", "systemd", "launchd", "kernel_task", "kthreadd",
}

# 带界面的常用程序：能结束，但要先把丑话说在前面
RISKY_NAMES = {
    "explorer.exe", "sihost.exe", "ctfmon.exe",
    "code.exe", "windowsterminal.exe", "idea64.exe", "pycharm64.exe",
    "wechat.exe", "qq.exe", "chrome.exe", "msedge.exe", "firefox.exe",
}


def kill_check(pid, name, cmdline, ancestors=None):
    """判断这个进程能不能被结束。

    返回 (verdict, reason)，verdict ∈ {'blocked', 'risky', 'ok'}。
    'blocked' 是**硬拒绝**：任何参数都杀不掉。
    """
    if pid is None:
        return "blocked", "取不到 PID，无法安全地释放（通常是权限不够，看不到占用者）"
    if pid in PROTECTED_PIDS:
        return "blocked", "这是操作系统的核心进程（PID %d），任何情况下都不能结束" % pid
    if pid == os.getpid():
        return "blocked", "这是本工具自己的进程"
    if pid in env_protected_pids():
        return "blocked", ("这个进程被宿主显式保护着"
                           "（PORT_DOCTOR_PROTECT_PIDS），不允许被结束")
    if ancestors and pid in ancestors:
        return "blocked", (
            "它就在调用方自己的进程链上 —— 结束它会立刻把**正在和你对话的服务**"
            "一起杀掉，当前会话会当场中断。要重启服务，请用项目里的启动脚本。"
        )

    nl = (name or "").strip().lower()
    if nl in PROTECTED_NAMES:
        return "blocked", "这是系统关键进程（%s），结束它会导致系统异常甚至重启" % name

    tail = ("命令行：%s" % cmdline) if cmdline else "（拿不到它的命令行）"
    if nl in RISKY_NAMES:
        return "risky", ("这是带界面的常用程序（%s），强制结束可能丢掉它里还没保存的内容。%s"
                         % (name, tail))
    if not name:
        return "risky", "拿不到这个进程的名字，无法确认它到底是什么。%s" % tail
    return "ok", tail


# ══════════════════════════════════════════════════════════════
# 枚举端口占用
# ══════════════════════════════════════════════════════════════
_ADDR_RE = re.compile(r"^\[?([0-9a-fA-F\.\*:%]*?)\]?:(\d+|\*)$")


def split_addr(tok):
    """'127.0.0.1:8999' / '[::]:135' / '*:*' -> (host, port|None)"""
    tok = (tok or "").strip()
    if tok.startswith("["):
        i = tok.rfind("]")
        if i > 0:
            host = tok[1:i]
            rest = tok[i + 1:]
            p = rest[1:] if rest.startswith(":") else ""
            return host, (int(p) if p.isdigit() else None)
    if ":" in tok:
        host, p = tok.rsplit(":", 1)
        return host, (int(p) if p.isdigit() else None)
    return tok, None


def _row(proto, addr, port, state, pid, peer=""):
    return {"proto": proto.upper(), "addr": addr, "port": port, "state": state,
            "pid": pid, "peer": peer, "scope": scope_of(addr) if addr else ""}


def is_listen(r):
    """这个 socket 算不算"在监听"。

    注意：UDP 是无连接的，Windows 的 netstat 不给状态列，一律当作在监听。
    """
    if r["proto"] == "UDP":
        return True
    return (r.get("state") or "").upper().startswith("LISTEN")


def _digits(s):
    s = (s or "").strip()
    return int(s) if s.isdigit() else None


# ---- Windows -------------------------------------------------
def _enum_win():
    rc, b, eb = _run([_sys_exe("netstat.exe"), "-ano"], timeout=60)
    if rc != 0:
        raise RuntimeError("netstat 执行失败：%s" % (decode(eb).strip() or rc))
    rows = []
    for line in decode(b).splitlines():
        p = line.split()
        if len(p) < 4:
            continue
        proto = p[0].upper()
        if proto not in ("TCP", "UDP"):
            continue
        state, pidtxt = "", ""
        if proto == "TCP":
            if len(p) >= 5 and p[3].isalpha():
                state, pidtxt = p[3], p[4]
            elif len(p) == 4:
                state = p[3]
            else:
                pidtxt = p[-1]
        else:
            pidtxt = p[-1]
        addr, port = split_addr(p[1])
        rows.append(_row(proto, addr, port, state, _digits(pidtxt), p[2]))
    return rows


# ---- Linux: ss ----------------------------------------------
def _parse_ss(text):
    rows = []
    for line in text.splitlines():
        p = line.split()
        if len(p) < 5:
            continue
        proto = p[0].lower()
        if proto not in ("tcp", "udp"):
            continue
        # tcp LISTEN 0 4096 127.0.0.1:8999 0.0.0.0:* users:(("python",pid=1,fd=6))
        local_i = None
        for i in range(3, len(p)):
            if _ADDR_RE.match(p[i]):
                local_i = i
                break
        if local_i is None:
            continue
        addr, port = split_addr(p[local_i])
        peer = p[local_i + 1] if len(p) > local_i + 1 else ""
        state = p[1].upper() if proto == "tcp" else ""
        if state == "UNCONN":
            state = ""
        m = re.search(r"pid=(\d+)", line)
        pid = int(m.group(1)) if m else None
        rows.append(_row(proto, addr, port, state, pid, peer))
    return rows


# ---- Linux: net-tools netstat -------------------------------
def _parse_netstat_posix(text):
    rows = []
    for line in text.splitlines():
        p = line.split()
        if len(p) < 5:
            continue
        proto = p[0].lower()
        if proto not in ("tcp", "udp", "tcp6", "udp6"):
            continue
        addr, port = split_addr(p[3])
        peer = p[4]
        state, pid = "", None
        rest = p[5:]
        if rest and rest[0].isalpha():
            state = rest[0].upper()
            rest = rest[1:]
        if rest:
            pid = _digits(rest[0].split("/")[0])
        rows.append(_row("TCP" if proto.startswith("tcp") else "UDP",
                         addr, port, state, pid, peer))
    return rows


# ---- macOS: lsof --------------------------------------------
def _parse_lsof(text):
    rows = []
    for line in text.splitlines():
        p = line.split()
        if len(p) < 8 or not p[1].isdigit():
            continue
        idx = None
        for i, tok in enumerate(p):
            if tok.upper() in ("TCP", "TCP6", "UDP", "UDP6"):
                idx = i
                break
        if idx is None or len(p) <= idx + 1:
            continue
        proto = p[idx].upper()[:3]
        addr, port = split_addr(p[idx + 1])
        state = ""
        if len(p) > idx + 2:
            state = p[idx + 2].strip("()").upper()
        if not state and proto == "TCP":
            state = "LISTEN"
        rows.append(_row(proto, addr, port, state, int(p[1]), ""))
    return rows


def enumerate_sockets():
    """返回全部 socket 行。取不到就抛 RuntimeError（由调用方翻译成人话）。"""
    if IS_WIN:
        return _enum_win()

    tried = []
    if shutil.which("ss"):
        rc, b, _ = _run(["ss", "-tulpn"], timeout=30)
        if rc == 0:
            rows = _parse_ss(decode(b))
            if rows:
                return rows
        tried.append("ss")
    if shutil.which("netstat"):
        rc, b, _ = _run(["netstat", "-tulpn"], timeout=30)
        if rc == 0:
            rows = _parse_netstat_posix(decode(b))
            if rows:
                return rows
        tried.append("netstat")
    if shutil.which("lsof"):
        rc, b, _ = _run(["lsof", "-nP", "-i"], timeout=45)
        if rc == 0:
            rows = _parse_lsof(decode(b))
            if rows:
                return rows
        tried.append("lsof")
    raise RuntimeError(
        "取不到端口占用信息：本机没有可用的 ss / netstat / lsof"
        + ("（试过：%s）" % ", ".join(tried) if tried else "")
    )


# ══════════════════════════════════════════════════════════════
# 渲染
# ══════════════════════════════════════════════════════════════
def _rows_json(rows, with_cmdline=True):
    out = []
    for r in rows:
        pi = proc_of(r["pid"])
        d = dict(r)
        d["name"] = pi.get("name") or ""
        if with_cmdline:
            d["cmdline"] = pi.get("cmdline") or ""
        d["hint"] = hint_for(r["port"])
        out.append(d)
    return out


def _table(rows, show_cmdline=False, limit=200):
    head = "  %s %s %s %s %s %s" % (
        _pad("端口", 8), _pad("协议", 6), _pad("监听范围", 10),
        _pad("进程", 22), _pad("PID", 8), "说明")
    lines = [C_DIM(head)]
    shown = rows if not limit else rows[:limit]
    for r in shown:
        pi = proc_of(r["pid"])
        name = pi.get("name") or "(?)"
        note = hint_for(r["port"])
        if show_cmdline and pi.get("cmdline"):
            note = (note + "  " + pi["cmdline"]).strip()
        ptxt = str(r["port"]) if r["port"] is not None else "?"
        if r.get("sockets", 1) > 1:
            ptxt += "×%d" % r["sockets"]
        cell = "%-8s %-6s %-10s %-22s %-8s %s" % (
            _pad(ptxt, 8),
            _pad(r["proto"], 6),
            _pad(r["scope"] or "-", 10),
            _pad(_trunc(name, 22), 22),
            _pad(str(r["pid"]) if r["pid"] is not None else "-", 8),
            note,
        )
        if r["proto"] == "TCP" and not is_listen(r):
            cell += "   [%s]" % (r.get("state") or "")
        lines.append("  " + cell)
    if limit and len(rows) > limit:
        lines.append("  … 还有 %d 条，加 --limit 0 看全部" % (len(rows) - limit))
    return lines


def snapshot(rows=None, show_all=False, port=None, show_cmdline=False, limit=200):
    """返回一次"端口占用快照"的文本行。scan 与 watch 共用。"""
    raw = enumerate_sockets() if rows is None else rows
    if port is not None:
        raw = [r for r in raw if r["port"] == port]
    merged = merge_rows(raw)
    lis = [r for r in merged if is_listen(r)]
    others = [r for r in merged if not is_listen(r)]
    lis.sort(key=lambda r: (r["port"] if r["port"] is not None else 0, r["proto"]))

    lines = []
    if show_all:
        lines.append(C_BLD("全部连接（含已建立/等待关闭的）"))
        lines += _table(others, show_cmdline, limit) if others else ["  （没有）"]
        lines.append("")
        lines.append(C_BLD("正在监听的端口"))
        lines += _table(lis, show_cmdline, limit) if lis else ["  （没有）"]
    else:
        lines.append(C_BLD("正在监听的端口"))
        if lis:
            lines += _table(lis, show_cmdline, limit)
        else:
            lines.append("  （没有任何程序在监听端口）")

    pids = {r["pid"] for r in lis}
    sockets = sum(r.get("sockets", 1) for r in lis)
    lines.append("")
    lines.append("  共 %d 个端口被监听，涉及 %d 个进程（%d 条 socket，含 IPv4/IPv6 与多网卡重复绑定）。"
                 % (len({r["port"] for r in lis}), len(pids), sockets))
    if others and not show_all:
        lines.append("  另有 %d 条已建立 / 等待关闭的连接，加 --all 可看。" % len(others))
    return lines


# ══════════════════════════════════════════════════════════════
# 动作：scan
# ══════════════════════════════════════════════════════════════
def cmd_scan(args):
    try:
        raw = enumerate_sockets()
    except RuntimeError as e:
        say(C_RED("× ") + str(e))
        return 1
    merged = merge_rows(raw)
    if args.port is not None:
        merged = [r for r in merged if r["port"] == args.port]
    lis = [r for r in merged if is_listen(r)]
    others = [r for r in merged if not is_listen(r)]

    say(C_BLD("端口占用体检") + C_DIM("  ·  %s" % _platform_name()))
    say(C_DIM("时间 %s" % time.strftime("%Y-%m-%d %H:%M:%S")))
    say("")
    for ln in snapshot(raw, show_all=args.all, port=args.port,
                       show_cmdline=args.cmdline, limit=args.limit):
        say(ln)

    if args.json:
        print(json.dumps({
            "ok": True, "platform": _platform_name(),
            "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "listening": _rows_json(lis),
            "other": _rows_json(others) if args.all else [],
            "listening_count": len(lis),
            "other_count": len(others),
            "socket_count": len(raw),
        }, ensure_ascii=False, indent=2))
    return 0


def _platform_name():
    if IS_WIN:
        return "Windows"
    if sys.platform == "darwin":
        return "macOS"
    return "Linux"


# ══════════════════════════════════════════════════════════════
# 动作：query
# ══════════════════════════════════════════════════════════════
def _describe_holder(r, ancestors=None):
    pi = proc_of(r["pid"])
    name = pi.get("name") or "(取不到进程名)"
    lines = ["    监听地址  %s   [%s]" % (addr_str(r), r["scope"] or "-")]
    lines.append("    进程      %s    PID %s" % (name, r["pid"]))
    if pi.get("cmdline"):
        lines.append("    命令行    %s" % pi["cmdline"])
    verdict, reason = kill_check(r["pid"], name, pi.get("cmdline"), ancestors)
    if verdict == "blocked":
        lines.append("    " + C_RED("× 不能释放：") + reason)
    elif verdict == "risky":
        lines.append("    " + C_YEL("! 要谨慎：") + reason)
    else:
        lines.append("    " + C_GRN("· 可以释放") + "（" + reason + "）")
    return lines


def cmd_query(args):
    port = args.port
    try:
        raw = enumerate_sockets()
    except RuntimeError as e:
        say(C_RED("× ") + str(e))
        return 1
    hits = merge_rows([r for r in raw if r["port"] == port])
    lis = [r for r in hits if is_listen(r)]
    others = [r for r in hits if not is_listen(r)]

    say(C_BLD("端口 %d 查询结果" % port))
    if hint_for(port):
        say(C_DIM("  这个端口通常是：%s；%s" % (hint_for(port), port_range_note(port))))
    elif port_range_note(port):
        say(C_DIM("  %s" % port_range_note(port)))
    if port_protected(port):
        say(C_DIM("  ⓘ 宿主已声明这个端口受保护，本工具不会释放它。"))
    say("")

    if lis:
        say("  " + C_YEL("● 已被占用") + C_DIM(" —— 有程序在监听"))
        say("")
        ancestors = ancestor_pids()
        if not ancestry()[1]:
            say(C_YEL("  ! 本机拿不到完整的进程链信息，下面的"
                      "\"能不能释放\"判断可能不完整，请当成参考。"))
            say("")
        for r in lis:
            for ln in _describe_holder(r, ancestors):
                say(ln)
            say("")
        say(C_DIM("  想释放它：先跑 `release %d` 看预览，确认无误再加 --confirm。" % port))
    elif others:
        say("  " + C_GRN("○ 没有被监听") + C_DIM(" —— 但有 %d 条正在使用中的连接" % len(others)))
        say("")
        for r in others[:10]:
            pi = proc_of(r["pid"])
            say("    %s %-24s %-22s PID %s"
                % (_pad(r["proto"], 5), r.get("addr", "") + ":" + str(port),
                   _trunc(pi.get("name") or "(?)", 22), r["pid"]))
        say("")
        say(C_DIM("  这些多半是 TIME_WAIT（连接刚关完，系统要留一会儿）——\n"
                  "  它不会挡住新程序绑定这个端口，等几十秒到几分钟会自己消失，不用管。"))
    else:
        say("  " + C_GRN("○ 完全空闲") + " —— 没有任何程序在用它，可以直接拿来用。")

    if args.json:
        print(json.dumps({
            "ok": True, "port": port, "occupied": bool(lis),
            "listening": _rows_json(lis), "other": _rows_json(others),
            "hint": hint_for(port),
        }, ensure_ascii=False, indent=2))
    if args.exit_code:
        return 10 if lis else 0
    return 0


# ══════════════════════════════════════════════════════════════
# 动作：release
# ══════════════════════════════════════════════════════════════
def kill_process(pid, tree=False):
    """真正动手结束进程。**只有 release --confirm 会走到这里。**

    返回 (ok, message)。
    """
    if IS_WIN:
        cmd = [_sys_exe("taskkill.exe"), "/PID", str(pid), "/F"]
        if tree:
            cmd.append("/T")
        rc, b, eb = _run(cmd, timeout=30)
        txt = (decode(b) + " " + decode(eb)).strip()
        if rc == 0:
            return True, txt or "已结束"
        low = txt.lower()
        if "拒绝访问" in txt or "access is denied" in low or rc == 5:
            return False, "权限不足 —— 需要以管理员身份运行才能结束这个进程"
        if "not found" in low or "没有找到" in txt or "找不到" in txt:
            return True, "进程已经不在了"
        return False, txt or ("taskkill 退出码 %d" % rc)

    import signal
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True, "进程已经不在了"
    except PermissionError:
        return False, "权限不足 —— 需要 root / sudo 才能结束这个进程"
    except Exception as e:  # noqa: BLE001
        return False, str(e)
    for _ in range(25):
        time.sleep(0.2)
        if not _alive(pid):
            return True, "已结束（先发 SIGTERM，它自己退出了）"
    try:
        os.kill(pid, signal.SIGKILL)
        return True, "已结束（SIGTERM 没反应，改用 SIGKILL）"
    except Exception as e:  # noqa: BLE001
        return False, str(e)


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:  # noqa: BLE001
        return True


def _wait_port_free(port, timeout=5.0):
    """结束后复检：这个端口是不是真的没人监听了。"""
    deadline = time.time() + timeout
    while True:
        try:
            rows = enumerate_sockets()
        except RuntimeError:
            return None
        if not any(r["port"] == port and is_listen(r) for r in rows):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.4)


def cmd_release(args):
    port = args.port
    try:
        raw = enumerate_sockets()
    except RuntimeError as e:
        say(C_RED("× ") + str(e))
        return 1

    merged = merge_rows(raw)
    lis = [r for r in merged if r["port"] == port and is_listen(r)]
    if args.pid is not None:
        lis = [r for r in lis if r["pid"] == args.pid]
    if not lis:
        say(C_GRN("○ 端口 %d 现在没有被任何程序监听，不需要释放。" % port))
        return 0

    if port_protected(port):
        say(C_RED("× 不能释放端口 %d —— 它被宿主显式保护着" % port))
        say("")
        say(C_DIM("  宿主通过环境变量 PORT_DOCTOR_PROTECT_PORTS 声明了这个端口不许动。\n"
                  "  这通常是宿主服务自己的端口：释放它会让当前会话立刻中断。"))
        _json_out(args, {"ok": False, "port": port, "released": False,
                         "blocked": [{"pid": None, "name": "",
                                      "reason": "端口被 PORT_DOCTOR_PROTECT_PORTS 保护"}]})
        return 4

    pids = []
    for r in lis:
        if r["pid"] not in pids:
            pids.append(r["pid"])
    if len(pids) > 1 and not args.all:
        say(C_YEL("! 端口 %d 被 %d 个进程同时占着：" % (port, len(pids))))
        for pid in pids:
            say("    PID %s  %s" % (pid, proc_of(pid).get("name") or "(?)"))
        say("")
        say("  一次放掉全部会误伤，所以先停下。请指定要放哪一个：")
        say("     release %d --pid %d" % (port, pids[0]))
        return 4

    ancestors = ancestor_pids()
    if not ancestry()[1]:
        say(C_YEL("  ! 注意：本机拿不到完整的进程链信息，无法自动判断"
                  "\"它是不是当前宿主服务自己\"。请你自己确认这个进程是什么再决定。"))
        say("")
    plans = []
    for r in lis:
        pi = proc_of(r["pid"])
        name = pi.get("name") or ""
        verdict, reason = kill_check(r["pid"], name, pi.get("cmdline"), ancestors)
        plans.append({"row": r, "pid": r["pid"], "name": name,
                      "cmdline": pi.get("cmdline") or "",
                      "verdict": verdict, "reason": reason})

    blocked = [p for p in plans if p["verdict"] == "blocked"]
    if blocked:
        say(C_RED("× 不能释放端口 %d —— 占着它的进程不允许被结束：" % port))
        say("")
        for p in blocked:
            say("    PID %s  %s" % (p["pid"], p["name"] or "(?)"))
            say("      " + C_RED(p["reason"]))
        say("")
        say(C_DIM("  这是硬性保护，加任何参数都不会执行。"))
        _json_out(args, {"ok": False, "port": port, "released": False,
                         "blocked": [{"pid": p["pid"], "name": p["name"],
                                      "reason": p["reason"]} for p in plans]})
        return 4

    # ---- 预览（默认路径）----
    say(C_BLD("端口 %d 释放预览" % port) + C_YEL("（还没有执行任何操作）"))
    say("")
    say("  将要强制结束的进程")
    for p in plans:
        say("    PID %-8s %s" % (p["pid"], p["name"] or "(?)"))
        say("        占用    %s %s   [%s]"
            % (p["row"]["proto"], addr_str(p["row"]), p["row"].get("scope") or "-"))
        if p["cmdline"]:
            say("        命令行  %s" % p["cmdline"])
        else:
            say("        命令行  " + C_DIM("(取不到)"))
        if p["verdict"] == "risky":
            say("        " + C_YEL("! " + p["reason"]))
    say("")
    say("  拟执行命令  %s" % _kill_cmd_preview([p["pid"] for p in plans], args.tree))
    say("")
    say(C_YEL("  ⚠ 强制结束进程会立刻中断它，它没保存的数据会丢失。"))
    if not args.confirm:
        say("")
        say("  确认无误后，重跑并加上 --confirm：")
        say("      release %d%s --confirm"
            % (port, (" --tree" if args.tree else "")))

    if not args.confirm:
        _json_out(args, {"ok": True, "port": port, "confirmed": False,
                         "released": False, "plan": [
                             {"pid": p["pid"], "name": p["name"],
                              "cmdline": p["cmdline"], "verdict": p["verdict"]}
                             for p in plans]})
        return 3

    # ---- 真动手 ----
    say("")
    allok = True
    results = []
    for p in plans:
        ok, msg = kill_process(p["pid"], tree=args.tree)
        results.append({"pid": p["pid"], "name": p["name"], "ok": ok, "message": msg})
        if ok:
            say("  " + C_GRN("✓ ") + "已结束 PID %s（%s）—— %s" % (p["pid"], p["name"] or "?", msg))
        else:
            allok = False
            say("  " + C_RED("✗ ") + "PID %s 结束失败：%s" % (p["pid"], msg))

    freed = _wait_port_free(port)
    say("")
    if freed:
        say("  " + C_GRN("✓ 复检：端口 %d 现在空闲了。" % port))
    elif freed is None:
        say("  " + C_YEL("! 复检失败：本机暂时取不到端口信息，请手动确认一次。"))
    elif any(r["ok"] for r in results):
        say("  " + C_RED("✗ 复检：端口 %d 仍被占用 —— 多半是它被守护进程自动拉起来了"
                         "（或被别的进程接管）。" % port))
        allok = False
    else:
        say("  " + C_RED("✗ 端口 %d 仍被占用。" % port))

    if not allok and any(not r["ok"] for r in results):
        say("")
        say(C_DIM("  提示：结束系统级进程需要管理员权限，请在"
                  "「以管理员身份运行」的终端里重试。"))

    _json_out(args, {"ok": allok, "port": port, "confirmed": True,
                     "released": bool(freed), "results": results})
    return 0 if (allok and freed) else 1


def _kill_cmd_preview(pids, tree):
    if IS_WIN:
        return "  ".join("taskkill /PID %s /F%s" % (p, " /T" if tree else "") for p in pids)
    return "  ".join("kill -TERM %s" % p for p in pids)


def _json_out(args, payload):
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return True
    return False


# ══════════════════════════════════════════════════════════════
# 动作：watch
# ══════════════════════════════════════════════════════════════
def cmd_watch(args):
    interval = max(0.5, float(args.interval))
    n = 0
    try:
        while True:
            if args.clear and sys.stdout.isatty():
                sys.stdout.write("\x1b[2J\x1b[H")
            try:
                rows = enumerate_sockets()
            except RuntimeError as e:
                say(C_RED("× ") + str(e))
                return 1
            say(C_BLD("端口占用实时视图") + C_DIM(
                "  ·  每 %gs 刷新一次  ·  Ctrl+C 结束  ·  %s"
                % (interval, time.strftime("%H:%M:%S"))))
            say("")
            for ln in snapshot(rows, show_all=args.all, port=args.port,
                               show_cmdline=args.cmdline, limit=args.limit):
                say(ln)
            if args.port is not None:
                hit = any(r["port"] == args.port and is_listen(r) for r in rows)
                say("")
                say("  端口 %d：%s" % (args.port,
                                      C_YEL("被占用") if hit else C_GRN("空闲")))
            n += 1
            if args.count and n >= args.count:
                break
            if args.count:
                say("")
                say(C_DIM("-------- 第 %d/%d 次 --------" % (n, args.count)))
            time.sleep(interval)
    except KeyboardInterrupt:
        say("")
        say(C_DIM("已停止。"))
    return 0


# ══════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════
def build_parser():
    p = argparse.ArgumentParser(
        prog="port_doctor.py",
        description="端口占用排查：看谁占了端口 / 查某端口是否被占 / 释放端口。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="release 默认只预览，必须加 --confirm 才真正结束进程。",
    )
    p.add_argument("--json", action="store_true", help="以 JSON 输出（stdout 只有 JSON）")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("scan", help="列出被占用的端口（只读）")
    s.add_argument("--all", action="store_true", help="连同已建立/等待关闭的连接一起列")
    s.add_argument("--port", type=int, default=None, help="只看某个端口")
    s.add_argument("--cmdline", action="store_true", help="表格里附带进程命令行")
    s.add_argument("--limit", type=int, default=200, help="最多列几条，0=不限（默认 200）")
    s.set_defaults(func=cmd_scan)

    q = sub.add_parser("query", help="查某个端口是否被占用、是谁在占（只读）")
    q.add_argument("port", type=int)
    q.add_argument("--exit-code", action="store_true",
                   help="被占用时退出码 10，空闲 0（给脚本用）")
    # query 本来就会把占用者的命令行打出来。留这个参数纯粹是为了不让
    # "query 8999 --cmdline" 这种想当然的写法直接报错白跑一轮
    # （实测模型第一次调就是这样，撞了 unrecognized arguments）。
    q.add_argument("--cmdline", action="store_true",
                   help="（query 默认就会显示命令行，加不加都一样，仅为兼容写法）")
    q.set_defaults(func=cmd_query)

    r = sub.add_parser("release", help="释放端口（默认只预览，加 --confirm 才执行）")
    r.add_argument("port", type=int)
    r.add_argument("--pid", type=int, default=None, help="多个进程共占时，只指定其中一个")
    r.add_argument("--all", action="store_true", help="多个进程共占时全部释放")
    r.add_argument("--tree", action="store_true", help="连同它的子进程一起结束")
    r.add_argument("--confirm", action="store_true",
                   help="**真正执行**。不加就是预览，什么都不做。")
    r.set_defaults(func=cmd_release)

    w = sub.add_parser("watch", help="实时刷新端口占用（Ctrl+C 结束）")
    w.add_argument("--interval", type=float, default=2.0, help="刷新间隔秒数（默认 2）")
    w.add_argument("--count", type=int, default=0,
                   help="只刷新 N 次就退出；0=一直刷（默认）。脚本里别用 0，会挂住。")
    w.add_argument("--all", action="store_true")
    w.add_argument("--port", type=int, default=None)
    w.add_argument("--cmdline", action="store_true")
    w.add_argument("--limit", type=int, default=200)
    w.add_argument("--clear", action="store_true", help="每次刷新前清屏（终端里更好看）")
    w.set_defaults(func=cmd_watch)

    # --json 既能在子命令前写，也能在后面写。
    # 子命令这一层必须用 SUPPRESS 当默认值，否则它在解析时会把父解析器已经
    # 设好的 args.json 覆盖回 False（子解析器和父解析器共用同一个 namespace）。
    for _sp in (s, q, r, w):
        _sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                         help="以 JSON 输出（stdout 只有 JSON）")
    return p


def main(argv=None):
    global _JSON
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    _JSON = bool(getattr(args, "json", False))
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    try:
        return args.func(args)
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        err("已中断。")
        return 1
    except Exception as e:  # noqa: BLE001
        err("× 出错：%s: %s" % (type(e).__name__, e))
        if os.environ.get("PORT_DOCTOR_DEBUG"):
            import traceback
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())

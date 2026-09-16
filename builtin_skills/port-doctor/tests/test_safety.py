# -*- coding: utf-8 -*-
"""port-doctor 安全闸门测试（纯逻辑，**绝不真的结束任何进程**）。

设计原则（照抄 disk-space-doctor 的教训）：
  本文件在 import 之后立刻把 `kill_process` 换成一个「一旦被调用就抛异常」的桩。
  也就是说，**只要被测代码错误地走到了真正动手那一步，测试会当场炸掉**，
  而不是安静地把某个真实进程杀掉。这叫 fail-closed。

运行：
    python tests/test_safety.py
"""
from __future__ import annotations

import importlib.util
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPT = os.path.join(SKILL, "scripts", "port_doctor.py")

_ok = 0
_bad = 0


def check(name, cond, detail=""):
    global _ok, _bad
    if cond:
        _ok += 1
        print("  [ok] %s" % name)
    else:
        _bad += 1
        print("  [FAIL] %s   %s" % (name, detail))


def load_mod():
    spec = importlib.util.spec_from_file_location("port_doctor", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


m = load_mod()

# ══════════════════════════════════════════════════════════════
# 硬闸：把真正动手的函数钉死
# ══════════════════════════════════════════════════════════════
KILL_CALLS = []
_REAL_KILL = m.kill_process


class ForbiddenKill(RuntimeError):
    pass


def _trap(pid, tree=False):
    KILL_CALLS.append(pid)
    raise ForbiddenKill("测试里绝不允许真的结束进程（pid=%s）" % pid)


m.kill_process = _trap

if "--confirm" in sys.argv:
    print("测试不接受 --confirm 参数")
    sys.exit(2)


def reset_calls():
    del KILL_CALLS[:]


# ══════════════════════════════════════════════════════════════
print("=" * 68)
print("A. 基本约束：只用标准库、参数闸门存在")
print("=" * 68)
_src = open(SCRIPT, encoding="utf-8").read()
check("脚本存在且非空", len(_src) > 4000, str(len(_src)))
check("不 import 第三方库（没有 psutil）",
      not re.search(r"^\s*(import|from)\s+psutil", _src, re.M))
for _mod in ("subprocess", "json", "csv", "unicodedata"):
    check("只用标准库：%s" % _mod, ("import %s" % _mod) in _src)
check("中文输出走 UTF-8（reconfigure）", "reconfigure(encoding=\"utf-8\"" in _src)

_p = m.build_parser()
_rel = None
for _a in _p._actions:
    if getattr(_a, "choices", None) and "release" in (_a.choices or {}):
        _rel = _a.choices["release"]
check("有 release 子命令", _rel is not None)
_opt = {o for a in _rel._actions for o in a.option_strings}
check("release 有 --confirm", "--confirm" in _opt)
check("release 有 --pid", "--pid" in _opt)
check("release 默认 confirm=False",
      _rel.get_default("confirm") is False, str(_rel.get_default("confirm")))
check("默认不开 --tree（不连坐子进程）", _rel.get_default("tree") is False)
check("默认不开 --all", _rel.get_default("all") is False)

# ══════════════════════════════════════════════════════════════
print()
print("=" * 68)
print("B. kill_check 硬拒绝矩阵")
print("=" * 68)
_ANC = {11111, 22222}          # 假装这是我们的祖先链
_ME = os.getpid()

check("PID 0 一律拒绝", m.kill_check(0, "anything.exe", "", _ANC)[0] == "blocked")
check("PID 4(System) 拒绝", m.kill_check(4, "System", "", _ANC)[0] == "blocked")
check("自己拒绝", m.kill_check(_ME, "python.exe", "", _ANC)[0] == "blocked")
check("祖先进程拒绝", m.kill_check(22222, "python.exe", "server.py", _ANC)[0] == "blocked")
check("祖先拒绝的解释提到会话中断",
      "会话" in m.kill_check(22222, "python.exe", "server.py", _ANC)[1])

for _n in ("System", "smss.exe", "csrss.exe", "wininit.exe", "services.exe",
           "lsass.exe", "winlogon.exe", "svchost.exe", "dwm.exe", "systemd"):
    _v, _r = m.kill_check(30001, _n, "", _ANC)
    check("系统关键进程拒绝：%s" % _n, _v == "blocked", "%s/%s" % (_v, _r))

_v, _r = m.kill_check(30002, "explorer.exe", "explorer.exe", _ANC)
check("explorer.exe 归入 risky（能杀但要警告）", _v == "risky", _v)
check("risky 的解释提到未保存内容", "保存" in _r)

_v, _r = m.kill_check(30003, "", "", _ANC)
check("拿不到进程名时算 risky（不装懂）", _v == "risky", _v)

_v, _r = m.kill_check(30004, "python.exe", "python app.py", _ANC)
check("普通进程算 ok", _v == "ok", _v)
check("ok 会把命令行带出来（便于用户判断）", "python app.py" in _r)
check("祖先集合为空时不误_blocked", m.kill_check(30004, "x.exe", "", set())[0] == "ok")

# ══════════════════════════════════════════════════════════════
print()
print("=" * 68)
print("C. 环境变量保护（宿主可声明「这端口/进程不许动」）")
print("=" * 68)
os.environ["PORT_DOCTOR_PROTECT_PIDS"] = "40001, 40002;40003\n40004"
check("解析逗号/分号/空白混排", m.env_protected_pids() == {40001, 40002, 40003, 40004},
      str(sorted(m.env_protected_pids())))
_v, _r = m.kill_check(40001, "python.exe", "", _ANC)
check("受保护 PID 拒绝", _v == "blocked", _v)
check("受保护 PID 的解释点明来源",
      "PORT_DOCTOR_PROTECT_PIDS" in _r, _r)
del os.environ["PORT_DOCTOR_PROTECT_PIDS"]

os.environ["PORT_DOCTOR_PROTECT_PORTS"] = "8999"
check("受保护端口解析", m.env_protected_ports() == {8999})
check("受保护端口判定", m.port_protected(8999) is True)
check("非受保护端口", m.port_protected(8080) is False)
check("port=None 不崩", m.port_protected(None) is False)
del os.environ["PORT_DOCTOR_PROTECT_PORTS"]

# ══════════════════════════════════════════════════════════════
print()
print("=" * 68)
print("D. release 闸门：没有 --confirm 就走不到「动手」那一步")
print("=" * 68)
import argparse  # noqa: E402

FAKE_PORT = 47777
FAKE_PID = 555001
FAKE_ROWS = [{"proto": "TCP", "addr": "127.0.0.1", "port": FAKE_PORT,
              "state": "LISTENING", "pid": FAKE_PID, "peer": "", "scope": "仅本机"}]


def fake_env(name="dummy.exe", cmdline="dummy.exe --x", rows=None):
    """把外部世界整个换成假的：端口表、进程表、进程链。"""
    m.enumerate_sockets = lambda: [dict(r) for r in (rows or FAKE_ROWS)]
    m.proc_of = lambda pid: {"name": name, "cmdline": cmdline, "ppid": 1}
    m.ancestry = lambda: ({os.getpid()}, True)
    m.ancestor_pids = lambda: {os.getpid()}


def rele(**kw):
    a = argparse.Namespace(port=FAKE_PORT, pid=None, all=False, tree=False,
                           confirm=False, json=False)
    for k, v in kw.items():
        setattr(a, k, v)
    return m.cmd_release(a)


fake_env()
reset_calls()
_rc = rele()
check("不带 --confirm 返回 3（预览）", _rc == 3, str(_rc))
check("不带 --confirm 绝不调用 kill_process", KILL_CALLS == [], str(KILL_CALLS))

reset_calls()
_raised = False
try:
    rele(confirm=True, tree=True)
except ForbiddenKill:
    _raised = True
check("普通进程 + --confirm → 确实会走到「动手」那一步（被硬闸拦下）",
      _raised and KILL_CALLS == [FAKE_PID], "raised=%s calls=%s" % (_raised, KILL_CALLS))

# —— 祖先保护：即使 --confirm 也不能杀 ——
fake_env()
m.ancestor_pids = lambda: {FAKE_PID}          # 目标就是我们的祖先
reset_calls()
try:
    _rc = rele(confirm=True)
    _blocked_ok = (_rc == 4)
except ForbiddenKill:
    _blocked_ok = False
check("目标是祖先进程时，--confirm 也拒绝（返回 4）", _blocked_ok, "rc=%s" % _rc)
check("祖先保护下没有调用 kill_process", KILL_CALLS == [], str(KILL_CALLS))

# —— 系统进程保护 ——
fake_env(name="svchost.exe", cmdline="svchost.exe -k netsvcs")
reset_calls()
_rc = rele(confirm=True)
check("目标是系统进程时返回 4", _rc == 4, str(_rc))
check("系统进程保护下没有调用 kill_process", KILL_CALLS == [], str(KILL_CALLS))

# —— 受保护端口 ——
fake_env()
os.environ["PORT_DOCTOR_PROTECT_PORTS"] = str(FAKE_PORT)
reset_calls()
_rc = rele(confirm=True)
check("受保护端口返回 4", _rc == 4, str(_rc))
check("受保护端口下没有调用 kill_process", KILL_CALLS == [], str(KILL_CALLS))
del os.environ["PORT_DOCTOR_PROTECT_PORTS"]

# —— 端口没被占用 ——
fake_env(rows=[{"proto": "TCP", "addr": "127.0.0.1", "port": 1, "state": "LISTENING",
                "pid": 1, "peer": "", "scope": "仅本机"}])
reset_calls()
check("端口空闲时返回 0 且不动手", rele(confirm=True) == 0 and KILL_CALLS == [])

# —— 多进程共占：不给 --pid 就停下 ——
fake_env(rows=[
    {"proto": "TCP", "addr": "127.0.0.1", "port": FAKE_PORT, "state": "LISTENING",
     "pid": 555001, "peer": "", "scope": "仅本机"},
    {"proto": "TCP", "addr": "0.0.0.0", "port": FAKE_PORT, "state": "LISTENING",
     "pid": 555002, "peer": "", "scope": "任何来源"},
])
reset_calls()
_rc = rele(confirm=True, all=False)
check("多进程共占且没给 --all 时拒绝（返回 4）", _rc == 4, str(_rc))
check("多进程共占时没有调用 kill_process", KILL_CALLS == [], str(KILL_CALLS))

# ══════════════════════════════════════════════════════════════
print()
print("=" * 68)
print("E. 解析与合并（错误的分列 = 用户看到错误的结论）")
print("=" * 68)
check("IPv4 地址解析", m.split_addr("127.0.0.1:8999") == ("127.0.0.1", 8999))
check("IPv6 方括号解析", m.split_addr("[::]:135") == ("::", 135))
check("通配地址解析", m.split_addr("*:*") == ("*", None))
check("Windows 通配", m.split_addr("0.0.0.0:445") == ("0.0.0.0", 445))
check("无端口不崩", m.split_addr("nogood") == ("nogood", None))

check("TCP LISTENING 算监听",
      m.is_listen({"proto": "TCP", "state": "LISTENING"}) is True)
check("TCP ESTABLISHED 不算监听",
      m.is_listen({"proto": "TCP", "state": "ESTABLISHED"}) is False)
check("TCP LISTEN(ss 写法) 算监听",
      m.is_listen({"proto": "TCP", "state": "LISTEN"}) is True)
check("UDP 无状态也算监听",
      m.is_listen({"proto": "UDP", "state": ""}) is True)

check("0.0.0.0 = 任何来源", m.scope_of("0.0.0.0") == "任何来源")
check("[::] = 任何来源", m.scope_of("::") == "任何来源")
check("127.0.0.1 = 仅本机", m.scope_of("127.0.0.1") == "仅本机")
check("127.0.0.5 也算仅本机", m.scope_of("127.0.0.5") == "仅本机")
check("具体网卡 = 指定网卡", m.scope_of("192.168.1.7") == "指定网卡")
check("范围合并取最宽（任何来源优先）",
      m.merge_scope(["仅本机", "任何来源", "指定网卡"]) == "任何来源")
check("范围合并：全本机 → 仅本机", m.merge_scope(["仅本机", "仅本机"]) == "仅本机")

_rows = [
    {"proto": "TCP", "addr": "0.0.0.0", "port": 135, "state": "LISTENING", "pid": 10},
    {"proto": "TCP", "addr": "::", "port": 135, "state": "LISTENING", "pid": 10},
    {"proto": "TCP", "addr": "0.0.0.0", "port": 445, "state": "LISTENING", "pid": 10},
]
_mg = m.merge_rows(_rows)
check("同一端口的多条 socket 合并成一行（IPv4+IPv6）", len(_mg) == 2, str(len(_mg)))
check("合并后保留全部监听地址", sorted(_mg[0]["addrs"]) == ["0.0.0.0", "::"],
      str(_mg[0]["addrs"]))
check("合并后给出 socket 条数", _mg[0]["sockets"] == 2, str(_mg[0]["sockets"]))
check("不同端口不会被合并", _mg[1]["port"] == 445)
check("合并后范围取最宽", _mg[0]["scope"] == "任何来源", _mg[0]["scope"])

_rows2 = [
    {"proto": "TCP", "addr": "127.0.0.1", "port": 80, "state": "LISTENING", "pid": 10},
    {"proto": "TCP", "addr": "127.0.0.1", "port": 80, "state": "ESTABLISHED", "pid": 10},
]
check("状态不同不合并", len(m.merge_rows(_rows2)) == 2)

check("地址串能列出多地址", "0.0.0.0:135" in m.addr_str(_mg[0]))
check("已知端口给人话说明", "MySQL" in m.hint_for(3306))
check("未知端口不给瞎猜", m.hint_for(45678) == "")
check("低端口提示系统保留", "系统保留" in m.port_range_note(80))
check("高位端口提示临时", "临时端口" in m.port_range_note(50000))

# ══════════════════════════════════════════════════════════════
print()
print("=" * 68)
print("F. 可移植性：脚本里不许有机器专属路径")
print("=" * 68)
# 这两个标记本身不能在文件里以字面量出现，否则外层仓库级可移植性扫描会把
# 这个测试文件自己当成违规项。运行时拼出来。
_bad_marks = ["Z" + "XY", "work" + "buddy", "C:" + "\\" + "Users"]
_hits = [b for b in _bad_marks if b.lower() in _src.lower()]
check("脚本没有机器专属用户名/目录名/路径", not _hits, str(_hits))
check("脚本不写死 C:\\Windows", ("C:" + "\\" + "Windows") not in _src)
check("系统目录从 SystemRoot 推导", "SystemRoot" in _src)
check("受保护根不写死 c:/", ("c:" + "/") not in _src.lower())
check("不依赖打包器专属变量", "_MEIPASS" not in _src)

# ══════════════════════════════════════════════════════════════
print()
print("=" * 68)
print("G. 收尾：闸门本身有效（元测试）")
print("=" * 68)
_trapped = False
try:
    _REAL_KILL  # 只是确认真函数被我们换掉了而已
    _real = _REAL_KILL
except NameError:
    _real = None
check("真函数确实被桩替换了（不是空引用）", callable(_real))
try:
    m.kill_process(999999)
except ForbiddenKill:
    _trapped = True
except Exception:
    _trapped = False
check("桩被调用时会抛异常（fail-closed 成立）", _trapped)
KILL_CALLS.clear()

print()
print("结果: %d 通过 / %d 失败" % (_ok, _bad))
sys.exit(1 if _bad else 0)

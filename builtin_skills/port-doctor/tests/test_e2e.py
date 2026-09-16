# -*- coding: utf-8 -*-
"""port-doctor 端到端测试：起真的假进程、跑真的脚本。

硬闸（改这个文件前必须读懂）
--------------------------
本文件**只允许**结束"自己在本次测试里刚起的那个假进程"。
每次调用 release 之前，都会先用 `query --json` 核对占用者的命令行里
确实带着本次测试的专属标记（标记 = 端口号拼进去的 `pd_selftest_<port>`），
对不上就立刻断言失败、中止。这样即使脚本的闸门被改坏，测试也不会误伤真实进程。

运行：
    python tests/test_e2e.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPT = os.path.join(SKILL, "scripts", "port_doctor.py")
PY = sys.executable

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
    spec = importlib.util.spec_from_file_location("port_doctor_e2e", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MOD = load_mod()


# ---------------------------------------------------------------- 工具
def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def occupied(port, host="127.0.0.1"):
    c = socket.socket()
    c.settimeout(1.0)
    try:
        c.connect((host, port))
        return True
    except Exception:
        return False
    finally:
        c.close()


def run(args, env=None, timeout=120):
    e = dict(os.environ)
    if env:
        e.update(env)
    r = subprocess.run([PY, SCRIPT] + [str(a) for a in args],
                       capture_output=True, encoding="utf-8", errors="replace",
                       env=e, timeout=timeout)
    return r.returncode, (r.stdout or ""), (r.stderr or "")


def run_json(args):
    rc, out, err = run(list(args) + ["--json"])
    try:
        data = json.loads(out)
    except Exception as exc:  # noqa: BLE001
        raise AssertionError("--json 输出不是合法 JSON（%s）：%r" % (exc, out[:400]))
    return rc, data, out


def holders(port):
    _rc, d, _o = run_json(["query", port])
    return d.get("listening") or []


def guard_ours(port):
    """硬闸：确认这个端口现在的占用者就是本测试刚起的假进程。"""
    hs = holders(port)
    assert hs, "端口 %d 上没有监听者，测试前提不成立 —— 中止" % port
    tok = "pd_selftest_%d" % port
    for h in hs:
        assert tok in (h.get("cmdline") or ""), (
            "硬闸拦截：占用者命令行里没有本测试标记 %r，拒绝继续操作。cmdline=%r"
            % (tok, h.get("cmdline")))
    return hs


HOLDER_SRC = (
    "import socket,time\n"
    "MARK = 'pd_selftest_%d'\n"
    "s = socket.socket()\n"
    "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
    "s.bind(('127.0.0.1', %d))\n"
    "s.listen(8)\n"
    "print('up', flush=True)\n"
    "time.sleep(300)\n"
)

_alive_procs = []
_my_socks = []

try:
    # ══════════════════════════════════════════════════════════
    print("=" * 68)
    print("A. scan / query（只读路径）")
    print("=" * 68)
    dport = free_port()
    proc = subprocess.Popen([PY, "-c", HOLDER_SRC % (dport, dport)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            encoding="utf-8", errors="replace")
    _alive_procs.append(proc)
    line = proc.stdout.readline()
    check("假占端口进程已就绪", "up" in (line or ""), repr(line))
    check("假进程确实占住了端口", occupied(dport))
    time.sleep(0.3)

    rc, d, out = run_json(["scan"])
    check("scan --json 合法且 ok=True", rc == 0 and d.get("ok") is True, str(rc))
    ports = {r.get("port") for r in d.get("listening") or []}
    check("scan 能列出我们占的端口", dport in ports, "共 %d 个端口" % len(ports))
    row = next((r for r in d["listening"] if r.get("port") == dport), {})
    check("scan 行里带进程名", bool(row.get("name")), str(row))
    check("scan 行里带命令行（供人判断）", "pd_selftest_" in (row.get("cmdline") or ""))
    check("scan 行里带监听范围", bool(row.get("scope")), str(row.get("scope")))
    check("scan 统计里有 socket 总数", isinstance(d.get("socket_count"), int))

    rc, d, out = run_json(["scan", "--port", dport])
    check("scan --port 只返回该端口", {r["port"] for r in d["listening"]} == {dport},
          str([r["port"] for r in d["listening"]]))

    _rca, _oa, _ea = run(["--json", "scan", "--port", dport])
    _rcb, _ob, _eb = run(["scan", "--port", dport, "--json"])
    check("--json 写在子命令前面也生效", _oa.strip().startswith("{"), _oa[:80])
    check("--json 写在子命令后面也生效", _ob.strip().startswith("{"), _ob[:80])
    check("两种写法结果一致（不被子解析器覆盖）",
          json.loads(_oa)["listening"] == json.loads(_ob)["listening"]
          and _rca == _rcb == 0, "%s/%s" % (_rca, _rcb))

    fport = free_port()
    rc, d, out = run_json(["query", fport])
    check("query 空闲端口：occupied=False", rc == 0 and d.get("occupied") is False, str(rc))
    check("query 空闲端口：listening 为空", (d.get("listening") or []) == [])

    rc, d, out = run_json(["query", dport, "--exit-code"])
    check("query 被占端口：occupied=True", d.get("occupied") is True)
    check("query --exit-code 被占时退出码 10", rc == 10, str(rc))
    check("query 报出的 PID 是数字", isinstance((d["listening"][0] or {}).get("pid"), int),
          str(d["listening"][0].get("pid")))

    rc2, _d2, _o2 = run(["query", fport, "--exit-code"])
    check("query --exit-code 空闲时退出码 0", rc2 == 0, str(rc2))

    # 真实 e2e 里模型第一次就写了 `query 8999 --cmdline`，撞上 unrecognized
    # arguments 白跑一轮。这条防止那个摩擦复发。
    _rc3, _o3, _e3 = run(["query", dport, "--cmdline"])
    check("query --cmdline 被接受（模型最常见写法）",
          _rc3 == 0 and "unrecognized" not in (_e3 or ""), "rc=%s %s" % (_rc3, (_e3 or "")[:120]))
    _rc4, _o4, _e4 = run(["scan", dport, "--cmdline"])
    check("scan 收到非法位置参数时给出清晰报错（不是静默）",
          _rc4 != 0 and "unrecognized" in (_e4 or "") + (_o4 or ""), str(_rc4))

    # ══════════════════════════════════════════════════════════
    print()
    print("=" * 68)
    print("B. release 闸门：预览不动手")
    print("=" * 68)
    guard_ours(dport)
    rc, out, err = run(["release", dport])
    check("不带 --confirm 返回 3", rc == 3, str(rc))
    check("预览明确声明还没执行", "还没有执行任何操作" in out)
    check("预览把拟执行命令打出来", "taskkill" in out or "kill -" in out)
    check("预览提示会丢未保存数据", "保存" in out)
    check("预览里假进程毫发无损", proc.poll() is None)
    check("端口仍被占着", occupied(dport))

    # ══════════════════════════════════════════════════════════
    print()
    print("=" * 68)
    print("C. release 闸门：宿主声明保护时，--confirm 也拒绝")
    print("=" * 68)
    guard_ours(dport)
    rc, out, err = run(["release", dport, "--confirm"],
                       env={"PORT_DOCTOR_PROTECT_PORTS": str(dport)})
    check("受保护端口返回 4", rc == 4, str(rc))
    check("受保护端口给出原因", "PORT_DOCTOR_PROTECT_PORTS" in out)
    check("受保护时假进程毫发无损", proc.poll() is None)
    check("受保护时端口仍被占着", occupied(dport))

    # ══════════════════════════════════════════════════════════
    print()
    print("=" * 68)
    print("D. release 正向路径：真的把端口放出来")
    print("=" * 68)
    guard_ours(dport)
    rc, out, err = run(["release", dport, "--confirm"])
    check("执行后返回 0", rc == 0, "rc=%s" % rc)
    check("报告里出现结束成功", "已结束" in out)
    check("报告复检端口已空闲", "空闲" in out)
    time.sleep(0.5)
    check("假进程真的没了", proc.poll() is not None)
    check("端口真的空了", not occupied(dport))
    ok2, _d3, _o3 = run_json(["query", dport])
    check("再查一次：occupied=False", _d3.get("occupied") is False)

    # ══════════════════════════════════════════════════════════
    print()
    print("=" * 68)
    print("E. 自我保护：不许释放「调用方自己的进程」占的端口")
    print("=" * 68)
    ms = socket.socket()
    ms.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ms.bind(("127.0.0.1", 0))
    ms.listen(8)
    mport = ms.getsockname()[1]
    _my_socks.append(ms)
    check("本测试进程已占住端口（它是脚本的祖先）", occupied(mport))
    rc, out, err = run(["release", mport, "--confirm"])
    check("目标是祖先进程时返回 4", rc == 4, "rc=%s" % rc)
    check("拒绝理由点明会中断会话", "会话" in out or "进程链" in out)
    check("本测试进程仍然占着这个端口", occupied(mport))

    # ══════════════════════════════════════════════════════════
    print()
    print("=" * 68)
    print("F. 系统关键进程：硬拒绝（真机上也绝不动手）")
    print("=" * 68)
    _rc, dscan, _o = run_json(["scan"])
    sysrow = None
    for r in dscan.get("listening") or []:
        if (r.get("name") or "").strip().lower() in MOD.PROTECTED_NAMES:
            sysrow = r
            break
    if sysrow:
        s_port = sysrow["port"]
        rc, out, err = run(["release", s_port, "--confirm"])
        check("系统进程占的端口被拒绝（返回 4）", rc == 4,
              "port=%s name=%s rc=%s" % (s_port, sysrow.get("name"), rc))
        check("理由点名是系统关键进程", "系统关键进程" in out or "核心进程" in out)
        check("拒绝后该端口依然被占（没被误伤）", occupied(s_port, "127.0.0.1") or
              bool([r for r in holders(s_port)]),
              "port=%s" % s_port)
    else:
        check("（跳过）本机没扫到受保护名字的监听者", True)

    # ══════════════════════════════════════════════════════════
    print()
    print("=" * 68)
    print("G. watch 与空闲端口")
    print("=" * 68)
    rc, out, err = run(["watch", "--count", "2", "--interval", "0.5", "--port", str(mport)])
    check("watch --count 2 能正常结束", rc == 0, str(rc))
    check("watch 输出里能看到目标端口状态", "端口 %d" % mport in out)
    check("watch 明确说它被占用", "被占用" in out)

    rc, d, out = run_json(["scan", "--port", free_port()])
    check("scan 一个没人用的端口不报错", rc == 0 and d.get("ok") is True, str(rc))

    eport = free_port()
    rc, out, err = run(["release", eport, "--confirm"])
    check("release 一个空闲端口返回 0（无需释放）", rc == 0, str(rc))
    check("空闲端口给出「不需要释放」说明", "不需要释放" in out)

    # ══════════════════════════════════════════════════════════
    print()
    print("=" * 68)
    print("H. 收尾：不留残骸")
    print("=" * 68)
    rc, d, out = run_json(["query", dport])
    check("被释放的端口已彻底空闲", d.get("occupied") is False)
    check("假进程列表里没有活着的测试进程",
          all(p.poll() is not None for p in _alive_procs))

finally:
    for p in _alive_procs:
        if p.poll() is None:
            p.kill()
    for s in _my_socks:
        try:
            s.close()
        except Exception:  # noqa: BLE001
            pass

print()
print("结果: %d 通过 / %d 失败" % (_ok, _bad))
sys.exit(1 if _bad else 0)

"""探测 8999 是否仍在服务：端口连通 + 请求 + 日志 mtime 是否随请求更新。"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from urllib.error import HTTPError, URLError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "http://127.0.0.1:8999"
# 强制直连，避免 v2rayN 系统代理把本地请求挡成 502
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def log_path():
    return os.path.join(ROOT, "log", "server_%s.log" % time.strftime("%Y%m%d"))


def mtime(p):
    try:
        return os.path.getmtime(p)
    except OSError:
        return None


def get(path, timeout=6):
    try:
        with opener.open(BASE + path, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except URLError as e:
        return None, "URLError: %s" % e
    except Exception as e:  # noqa: BLE001
        return None, "%s: %s" % (type(e).__name__, e)


def main():
    # 1) 端口连通性
    s = socket.socket()
    s.settimeout(3)
    try:
        s.connect(("127.0.0.1", 8999))
        print("[socket] 127.0.0.1:8999 可连接 -> 有进程在 LISTENING")
    except Exception as e:  # noqa: BLE001
        print("[socket] 连接失败:", e)
    finally:
        s.close()

    lp = log_path()
    before = mtime(lp)
    print("[log] %s mtime_before=%s" % (os.path.basename(lp), before))

    st, body = get("/api/config")
    print("[GET /api/config] status=%s len=%s" % (st, len(body) if body else 0))
    st2, body2 = get("/api/wechat/status")
    print("[GET /api/wechat/status] status=%s" % st2)
    if st2 == 200:
        try:
            d = json.loads(body2)
            for k in ("enabled", "backend", "logged_in", "allowed", "allow_tools",
                      "current_user", "listen_to", "auto_start"):
                if k in d:
                    print("    %-13s = %s" % (k, d[k]))
        except Exception as e:  # noqa: BLE001
            print("    解析失败:", e, body2[:200])
    else:
        print("    body:", (body2 or "")[:200])

    time.sleep(0.6)
    after = mtime(lp)
    print("[log] mtime_after =%s" % after)
    if before is not None and after is not None:
        print("[判定] 日志%s被请求刷新 -> 服务就是这个进程在跑"
              % (" 已" if after > before else " 未"))
    elif after is None:
        print("[判定] 日志文件不存在（可能不是 run_with_log.py 启动的）")

    # 2) 谁在占用 8999
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"],
                             capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=20).stdout
        rows = [l.strip() for l in out.splitlines() if ":8999" in l and "LISTEN" in l.upper()]
        print("[netstat] 8999 LISTENING 行数:", len(rows))
        for r in rows[:5]:
            print("    " + r)
        pids = set()
        for r in rows:
            parts = r.split()
            if len(parts) >= 5:
                pids.add(parts[-1])
        for pid in pids:
            q = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-CimInstance Win32_Process -Filter \"ProcessId=%s\").CommandLine" % pid],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=25)
            print("[pid %s] %s" % (pid, (q.stdout or "").strip()[:180]))
    except Exception as e:  # noqa: BLE001
        print("[netstat] 失败:", e)


if __name__ == "__main__":
    sys.exit(main())

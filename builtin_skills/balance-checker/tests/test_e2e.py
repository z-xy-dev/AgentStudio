# -*- coding: utf-8 -*-
"""balance_checker 端到端测试：起一个本地假服务商，真跑脚本子进程。

不起任何外部连接：假服务商是本机 127.0.0.1 上的 http.server，
子进程环境里清掉代理变量，保证请求一定直达本地假服务。
"""
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(HERE)
ROOT = os.path.dirname(os.path.dirname(SKILL_DIR))
SCRIPT = os.path.join(SKILL_DIR, "scripts", "balance_checker.py")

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


# ── 本地假服务商 ──────────────────────────────────────────────────
class _FakeProvider(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if "/broken-moonshot" in self.path:
            body = json.dumps({"error": "internal boom"}).encode("utf-8")
            code = 500
        elif self.path.endswith("/users/me/balance") and "/moonshot" in self.path:
            body = json.dumps({"data": {"available_balance": "27.76"}}).encode("utf-8")
            code = 200
        else:
            body = b"{}"
            code = 404
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):   # 静音访问日志
        pass


_srv = http.server.HTTPServer(("127.0.0.1", 0), _FakeProvider)
_port = _srv.server_address[1]
_th = threading.Thread(target=_srv.serve_forever, daemon=True)
_th.start()
check("本地假服务商已启动（127.0.0.1:%d）" % _port, _port > 0)


def _clean_env():
    """子进程环境：清掉代理变量，127.0.0.1 必须直达。"""
    env = dict(os.environ)
    for k in list(env):
        if k.lower() in ("http_proxy", "https_proxy", "all_proxy"):
            env.pop(k, None)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    return env


TMP = tempfile.mkdtemp(prefix="bc_e2e_")
CFG = os.path.join(TMP, "config.json")
KEY1 = "sk-E2EKEY-AAAA1111"
KEY2 = "sk-E2EKEY-BBBB2222"
with open(CFG, "w", encoding="utf-8") as f:
    json.dump({"models": [
        {"id": "kimi-ok", "label": "Kimi E2E", "enabled": True, "api_key": KEY1,
         "base_url": "http://127.0.0.1:%d/moonshot" % _port},
        {"id": "kimi-bad", "label": "Kimi Broken", "enabled": True, "api_key": KEY2,
         "base_url": "http://127.0.0.1:%d/broken-moonshot" % _port,
         "console_url": "https://example.com/broken"},
        {"id": "qwen", "label": "Qwen E2E", "enabled": True,
         "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
         "console_url": "https://example.com/qw"},
        {"id": "ghost", "label": "GH", "enabled": False, "api_key": KEY1,
         "base_url": "http://127.0.0.1:%d/moonshot" % _port},
    ]}, f, ensure_ascii=False)


def _run(args, cwd=None):
    p = subprocess.run([sys.executable, SCRIPT] + args, cwd=cwd or TMP,
                       capture_output=True, encoding="utf-8", errors="replace",
                       timeout=60, env=_clean_env())
    return p.returncode, (p.stdout or ""), (p.stderr or "")


# ── JSON 模式 ────────────────────────────────────────────────────
rc, out, err = _run(["--config", CFG, "--json"])
check("JSON 模式退出码 0（个别失败也算 0，原因在报告里）", rc == 0,
      "rc=%s err=%s" % (rc, err[:200]))
try:
    j = json.loads(out)
    parsed = True
except Exception as e:
    parsed = False
    j = {}
    print("    (解析失败: %s; 输出前 300 字: %s)" % (e, out[:300]))
check("stdout 是合法 JSON 且 ok=True", parsed and j.get("ok") is True)
ids = [m.get("id") for m in (j.get("models") or [])]
check("禁用模型不出现，其余三个都在",
      ids == ["kimi-ok", "kimi-bad", "qwen"], str(ids))
_by = {m.get("id"): m for m in (j.get("models") or [])}
_km = _by.get("kimi-ok", {})
check("kimi-ok 查到 $27.76（USD）", _km.get("ok") is True
      and _km.get("balance") == 27.76 and _km.get("currency") == "USD", str(_km))
_bd = _by.get("kimi-bad", {})
check("500 报 HTTP 500，不会被解析成 0 余额", _bd.get("ok") is False
      and _bd.get("error") == "HTTP 500", str(_bd))
_qw = _by.get("qwen", {})
check("qwen 无余额接口 -> supported=False 且带控制台链接",
      _qw.get("supported") is False and _qw.get("console_url"), str(_qw))
check("汇总：1 成功 / 1 失败 / 1 无接口 / 0 低余额",
      j.get("summary") == {"total": 3, "supported": 1, "ok": 1, "low": 0,
                           "failed": 1, "unsupported": 1}, str(j.get("summary")))
check("输出不含任何密钥", KEY1 not in out and KEY2 not in out)
check("行里不带原始响应（raw 已剥掉）",
      all("raw" not in m for m in (j.get("models") or [])))

# ── 人话模式 ─────────────────────────────────────────────────────
rc, out, err = _run(["--config", CFG])
check("人话模式退出码 0", rc == 0, "rc=%s err=%s" % (rc, err[:200]))
check("人话模式含余额/失败原因/无接口/小结",
      ("$27.76" in out and "查询失败" in out and "HTTP 500" in out
       and "无余额 API" in out and "小结" in out), out[:300])
check("人话模式也不含密钥", KEY1 not in out and KEY2 not in out)

# ── 过滤与错误路径 ───────────────────────────────────────────────
rc, out, err = _run(["--config", CFG, "--model", "kimi-ok", "--json"])
try:
    j2 = json.loads(out)
except Exception:
    j2 = {}
check("--model 只查一个", rc == 0 and
      [m.get("id") for m in (j2.get("models") or [])] == ["kimi-ok"],
      "rc=%s out=%s" % (rc, out[:200]))

rc, out, err = _run(["--config", CFG, "--model", "nope"])
check("--model 没匹配 -> 退出码 1 且列出可选", rc == 1 and "nope" in (out + err)
      and "kimi-ok" in (out + err), (out + err)[:200])

rc, out, err = _run(["--config", os.path.join(TMP, "nope.json")])
check("配置不存在 -> 退出码 1 且说明原因", rc == 1 and "找不到" in (out + err),
      (out + err)[:200])

# cwd 与脚本位置无关（在临时目录里跑，上面所有 _run 已是 cwd=TMP）
rc, out, err = _run(["--config", CFG, "--json"], cwd=os.path.dirname(TMP))
check("换工作目录也不影响（--json 仍可解析）", rc == 0 and out.strip().startswith("{"),
      "rc=%s" % rc)

_srv.shutdown()
print()
print("结果: %d 通过 / %d 失败" % (_ok, _bad))
sys.exit(1 if _bad else 0)

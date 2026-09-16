# -*- coding: utf-8 -*-
"""验证：编辑器 FIM 补全（fill-in-the-middle，对标 Cursor Tab 的中段填空）。

1. _fim_url 推导（DeepSeek 剥 /v1 拼 /beta/completions；其它拼 /completions）
2. _fim_wanted 开关（auto=仅 DeepSeek / on / off）
3. 端到端（本地假服务商）：带 suffix 走 FIM、返回 choices[0].text、payload 带 suffix
4. FIM 失败（HTTP 404）→ 静默回退 chat 路径
5. 不带 suffix → 走原 chat 路径，FIM 不被调用
6. 前文回吐剥离 + 两行截断
"""
import sys, os, json, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.dont_write_bytecode = True   # 不往仓库里写 .pyc（内嵌机器路径，可移植性扫描会误报）

import server  # noqa: E402

ok = []
bad = []

def chk(name, cond, extra=""):
    (ok if cond else bad).append(name + (" | " + extra if extra else ""))

# ---------- 本地假服务商 ----------
STATE = {"fim_status": 200, "fim_calls": 0, "chat_calls": 0, "last_fim_payload": None}

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, status=200):
        b = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        ln = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(ln) or b"{}") if ln else {}
        # 注意顺序：必须先判 /chat/completions，否则 endswith("/completions")
        # 会把 chat 请求也吃进 FIM 分支（第一版测试就栽在这）
        if self.path.endswith("/chat/completions"):
            STATE["chat_calls"] += 1
            self._json({"choices": [{"message": {"content": "CHAT-FALLBACK"}}]})
        elif self.path.endswith("/completions"):
            STATE["fim_calls"] += 1
            STATE["last_fim_payload"] = body
            if STATE["fim_status"] != 200:
                self._json({"error": "no"}, status=STATE["fim_status"])
                return
            text = body.get("prompt", "")[-8:] + "FIMMED"   # 前文回吐 8 字符，测剥离
            self._json({"choices": [{"text": text}]})
        else:
            self._json({"error": "nf"}, status=404)

srv = HTTPServer(("127.0.0.1", 0), Handler)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
LOCAL = "http://127.0.0.1:%d/v1" % PORT

try:
    # ---- 1. URL 推导 ----
    chk("deepseek 带 /v1 剥掉拼 beta",
        server._fim_url("https://api.deepseek.com/v1") == "https://api.deepseek.com/beta/completions",
        server._fim_url("https://api.deepseek.com/v1"))
    chk("deepseek 不带 /v1",
        server._fim_url("https://api.deepseek.com") == "https://api.deepseek.com/beta/completions")
    chk("其它 provider 拼通用 /completions",
        server._fim_url(LOCAL) == LOCAL + "/completions")

    # ---- 2. 开关 ----
    with mock.patch.object(server, "config", {"tab_complete": {"fim": "auto"}}):
        chk("auto + deepseek → FIM", server._fim_wanted({"base_url": "https://api.deepseek.com/v1"}))
        chk("auto + 其它 → 不 FIM", not server._fim_wanted({"base_url": LOCAL}))
    with mock.patch.object(server, "config", {"tab_complete": {"fim": "on"}}):
        chk("on → 任意 provider 都 FIM", server._fim_wanted({"base_url": LOCAL}))
    with mock.patch.object(server, "config", {"tab_complete": {"fim": "off"}}):
        chk("off → 深度求索也不 FIM", not server._fim_wanted({"base_url": "https://api.deepseek.com/v1"}))

    FAKE_CFG = {
        "tab_complete": {"enabled": True, "fim": "on"},
        "helper": {"base_url": LOCAL, "api_key": "fake-key-0001", "model": "test-fim"},
        "main": {"base_url": LOCAL, "api_key": "fake-key-0001", "model": "test-fim"},
    }

    def post(payload):
        with mock.patch.object(server, "config", FAKE_CFG):
            with server.app.test_client() as cli:
                return cli.post("/api/complete", json=payload)

    # ---- 3. 带 suffix → FIM ----
    STATE.update({"fim_calls": 0, "chat_calls": 0, "fim_status": 200})
    r = post({"text": "def add(a, b):\n    re", "suffix": "\n\nprint(add(1, 2))"})
    d = r.get_json()
    chk("FIM 返回 200", r.status_code == 200)
    chk("FIM 命中（via=fim）", d.get("via") == "fim", json.dumps(d, ensure_ascii=False))
    chk("FIM 结果剥离回吐后只剩 FIMMED", d.get("completion") == "FIMMED",
        repr(d.get("completion")))
    chk("FIM 请求确实发出且带 suffix",
        STATE["fim_calls"] == 1 and STATE["last_fim_payload"].get("suffix") == "\n\nprint(add(1, 2))",
        json.dumps(STATE["last_fim_payload"], ensure_ascii=False)[:200])
    chk("chat 路径未被调用", STATE["chat_calls"] == 0)
    chk("FIM payload prompt 是前文尾部",
        STATE["last_fim_payload"]["prompt"].endswith("    re"))

    # ---- 4. FIM 失败 → 回退 chat ----
    STATE.update({"fim_calls": 0, "chat_calls": 0, "fim_status": 404})
    d2 = post({"text": "def add(a, b):\n    re", "suffix": "x"}).get_json()
    chk("FIM 404 时回退 chat 路径", d2.get("completion") == "CHAT-FALLBACK", json.dumps(d2, ensure_ascii=False))
    chk("回退时 FIM 与 chat 各调用一次", STATE["fim_calls"] == 1 and STATE["chat_calls"] == 1)

    # ---- 5. 不带 suffix → 原 chat 路径 ----
    STATE.update({"fim_calls": 0, "chat_calls": 0, "fim_status": 200})
    d3 = post({"text": "帮我写一个排序函数，要求"}).get_json()
    chk("无 suffix 走 chat（行为与旧版一致）", d3.get("completion") == "CHAT-FALLBACK")
    chk("无 suffix 不触发 FIM", STATE["fim_calls"] == 0 and STATE["chat_calls"] == 1)

    # ---- 6. 多行截断：ghost 最多两行 ----
    class EchoHandler(Handler):
        def do_POST(self):
            ln = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(ln) or b"{}") if ln else {}
            if self.path.endswith("/completions"):
                self._json({"choices": [{"text": "line1\nline2\nline3\nline4"}]})
            else:
                self._json({"choices": [{"message": {"content": ""}}]})
    srv2 = HTTPServer(("127.0.0.1", 0), EchoHandler)
    threading.Thread(target=srv2.serve_forever, daemon=True).start()
    LOCAL2 = "http://127.0.0.1:%d/v1" % srv2.server_address[1]
    cfg2 = dict(FAKE_CFG)
    cfg2["helper"] = {"base_url": LOCAL2, "api_key": "k", "model": "m"}
    cfg2["main"] = {"base_url": LOCAL2, "api_key": "k", "model": "m"}
    with mock.patch.object(server, "config", cfg2):
        with server.app.test_client() as cli:
            d4 = cli.post("/api/complete", json={"text": "aaaa bbbb cccc dd", "suffix": "z"}).get_json()
    chk("FIM 多行截到两行（与 ghost 所见即所得一致）",
        d4.get("completion") == "line1\nline2", repr(d4.get("completion")))

    # ---- 7. 关闭开关 ----
    with mock.patch.object(server, "config",
                           {"tab_complete": {"enabled": False}, "helper": FAKE_CFG["helper"]}):
        with server.app.test_client() as cli:
            d5 = cli.post("/api/complete", json={"text": "aaaa bbbb cccc dd"}).get_json()
    chk("enabled=false 直接返回 disabled", d5.get("note") == "disabled")
finally:
    srv.shutdown()
    print("cleanup done")

print("PASS %d / FAIL %d" % (len(ok), len(bad)))
for b in bad:
    print("  FAIL:", b)
sys.exit(1 if bad else 0)

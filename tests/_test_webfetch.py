# -*- coding: utf-8 -*-
"""WebFetch + Jina Reader 兜底 —— 纯逻辑测试（用 mock 拦 requests，不发真实网络请求）。

覆盖：直连成功早返回、直连拿到 JS 壳/抛异常时回落 Jina、Jina 也失败不崩溃、非法 URL 直接报错。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS " + name)
    else:
        fail += 1
        print("  FAIL " + name + ((" -> " + str(extra)) if extra else ""))


from unittest.mock import patch
from agent.tools import _webfetch


class FakeResp:
    def __init__(self, status=200, text="", headers=None):
        self.status_code = status
        self.reason = "OK" if status == 200 else "ERR"
        self.headers = headers or {}
        self.text = text

    def json(self):
        return {}


def big_html():
    return "<html><body>" + ("<p>正文内容" * 60) + "</p></body></html>"


def js_shell_html():
    return '<html><body><div id="root"></div><script>app.start()</script></body></html>'


def jina_text():
    return "Jina 抓到的正文 " * 50  # > 200 字


print("== 1. 直连成功直接返回，不触发 Jina ==")
with patch("requests.get") as g:
    g.return_value = FakeResp(200, big_html(), {"Content-Type": "text/html"})
    out = _webfetch("https://example.com")
    check("返回直连抓取结果", "已抓取" in out and "Jina Reader" not in out, out[:80])
    check("直连成功不调 Jina（只调了 1 次 requests.get）", g.call_count == 1, g.call_count)

print("== 2. 直连拿到 JS 壳 → 走 Jina 兜底 ==")
calls = {"n": 0}


def side_effect(url, **kw):
    calls["n"] += 1
    if "r.jina.ai" in url:
        return FakeResp(200, jina_text())
    return FakeResp(200, js_shell_html(), {"Content-Type": "text/html"})


with patch("requests.get", side_effect=side_effect):
    out = _webfetch("https://spa.example.com")
    check("JS 壳回落到 Jina Reader", "已通过 Jina Reader 抓取" in out, out[:80])
    check("Jina 被调用（共 2 次请求）", calls["n"] == 2, calls["n"])

print("== 3. 直连抛异常 → 走 Jina 兜底 ==")


def side_effect2(url, **kw):
    if "r.jina.ai" in url:
        return FakeResp(200, jina_text())
    raise RuntimeError("connection reset")


with patch("requests.get", side_effect=side_effect2):
    out = _webfetch("https://err.example.com")
    check("直连异常回落到 Jina", "已通过 Jina Reader 抓取" in out, out[:80])

print("== 4. 直连失败且 Jina 也失败 → 返回错误不崩溃 ==")


def side_effect3(url, **kw):
    raise RuntimeError("network down")


with patch("requests.get", side_effect=side_effect3):
    out = _webfetch("https://both.example.com")
    check("两边都失败不抛异常，返回错误串", "抓取失败" in out, out[:80])

print("== 5. 非法 URL 直接报错 ==")
out = _webfetch("not-a-url")
check("非法 URL 直接报错", "无效的 URL" in out, out[:80])

print("\n结果: %d 通过 / %d 失败" % (ok, fail))
sys.exit(1 if fail else 0)

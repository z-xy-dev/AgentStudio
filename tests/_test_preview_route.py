# -*- coding: utf-8 -*-
"""预览通道选择回归测试（agent/preview_route.py）。

背景：内置浏览器是 CDP 推流（~25fps），看本地 dev server 明显卡；iframe 是
原生渲染（60fps）。所以规则是"本地优先 iframe，外站拒绝嵌入才兜底内置浏览器"。
判定规范要点（写错就会误判，务必覆盖）：
  * CSP frame-ancestors 存在时，浏览器**忽略** X-Frame-Options
  * Report-Only 的 CSP 不生效
  * X-Frame-Options: ALLOW-FROM 已被现代浏览器忽略 → 实际可嵌入
  * SAMEORIGIN / 'self' 对我们是拒绝（除非嵌的就是我们自己）
运行： <claudedesktop python> _test_preview_route.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agent.preview_route import (  # noqa: E402
    is_local_url, host_of, port_of, origin_of, csp_frame_ancestors,
    embeddable, decide_preview_mode, FALLBACK_TEXT,
)

pass_n = 0
fail_n = 0
lines = []


def ok(name, cond, extra=""):
    global pass_n, fail_n
    if cond:
        pass_n += 1
        lines.append("  [OK] " + name)
    else:
        fail_n += 1
        lines.append("  [FAIL] " + name + (("  -> " + str(extra)) if extra else ""))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


OUR = "http://127.0.0.1:8999"

# ==================== A. 本地判定 ====================
lines.append("\n[A] 本地地址判定（本地一律走 iframe 快通道）")
for u in ["http://localhost:3000", "http://localhost:3000/app",
          "http://127.0.0.1:8080", "https://127.0.0.1",
          "http://0.0.0.0:5173", "http://[::1]:3000", "http://::1",
          "http://my-app.local", "http://foo.localhost:8080",
          "http://192.168.1.20:8000", "http://10.0.0.5",
          "http://172.16.0.1", "http://172.31.255.254",
          "http://169.254.1.1", "http://host.docker.internal:3000",
          "localhost:3000"]:
    ok("A 本地 -> " + u, is_local_url(u))

for u in ["https://example.com", "http://172.32.0.1", "http://8.8.8.8",
          "https://www.baidu.com", "http://11.0.0.1", "", None]:
    ok("A 非本地 -> %s" % u, not is_local_url(u))

eq("A host_of 去端口", host_of("http://localhost:3000/x"), "localhost")
eq("A host_of 无协议", host_of("example.com:8080"), "example.com")
eq("A host_of 空串", host_of(""), "")
eq("A port_of 默认 80", port_of("http://a.com"), 80)
eq("A port_of https 默认 443", port_of("https://a.com"), 443)
eq("A port_of 显式端口", port_of("http://localhost:5173"), 5173)
eq("A origin_of 补默认端口", origin_of("https://example.com"), "https://example.com:443")
eq("A origin_of 带端口", origin_of("http://localhost:3000/a"), "http://localhost:3000")

# ==================== B. CSP frame-ancestors 解析 ====================
lines.append("\n[B] CSP frame-ancestors 解析")
eq("B1 取到指令", csp_frame_ancestors({"content-security-policy": "default-src 'self'; frame-ancestors 'none'"}),
   ["'none'"])
eq("B2 无该指令 -> None", csp_frame_ancestors({"content-security-policy": "default-src 'self'"}), None)
eq("B3 无 CSP 头 -> None", csp_frame_ancestors({}), None)
ok("B4 Report-Only 不生效",
   csp_frame_ancestors({"content-security-policy-report-only": "frame-ancestors 'none'"}) is None)
eq("B5 多策略逗号拼接仍解析",
   csp_frame_ancestors({"content-security-policy": "a 'self', frame-ancestors https://a.com https://b.com"}),
   ["https://a.com", "https://b.com"])

# ==================== C. X-Frame-Options ====================
lines.append("\n[C] X-Frame-Options（无 CSP 时生效）")
eq("C1 DENY -> 拒", embeddable({"x-frame-options": "DENY"}, OUR, "https://x.com")[0], False)
eq("C2 SAMEORIGIN 跨域 -> 拒",
   embeddable({"x-frame-options": "SAMEORIGIN"}, OUR, "https://x.com")[0], False)
eq("C3 SAMEORIGIN 但嵌自己 -> 允许",
   embeddable({"x-frame-options": "SAMEORIGIN"}, OUR, OUR)[0], True)
eq("C4 ALLOW-FROM（已废弃被忽略） -> 允许",
   embeddable({"x-frame-options": "ALLOW-FROM https://other.com"}, OUR, "https://x.com")[0], True)
eq("C5 没有任何限制头 -> 允许", embeddable({}, OUR, "https://x.com")[0], True)
eq("C6 大小写不敏感", embeddable({"X-Frame-Options": "deny"}, OUR, "https://x.com")[0], False)

# ==================== D. CSP 优先于 XFO ====================
lines.append("\n[D] CSP 存在时忽略 X-Frame-Options（关键规范点）")
h = {"content-security-policy": "frame-ancestors *", "x-frame-options": "DENY"}
eq("D1 CSP 允许 + XFO DENY -> 允许", embeddable(h, OUR, "https://x.com")[0], True)
h = {"content-security-policy": "frame-ancestors 'none'", "x-frame-options": "ALLOW-FROM https://a"}
eq("D2 CSP none + XFO 允许 -> 拒", embeddable(h, OUR, "https://x.com")[0], False)

lines.append("\n[E] CSP source 匹配")
eq("E1 * -> 允许", embeddable({"content-security-policy": "frame-ancestors *"}, OUR)[0], True)
eq("E2 'none' -> 拒", embeddable({"content-security-policy": "frame-ancestors 'none'"}, OUR)[0], False)
eq("E3 'self' 跨域 -> 拒",
   embeddable({"content-security-policy": "frame-ancestors 'self'"}, OUR, "https://x.com")[0], False)
eq("E4 'self' 嵌自己 -> 允许",
   embeddable({"content-security-policy": "frame-ancestors 'self'"}, OUR, OUR)[0], True)
eq("E5 显式列出我们的 origin -> 允许",
   embeddable({"content-security-policy": "frame-ancestors http://127.0.0.1:8999"}, OUR, "https://x.com")[0], True)
eq("E6 列出别的 origin -> 拒",
   embeddable({"content-security-policy": "frame-ancestors https://a.com"}, OUR, "https://x.com")[0], False)
eq("E7 端口不匹配 -> 拒",
   embeddable({"content-security-policy": "frame-ancestors http://127.0.0.1:8080"}, OUR, "https://x.com")[0], False)
eq("E8 协议不匹配 -> 拒",
   embeddable({"content-security-policy": "frame-ancestors https://127.0.0.1:8999"}, OUR, "https://x.com")[0], False)
eq("E9 通配符子域 -> 允许",
   embeddable({"content-security-policy": "frame-ancestors http://*.0.0.1:8999"}, OUR, "https://x.com")[0], True)
eq("E10 只给 scheme https: -> 拒（我们是 http）",
   embeddable({"content-security-policy": "frame-ancestors https:"}, OUR, "https://x.com")[0], False)
eq("E11 只给 scheme http: -> 允许",
   embeddable({"content-security-policy": "frame-ancestors http:"}, OUR, "https://x.com")[0], True)

# ==================== F. 综合决策 ====================
lines.append("\n[F] decide_preview_mode 综合决策")
eq("F1 本地 -> iframe", decide_preview_mode("http://localhost:3000")[0], "iframe")
eq("F2 本地原因 local", decide_preview_mode("http://localhost:3000")[1], "local")
eq("F3 外站无限制头 -> iframe",
   decide_preview_mode("https://example.com", {"server": "nginx"}, OUR)[0], "iframe")
eq("F4 外站 DENY -> browser",
   decide_preview_mode("https://a.com", {"x-frame-options": "DENY"}, OUR)[0], "browser")
eq("F5 外站 CSP none -> browser",
   decide_preview_mode("https://a.com", {"content-security-policy": "frame-ancestors 'none'"}, OUR)[0], "browser")
eq("F6 预检不可达 -> browser",
   decide_preview_mode("https://a.com", None, OUR, reachable=False)[0], "browser")
eq("F7 预检不可达原因", decide_preview_mode("https://a.com", None, OUR, reachable=False)[1], "unreachable")
eq("F8 本地即使不可达也走 iframe",
   decide_preview_mode("http://127.0.0.1:9", None, OUR, reachable=False)[0], "iframe")
eq("F9 无头信息 -> browser", decide_preview_mode("https://a.com", None, OUR)[0], "browser")
eq("F10 外站裸域名（无协议）", decide_preview_mode("example.com", {}, OUR)[0], "browser")

# ==================== G. 兜底文案完整 ====================
lines.append("\n[G] 兜底文案")
need = ["unreachable", "no-headers", "xfo-deny", "xfo-sameorigin",
        "csp-frame-ancestors-deny", "xfo-other"]
for r in need:
    ok("G 有文案: " + r, r in FALLBACK_TEXT and bool(FALLBACK_TEXT[r]))
modes = set()
for r in need:
    modes.add(r)
ok("G 文案均为中文非空", all(FALLBACK_TEXT[r] for r in need))

print("预览通道选择（本地优先 iframe / 兜底内置浏览器）—— 回归测试")
for l in lines:
    print(l)
print("\n结果: %d 通过 / %d 失败" % (pass_n, fail_n))
sys.exit(1 if fail_n else 0)

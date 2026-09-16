# -*- coding: utf-8 -*-
"""本地预览地址提取回归测试（agent/tools.py::_extract_preview_url）。

背景：dev server 启动输出带 ANSI 彩色/光标转义，旧的贪婪正则会把转义字节
一起吃进 URL，前端预览地址栏就"乱码"了。这里覆盖各种真实输出形态。
运行： <claudedesktop python> _test_preview_url.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agent.tools import _extract_preview_url, _strip_ansi  # noqa: E402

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

# ==================== A. ANSI 剥离 ====================
lines.append("\n[A] ANSI 转义剥离")
eq("A1 彩色输出（CSI 32m/0m）", _extract_preview_url("\x1b[32mhttp://localhost:3000/\x1b[0m"), "http://localhost:3000")
eq("A2 尾部光标控制（ESC[?25l）", _extract_preview_url("http://localhost:18157\x1b[?25l"), "http://localhost:18157")
eq("A3 OSC 标题序列", _extract_preview_url("\x1b]0;my title\x07http://localhost:4000/"), "http://localhost:4000")
ok("A4 _strip_ansi 普通文本不变", _strip_ansi("plain text") == "plain text")

# ==================== B. 查询串 / 片段 ====================
lines.append("\n[B] 查询串 / 片段剔除")
eq("B1 ?query 被去掉", _extract_preview_url("http://localhost:18157/?_zm=qwerty"), "http://localhost:18157")
eq("B2 #fragment 被去掉", _extract_preview_url("http://localhost:5173/#/home"), "http://localhost:5173")
eq("B3 纯 ? 结尾被去掉", _extract_preview_url("http://localhost:18157/?"), "http://localhost:18157")
eq("B4 查询串前有 ANSI", _extract_preview_url("\x1b[36mhttp://localhost:3000/?x=1\x1b[0m"), "http://localhost:3000")

# ==================== C. 主机形态 ====================
lines.append("\n[C] 主机 / 协议形态")
eq("C1 127.0.0.1", _extract_preview_url("http://127.0.0.1:8080/"), "http://127.0.0.1:8080")
eq("C2 https", _extract_preview_url("https://localhost:8443/"), "https://localhost:8443")
eq("C3 无端口", _extract_preview_url("http://localhost"), "http://localhost")
eq("C4 无端口带路径", _extract_preview_url("http://127.0.0.1/app"), "http://127.0.0.1/app")

# ==================== D. 尾部杂标点 ====================
lines.append("\n[D] 尾部标点清理")
eq("D1 圆括号包裹 (url).", _extract_preview_url("(http://localhost:3000)."), "http://localhost:3000")
eq("D2 逗号结尾", _extract_preview_url("http://localhost:3000,\x1b[0m"), "http://localhost:3000")
eq("D3 方括号结尾", _extract_preview_url("http://localhost:3000]"), "http://localhost:3000")
eq("D4 引号包裹", _extract_preview_url("'http://localhost:3000'"), "http://localhost:3000")

# ==================== E. 路径保留 ====================
lines.append("\n[E] 合法路径保留")
eq("E1 路径保留且去尾斜杠", _extract_preview_url("see http://localhost:3000/app/ for help"), "http://localhost:3000/app")
eq("E2 单层路径", _extract_preview_url("http://localhost:3000/docs"), "http://localhost:3000/docs")

# ==================== F. 真实启动行 & 反例 ====================
lines.append("\n[F] 真实场景与反例")
eq("F1 面试助手 Node 启动行",
   _extract_preview_url("\U0001F680 面试助手 AI 服务已启动: http://localhost:18157"),
   "http://localhost:18157")
eq("F2 Vite 彩色启动块",
   _extract_preview_url("  \x1b[32m\u279c\x1b[0m  \x1b[1mLocal\x1b[0m:   \x1b[36mhttp://localhost:5173/\x1b[0m"),
   "http://localhost:5173")
eq("F3 多个地址取第一个",
   _extract_preview_url("a http://localhost:3000 b http://localhost:4000"), "http://localhost:3000")
ok("F4 无地址 -> None", _extract_preview_url("nothing to see here") is None)
ok("F5 空串 -> None", _extract_preview_url("") is None)
ok("F6 None -> None", _extract_preview_url(None) is None)
ok("F7 外部域名不匹配 -> None", _extract_preview_url("https://example.com:443/") is None)

print("本地预览地址提取 —— 回归测试")
for l in lines:
    print(l)
print("\n结果: %d 通过 / %d 失败" % (pass_n, fail_n))
sys.exit(1 if fail_n else 0)

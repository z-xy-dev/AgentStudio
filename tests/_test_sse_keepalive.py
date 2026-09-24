# -*- coding: utf-8 -*-
"""SSE 心跳 keepalive 回归测试

背景（2026-09-25 主人反馈"任务没结束前端这边就结束了"）：
主循环卡在模型调用上（长时间无输出），SSE 连接因空闲太久被浏览器/
代理/网关断开，前端误以为任务已结束。修复：在 chat_stream 的 SSE
生成器里用 q.get(timeout=15)，超时则 yield `: keepalive\n\n`
（SSE comment，不触发前端 onmessage，但维持连接）。

运行：python tests/_test_sse_keepalive.py
"""
import io
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src = io.open(os.path.join(ROOT, "webapp", "routes_chat.py"), encoding="utf-8").read()

results = []


def ok(name, cond, msg=""):
    results.append((name, bool(cond), msg))


# 关键修复点：gen() 内部 q.get() 必须有 timeout，不能永久阻塞
ok("SSE 生成器 q.get() 带 timeout", re.search(r"q\.get\(\s*timeout\s*=\s*\d+", src) is not None)
ok("timeout 值合理（10~30 秒之间）", bool(re.search(r"q\.get\(\s*timeout\s*=\s*(\d+)\s*\)", src)
                                         and 10 <= int(re.search(r"q\.get\(\s*timeout\s*=\s*(\d+)\s*\)", src).group(1)) <= 30))

ok("捕获 queue.Empty（不抛异常地产生心跳）", "except queue.Empty" in src)
ok("yield keepalive comment 行", re.search(r'yield\s+":\s*keepalive\\n\\n"', src) is not None)
ok("心跳注释说明原因", "keepalive" in src and "连接" in src)

# 确保没有改坏 error 兜底和 stream_end 终止
ok("仍保留 stream_end 终止条件", "if ev.get(\"type\") == \"stream_end\"" in src)
ok("仍保留 error 兜底 yield", "yield f\"data: {error_payload}\\n\\n\"" in src)

print("SSE 心跳 keepalive —— 回归测试")
p = f = 0
for name, cond, msg in results:
    if cond:
        p += 1
        print("  PASS  %s" % name)
    else:
        f += 1
        print("  FAIL  %s%s" % (name, (" — " + msg) if msg else ""))
print("\n结果: %d 通过 / %d 失败" % (p, f))
sys.exit(1 if f else 0)

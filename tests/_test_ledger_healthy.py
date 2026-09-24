# -*- coding: utf-8 -*-
"""账实核对判据 _ledger_healthy 测试（2026-09-24 修复回归）。

背景：旧判据把"chunked_files < 指纹数"一律当意外残缺，但 Django 有 622 个
空 __init__.py（指纹了、天然无 chunk）→ 永久误判 → 每次重启后首次检索都
全量重建 + 全量重编码（26 分钟 + ~¥9.5，烧真钱）。修复 = 构建/加载时记录
no_content_files（预期无 chunk 文件数），核对时计入健康账。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

from agent.codeindex import CodeIndex

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS  " + name)
    else:
        fail += 1
        print("  [FAIL] %s   %s" % (name, extra))


h = CodeIndex._ledger_healthy

print("== 1. 全有 chunk：健康 ==")
check("chunked == total", h(100, 100, None, False))

print("== 2. 有预期无 chunk 文件：健康（修复点） ==")
check("622 空文件计入健康账", h(3597, 4219, 622, False))
check("恰好卡齐也健康", h(90, 100, 10, False))
check("缺得比预期多 → 残缺", not h(90, 100, 5, False))

print("== 3. legacy（no_content=None）：保守当残缺 ==")
check("旧索引缺字段沿用旧行为", not h(3597, 4219, None, False))
check("无缺扣时 legacy 也健康", h(100, 100, None, False))

print("== 4. 已知截断：一律放行（台账已吭声，不自愈） ==")
check("截断标记放行", h(30, 100, None, True))
check("截断标记放行(有字段)", h(30, 100, 5, True))

print("== 5. no_content 异常值兜底 ==")
check("负数按 0 处理", not h(90, 100, -5, False))
check("字段是字符串也能算", h(90, 100, "10", False))

print("\n汇总: %d passed, %d failed" % (ok, fail))
sys.exit(1 if fail else 0)

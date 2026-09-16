# -*- coding: utf-8 -*-
"""临时验证：异常人话翻译 + 工具异常文案。"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.loop import _friendly_error, _tool_error_text

cases = [
    (PermissionError(13, "Permission denied"), "权限"),
    (OSError("[WinError 32] The process cannot access the file because it is being used by another process"), "占用"),
    (FileNotFoundError(2, "No such file or directory"), "不存在"),
    (TimeoutError("timed out"), "超时"),
    (Exception("HTTPSConnectionPool: Max retries exceeded"), "网络"),
    (UnicodeDecodeError("gbk", b"\xd6", 0, 1, "illegal multibyte sequence"), "编码"),
    (Exception("some totally unknown failure xyz"), None),
]

ok, bad = 0, 0
for exc, kw in cases:
    txt = _friendly_error(exc)
    hit = (kw is None) or (kw in txt)
    print(("ok   " if hit else "FAIL ") + f"{type(exc).__name__:22s} -> {txt}")
    ok, bad = (ok + 1, bad) if hit else (ok, bad + 1)

t = _tool_error_text("Read", PermissionError(13, "Permission denied"))
print("\n--- 给模型的工具错误文案 ---")
print(t)
checks = [
    ("包含工具名", "Read" in t),
    ("包含原因", "权限" in t),
    ("要求换方法", "换一种方式" in t),
    ("禁止原样重试", "不要原样重复" in t),
    ("要求向用户说明", "用户" in t),
]
for n, c in checks:
    print(("ok   " if c else "FAIL ") + n)
    ok, bad = (ok + 1, bad) if c else (ok, bad + 1)

print(f"\nPASS {ok} / FAIL {bad}")

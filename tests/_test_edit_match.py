# -*- coding: utf-8 -*-
"""实测 Edit 的三级容错匹配（exact / normalized / fuzzy）真实表现。"""
import os
import shutil
import tempfile

import sys

# 本文件在 tests/ 下；把仓库根加入 sys.path，使 import agent.* 与位置无关
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import tools as T

ok = fail = 0

def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")

def loc(content, old):
    return T._locate_old_string(content, old)

print("== 1. 精确匹配 ==")
c = "def a():\n    return 1\n"
r = loc(c, "    return 1")
check("精确命中", r["status"] == "ok" and r["mode"] == "exact", r)

print("\n== 2. 行尾空白差异（模型常漏掉行尾空格）==")
c = "def a():   \n    return 1\t\n"
r = loc(c, "def a():\n    return 1\n")
check("行尾空白容错命中", r["status"] == "ok" and r["mode"] == "normalized", r)
check("替换范围正确", r["status"] == "ok" and c[r["start"]:r["end"]].startswith("def a()"), r)

print("\n== 3. CRLF 文件 ==")
c = "line1\r\nline2\r\n"
r = loc(c, "line1\nline2")
check("CRLF 容错命中", r["status"] == "ok" and r["mode"] == "normalized", r)

print("\n== 4. 制表符 vs 空格缩进 ==")
c = "def a():\n\treturn 1\n"
r = loc(c, "def a():\n    return 1\n")
check("tab/空格容错命中", r["status"] == "ok", r)

print("\n== 5. 凭记忆复述（个别字符不同）==")
c = "def calculate_total(items):\n    total = 0\n    for i in items:\n        total += i\n    return total\n"
r = loc(c, "def calculate_totl(items):\n    total = 0\n    for i in items:\n        total += i\n    return total\n")
check("轻微复述偏差能模糊命中", r["status"] == "ok", f"status={r.get('status')} mode={r.get('mode')} sim={r.get('similarity')}")

print("\n== 6. 多处重复应报 multiple ==")
c = "def a():\n    return None\n\ndef b():\n    return None\n"
r = loc(c, "return None")
check("重复时报 multiple", r["status"] == "multiple", r)
check("给出出现次数与行号", r.get("count") == 2 and len(r.get("occurrences", [])) >= 2, r)

print("\n== 7. 完全不存在时给出可自纠的提示 ==")
c = "def alpha():\n    pass\n"
r = loc(c, "def zeta():\n    return 42\n")
check("notfound", r["status"] == "notfound", r)
msg = T._edit_notfound_message("x.py", c, "def zeta():\n    return 42\n", r.get("best"))
check("提示包含行号/相似度/实际内容", ("最接近" in msg or "Read" in msg), msg[:120])
print("   提示示例：\n" + "\n".join("     " + l for l in msg.split("\n")[:8]))

print("\n== 8. 阈值是否过于激进（误伤风险）==")
# 一段高度重复的代码里，模糊匹配会不会挑错位置
c = ("    def handle_a(self):\n        self.log('a')\n        return True\n"
     "    def handle_b(self):\n        self.log('b')\n        return True\n"
     "    def handle_c(self):\n        self.log('c')\n        return True\n")
r = loc(c, "    def handle_b(self):\n        self.log('b')\n        return True\n")
check("多处高度相似时宁可报歧义也不乱选",
      r["status"] in ("ok", "multiple"), r)
if r["status"] == "ok":
    check("  且确实选中的是 handle_b", "handle_b" in c[r["start"]:r["end"]], c[r["start"]:r["end"]][:60])

print("\n== 9. 端到端 _edit 落盘 ==")
tmp = tempfile.mkdtemp(prefix="editfx_")
proj = tmp
p = os.path.join(tmp, "t.py")
with open(p, "w", encoding="utf-8") as f:
    f.write("def a():   \n    return 1\n")
out = T._edit("t.py", tmp, "def a():\n    return 1\n", "def a():\n    return 2\n")
cur = open(p, encoding="utf-8").read()
check("容错匹配后成功落盘", "return 2" in cur, repr(cur))
check("回执含容错提示", "容错匹配" in out, out[:100])

r2 = T._edit("t.py", tmp, "def zzz():\n    pass\n", "x")
check("未命中时不改动文件", open(p, encoding="utf-8").read() == cur)
check("未命中回执可自纠", "最接近" in r2 or "Read" in r2, r2[:120])

shutil.rmtree(tmp, ignore_errors=True)
print(f"\n结果: {ok} 通过 / {fail} 失败")

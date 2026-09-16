# -*- coding: utf-8 -*-
"""Edit 容错匹配自测：精确 / 归一化 / 模糊 / 未命中提示 / 不唯一。"""
import os
import shutil
import sys
import tempfile

# 本文件在 tests/ 下；把仓库根加入 sys.path，使 import agent.* 与位置无关
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import tools as T

TMP = tempfile.mkdtemp(prefix="editfz_")
ok = fail = 0

def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")

print("== 1. 精确匹配 ==")
content = "def foo():\n    return 1\n"
r = T._locate_old_string(content, "    return 1\n")
check("精确命中", r["status"] == "ok" and r["mode"] == "exact", r)

print("\n== 2. 归一化匹配 ==")
r = T._locate_old_string("def foo():\n    return 1   \n", "    return 1\n")
check("行尾多余空白", r["status"] == "ok" and r["mode"] == "normalized", r)

r = T._locate_old_string("def foo():\r\n    return 1\r\n", "def foo():\n    return 1\n")
check("CRLF 差异", r["status"] == "ok" and r["mode"] == "normalized", r)

r = T._locate_old_string("def foo():\n    return 1\n", "def foo():\n\treturn 1\n")
check("tab 缩进 vs 4 空格", r["status"] == "ok" and r["mode"] == "normalized", r)

r = T._locate_old_string("a = 1\n\n\n\nb = 2\n", "a = 1\n\nb = 2\n")
check("多余空行不被误吞", r["status"] != "ok" or r.get("mode") != "normalized", r)

print("\n== 3. 模糊匹配 ==")
content = "def calculate_total(items):\n    total = 0\n    for it in items:\n        total += it\n    return total\n"
r = T._locate_old_string(content, "def calculate_total(items):\n    total = 0\n    for it in items:\n        total += it\n    return totel\n")
check("个别字符差异可模糊命中", r["status"] == "ok" and r["mode"] == "fuzzy", r)
if r["status"] == "ok":
    check("相似度在返回里", 0.7 <= r.get("similarity", 0) <= 1.0, r.get("similarity"))

print("\n== 4. 完全不相关 → 自纠提示 ==")
r = T._locate_old_string("aaa\nbbb\nccc\n", "function helloWorld(ctx, opts) {\n  return ctx.render(opts);\n}\n")
check("判定为未找到", r["status"] == "notfound", r)
msg = T._edit_notfound_message("x.py", "aaa\nbbb\nccc\n", "function helloWorld(ctx, opts) {\n  return ctx.render(opts);\n}\n", r["best"])
check("提示含最接近位置", "最接近的位置" in msg, msg)
check("提示含相似度", "相似度" in msg, msg)
check("提示教它重新 Read", "重新 Read" in msg, msg)
check("提示要求照抄原文", "照抄" in msg, msg)

print("\n== 5. 不唯一 ==")
dup = "x = 1\ny = 2\nx = 1\nz = 3\nx = 1\n"
r = T._locate_old_string(dup, "x = 1\n")
check("判定为 multiple", r["status"] == "multiple", r)
msg = T._edit_multiple_message("dup.py", "x = 1\n", r)
check("提示列出位置", "第 1 行" in msg and "第 3 行" in msg, msg)
check("提示建议 MultiEdit", "MultiEdit" in msg, msg)

print("\n== 6. 端到端 _edit（真实写文件）==")
proj = os.path.join(TMP, "proj")
os.makedirs(proj)
f = os.path.join(proj, "a.py")
with open(f, "w", encoding="utf-8") as fh:
    fh.write("def foo():\n    return 1   \n")

out = T._edit("a.py", proj, "    return 1\n", "    return 42\n")
check("容错替换成功", "容错匹配" in out or "完成替换" in out, out)
cur = open(f, encoding="utf-8").read()
check("文件内容已更新", "return 42" in cur, repr(cur))
check("残留旧值不存在", "return 1" not in cur, repr(cur))

out = T._edit("a.py", proj, "def foo():\n", "def bar():\n")
check("第二次编辑仍工作", "def bar()" in open(f, encoding="utf-8").read(), out)

out = T._edit("a.py", proj, "完全不存在的原文zzz\n", "x\n")
check("未命中时给出指引", "最接近的位置" in out or "未找到" in out, out)

print("\n== 7. MultiEdit 容错 ==")
# 契约（2026-09-14 起）：默认 atomic=True —— 任一处未命中就整批不写盘，
# 避免文件被改成"半成品"；要允许部分成功必须显式传 atomic=False。
EDIT_SET = [
    {"old_string": "a = 1\n", "new_string": "a = 10\n"},
    {"old_string": "b = 2  \n", "new_string": "b = 20\n"},   # 归一化命中
    {"old_string": "zzz\n", "new_string": "nope\n"},          # 必然未命中
]
ORIG = "a = 1\nb = 2\nc = 3\n"

f2 = os.path.join(proj, "b.py")
with open(f2, "w", encoding="utf-8") as fh:
    fh.write(ORIG)
out = T._multi_edit("b.py", proj, EDIT_SET)          # 默认 atomic
check("atomic 默认：回执汇报 2/3 命中", "2/3" in out, out)
check("atomic 默认：回执说明文件未改动", "未做任何改动" in out, out)
check("atomic 默认：文件确实保持原样",
      open(f2, encoding="utf-8").read() == ORIG, repr(open(f2, encoding="utf-8").read()))

with open(f2, "w", encoding="utf-8") as fh:
    fh.write(ORIG)
out = T._multi_edit("b.py", proj, EDIT_SET, atomic=False)   # 显式允许部分成功
cur = open(f2, encoding="utf-8").read()
check("atomic=False：容错那处被应用", "b = 20" in cur, repr(cur))
check("atomic=False：未命中那处没写进去", "nope" not in cur, repr(cur))

print(f"\n结果: {ok} 通过 / {fail} 失败")
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if fail else 0)

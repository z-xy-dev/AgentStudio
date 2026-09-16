# -*- coding: utf-8 -*-
"""验证 MultiEdit 的 atomic 模式：任一处失败则整批不落盘。"""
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

tmp = tempfile.mkdtemp(prefix="medit_")
SRC = "def a():\n    return 1\n\ndef b():\n    return 2\n"

def fresh():
    p = os.path.join(tmp, "m.py")
    with open(p, "w", encoding="utf-8") as f:
        f.write(SRC)
    return p

print("== 1. 全部命中（atomic 默认）==")
fresh()
out = T._multi_edit("m.py", tmp, [
    {"old_string": "    return 1", "new_string": "    return 111"},
    {"old_string": "    return 2", "new_string": "    return 222"},
])
cur = open(os.path.join(tmp, "m.py"), encoding="utf-8").read()
check("两处都改成功", "111" in cur and "222" in cur, repr(cur))
check("回执标注全部成功", "全部成功" in out, out)

print("\n== 2. 一处失败 + atomic=true：整批不写 ==")
fresh()
out = T._multi_edit("m.py", tmp, [
    {"old_string": "    return 1", "new_string": "    return 111"},
    {"old_string": "def zzz_not_exist():", "new_string": "xxx"},
], atomic=True)
cur = open(os.path.join(tmp, "m.py"), encoding="utf-8").read()
check("文件未被改动", cur == SRC, repr(cur))
check("回执说明未做任何改动", "未做任何改动" in out, out)
check("回执指出失败项", "未找到原文" in out, out)

print("\n== 3. 一处失败 + atomic=false：允许部分成功 ==")
fresh()
out = T._multi_edit("m.py", tmp, [
    {"old_string": "    return 1", "new_string": "    return 111"},
    {"old_string": "def zzz_not_exist():", "new_string": "xxx"},
], atomic=False)
cur = open(os.path.join(tmp, "m.py"), encoding="utf-8").read()
check("成功的那处已生效", "111" in cur, repr(cur))
check("回执显示 1/2", "1/2" in out, out)

print("\n== 4. 全部失败 + atomic=true ==")
fresh()
out = T._multi_edit("m.py", tmp, [
    {"old_string": "nope_one", "new_string": "a"},
    {"old_string": "nope_two", "new_string": "b"},
], atomic=True)
cur = open(os.path.join(tmp, "m.py"), encoding="utf-8").read()
check("文件原样", cur == SRC, repr(cur))
check("回执显示 0/2", "0/2" in out, out)

print("\n== 5. 参数合法性 ==")
out = T._multi_edit("m.py", tmp, [])
check("空 edits 报错", "不能为空" in out, out)
fresh()
out = T._multi_edit("m.py", tmp, [{"old_string": "x", "new_string": "x"}])
check("新旧相同则跳过且不报失败", "跳过" in out, out)

print("\n== 6. dispatch 层默认 atomic=true ==")
fresh()
r, _ = T.execute("MultiEdit", {"path": "m.py", "edits": [
    {"old_string": "    return 1", "new_string": "    return 111"},
    {"old_string": "missing_thing", "new_string": "zzz"},
]}, {"project_dir": tmp})
cur = open(os.path.join(tmp, "m.py"), encoding="utf-8").read()
check("未显式传 atomic 时也是原子语义", cur == SRC, repr(cur))

shutil.rmtree(tmp, ignore_errors=True)
print(f"\n结果: {ok} 通过 / {fail} 失败")

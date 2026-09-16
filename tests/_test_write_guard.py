# -*- coding: utf-8 -*-
"""验证 Write 工具的覆盖保护：空内容拒绝、内容骤降告警、非 UTF-8 编码保全。"""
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

tmp = tempfile.mkdtemp(prefix="writeguard_")

print("== 1. 新建文件 ==")
p = "new.py"
out = T._write(p, tmp, "print('hi')\n")
check("新建成功", "创建" in out, out)
check("内容正确", open(os.path.join(tmp, p), encoding="utf-8").read() == "print('hi')\n")

print("\n== 2. 空内容覆盖非空文件应被拒绝 ==")
p2 = "keep.py"
T._write(p2, tmp, "a = 1\nb = 2\n")
before = open(os.path.join(tmp, p2), encoding="utf-8").read()
out = T._write(p2, tmp, "")
check("拒绝执行", "拒绝执行" in out, out)
check("文件未被清空", open(os.path.join(tmp, p2), encoding="utf-8").read() == before)
out2 = T._write(p2, tmp, "   \n  \n")
check("空白内容同样拒绝", "拒绝执行" in out2, out2)

print("\n== 3. 内容骤降应告警但允许（有快照兜底）==")
p3 = "big.py"
T._write(p3, tmp, "\n".join(f"line_{i} = {i}" for i in range(80)) + "\n")
out = T._write(p3, tmp, "line_0 = 0\n")
check("写入成功", "覆盖写入" in out, out)
check("回执含骤降告警", "内容大幅减少" in out, out)
check("回执含原文件规模", "原文件: 81 行, 1100 字符" in out, out)
print("   回执：" + out.replace("\n", "\n     "))

print("\n== 4. 非 UTF-8（GBK）文件不被写坏 ==")
p4 = "gbk.py"
raw_path = os.path.join(tmp, p4)
with open(raw_path, "wb") as f:
    f.write("# 中文注释\nx = 1\n".encode("gbk"))
out = T._write(p4, tmp, "# 中文注释\nx = 2\n")
check("按原编码写回", "gbk" in out, out)
with open(raw_path, "rb") as f:
    raw = f.read()
try:
    decoded = raw.decode("gbk")
    check("GBK 解码正常且内容已更新", "x = 2" in decoded and "中文注释" in decoded, decoded)
except UnicodeDecodeError as e:
    check("GBK 解码正常", False, str(e))

print("\n== 5. 普通覆盖无多余告警 ==")
p5 = "small.py"
T._write(p5, tmp, "a = 1\n")
out = T._write(p5, tmp, "a = 2\n")
check("不误报骤降", "内容大幅减少" not in out, out)
check("不误报编码", "非 UTF-8" not in out, out)

shutil.rmtree(tmp, ignore_errors=True)
print(f"\n结果: {ok} 通过 / {fail} 失败")

# -*- coding: utf-8 -*-
"""跑 disk-space-doctor 全部测试。

    python tests/run_all.py
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = ["test_safety.py", "test_e2e.py"]

total_ok = total_bad = 0
failed_scripts = []

for t in TESTS:
    p = os.path.join(HERE, t)
    print("=" * 70)
    print("跑 %s" % t)
    print("=" * 70)
    r = subprocess.run([sys.executable, p], capture_output=True,
                       encoding="utf-8", errors="replace", cwd=HERE)
    out = r.stdout or ""
    err = "\n".join(l for l in (r.stderr or "").splitlines()
                    if "shell-runtime" not in l and "dirname" not in l
                    and "null directory" not in l)
    m = re.search(r"结果:\s*(\d+)\s*通过\s*/\s*(\d+)\s*失败", out)
    if m:
        ok, bad = int(m.group(1)), int(m.group(2))
        total_ok += ok
        total_bad += bad
        print("  → %d 通过 / %d 失败" % (ok, bad))
    else:
        # 不认识输出格式，说明脚本本身崩了
        print("  → 无法解析结果，脚本可能异常退出（rc=%s）" % r.returncode)
        print(out[-1500:])
        total_bad += 1
    if err.strip():
        print("  [stderr] %s" % err.strip()[:600])
    fails = re.findall(r"^\s*\[FAIL\]\s*(.+)$", out, re.M)
    if fails and m and int(m.group(2)) > 0:
        for f in fails:
            print("     ✗ %s" % f.strip()[:120])
        failed_scripts.append(t)

print()
print("=" * 70)
print("总计: %d 通过 / %d 失败" % (total_ok, total_bad))
if failed_scripts:
    print("有失败的脚本: %s" % ", ".join(failed_scripts))
print("=" * 70)
sys.exit(1 if total_bad else 0)

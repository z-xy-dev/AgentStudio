# -*- coding: utf-8 -*-
"""跑本技能全部测试：python run_all.py

逐个以子进程方式运行，汇总成一行「总计: N 通过 / M 失败」，
供仓库根的一键回归抓取。
"""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = [os.path.join(HERE, "test_safety.py"),
         os.path.join(HERE, "test_e2e.py")]
SUMMARY = re.compile(r"结果\s*[:：]\s*(\d+)\s*通过\s*/\s*(\d+)\s*失败")

ok = bad = 0
failed = False
for t in TESTS:
    try:
        p = subprocess.run([sys.executable, t], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=300)
        rc, out = p.returncode, (p.stdout or "") + "\n" + (p.stderr or "")
    except Exception as e:
        rc, out = -1, "运行异常: %s" % e
    m = SUMMARY.search(out)
    if rc != 0 or not m:
        failed = True
        print("[FAIL] %s (rc=%s)" % (os.path.basename(t), rc))
        print("\n".join("    " + l for l in out.strip().splitlines()[-25:]))
        continue
    o, b = int(m.group(1)), int(m.group(2))
    ok += o
    bad += b
    print("[%s] %s: %d 通过 / %d 失败" % ("ok" if b == 0 and rc == 0 else "FAIL",
                                         os.path.basename(t), o, b))
    if b:
        failed = True

print("总计: %d 通过 / %d 失败" % (ok, bad))
sys.exit(1 if (failed or bad) else 0)

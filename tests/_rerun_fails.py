"""串行复跑一批测试，逐个定性（真失败 vs 批量 runner 抖动）。

用法： python tests/_rerun_fails.py <test1> <test2> ...
"""
import os
import sys
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

names = sys.argv[1:]
if not names:
    print("用法: python tests/_rerun_fails.py <test1> <test2> ...")
    raise SystemExit(2)

real_fail = []
for n in names:
    path = n if os.path.isabs(n) or n.startswith("_") else os.path.join("tests", n)
    if not os.path.exists(os.path.join(ROOT, path)):
        path = os.path.join("tests", n)
    full = os.path.join(ROOT, path)
    if not os.path.exists(full):
        print("[MISS] %s" % n)
        continue
    try:
        p = subprocess.run([PY, full], cwd=ROOT, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=600)
    except subprocess.TimeoutExpired:
        print("[TIME] %s  (超过 600s)" % n)
        real_fail.append((n, "timeout"))
        continue
    out = (p.stdout or "") + "\n" + (p.stderr or "")
    tail = ""
    for ln in out.splitlines():
        s = ln.strip()
        if s:
            tail = s
    rc = p.returncode
    tag = "OK  " if rc == 0 else "FAIL"
    print("[%s] %-42s rc=%d | %s" % (tag, n, rc, tail[:110]))
    if rc != 0:
        # 抓一两条具体失败行，方便定性
        bad = [l.strip() for l in out.splitlines()
               if ("FAIL" in l or "failed" in l.lower() or "Error" in l)][:3]
        for b in bad:
            print("        -> " + b[:150])
        real_fail.append((n, tail[:80]))

print()
print("=" * 66)
print("真失败（串行复跑仍 rc!=0）: %d / %d" % (len(real_fail), len(names)))
for n, t in real_fail:
    print("   %-42s %s" % (n, t))

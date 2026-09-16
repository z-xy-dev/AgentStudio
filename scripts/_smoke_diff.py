# -*- coding: utf-8 -*-
"""冒烟：create_diff 用执行前快照应算出非 0 diff；不传则退回旧行为。"""
import sys, os, shutil

# 本文件在 scripts/ 下，项目根是它的上一级（仓库可被 clone 到任意路径）
proj = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, proj)
os.chdir(proj)

from agent.diff_engine import StagingManager

sm = StagingManager(proj, "_smoke_diff_conv")
# 清掉旧的冒烟目录
shutil.rmtree(os.path.join(proj, ".agentstudio", "staging", "_smoke_diff_conv"), ignore_errors=True)

tf = os.path.join(proj, "_smoke_diff_file.txt")
with open(tf, "w", encoding="utf-8") as f:
    f.write("line1\nline2\nline3\n")

# 模拟 loop：执行前快照 → 修改文件 → create_diff(original_content=快照)
pre = open(tf, encoding="utf-8").read()
with open(tf, "w", encoding="utf-8") as f:
    f.write("line1\nCHANGED\nline3\nline4\n")
did, meta = sm.create_diff(tf, "line1\nCHANGED\nline3\nline4\n", original_content=pre)
ok1 = meta["stats"]["additions"] == 2 and meta["stats"]["deletions"] == 1
print("fixed path: adds=%s dels=%s ->" % (meta["stats"]["additions"], meta["stats"]["deletions"]), "OK" if ok1 else "FAIL")
print("is_new_file =", meta["is_new_file"], "(expect False)")

# 新文件场景：执行前不存在 → original_content="" → 全部新增
tf2 = os.path.join(proj, "_smoke_diff_new.txt")
did2, meta2 = sm.create_diff(tf2, "a\nb\n", original_content="")
ok2 = meta2["stats"]["additions"] == 2 and meta2["is_new_file"]
print("new-file path: adds=%s is_new=%s ->" % (meta2["stats"]["additions"], meta2["is_new_file"]), "OK" if ok2 else "FAIL")

# 旧行为兼容：不传 original_content（退回读磁盘 → 0 diff，已知局限）
did3, meta3 = sm.create_diff(tf, open(tf, encoding="utf-8").read())
print("legacy path: adds=%s dels=%s (fallback reads disk, expected 0/0)" % (meta3["stats"]["additions"], meta3["stats"]["deletions"]))

# 清理
sm.reject(did); sm.reject(did2); sm.reject(did3)
for p in (tf, tf2):
    try: os.rename(p, p + ".del")
    except OSError: pass
    try: os.remove(p + ".del")
    except OSError: pass
shutil.rmtree(os.path.join(proj, ".agentstudio", "staging", "_smoke_diff_conv"), ignore_errors=True)

print("SMOKE_DIFF_OK" if (ok1 and ok2) else "SMOKE_DIFF_FAIL")

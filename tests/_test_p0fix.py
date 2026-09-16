# -*- coding: utf-8 -*-
"""P0 修复自测：reject 回滚 + 破坏性操作确认策略。"""
import os
import shutil
import tempfile

import sys

# 本文件在 tests/ 下；把仓库根加入 sys.path，使 import agent.* 与位置无关
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.diff_engine import StagingManager
from agent import loop as agent_loop

TMP = tempfile.mkdtemp(prefix="p0fix_")
ok = fail = 0

def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name} {extra}")

print("== reject 回滚测试 ==")
proj = os.path.join(TMP, "proj")
os.makedirs(proj)
f1 = os.path.join(proj, "a.txt")
with open(f1, "w", encoding="utf-8") as f:
    f.write("hello")

mgr = StagingManager(proj, "convtest")
did, meta = mgr.create_diff(f1, "hello world", original_content="hello")
# 模拟工具已经把改动落到磁盘
with open(f1, "w", encoding="utf-8") as f:
    f.write("hello world")

success, msg = mgr.reject(did)
cur = open(f1, encoding="utf-8").read()
check("reject 返回成功", success is True, msg)
check("文件回滚到改动前", cur == "hello", f"实际内容={cur!r}")
check("状态标记为 rejected", mgr.get(did)["status"] == "rejected")
check("回执提示已回滚", "回滚" in msg, msg)

print("\n== reject 新建文件测试 ==")
f2 = os.path.join(proj, "b.txt")
did2, _ = mgr.create_diff(f2, "brand new", original_content="")
with open(f2, "w", encoding="utf-8") as f:
    f.write("brand new")
s2, m2 = mgr.reject(did2)
check("新建文件被拒绝后不再留存", not os.path.exists(f2), f"msg={m2}")

print("\n== 已改过的文件不误覆盖 ==")
f3 = os.path.join(proj, "c.txt")
with open(f3, "w", encoding="utf-8") as f:
    f.write("v1")
did3, _ = mgr.create_diff(f3, "v2", original_content="v1")
with open(f3, "w", encoding="utf-8") as f:
    f.write("v2-then-user-edited")
s3, m3 = mgr.reject(did3)
cur3 = open(f3, encoding="utf-8").read()
check("后续被改过则不覆盖", cur3 == "v2-then-user-edited", f"实际={cur3!r}")
check("并给出提示", "未自动覆盖" in m3, m3)

print("\n== 确认策略 _needs_confirm ==")
from agent import tools as toolmod

def nc(name, args, mode="auto", always=True):
    return agent_loop._needs_confirm(
        name, args, toolmod.get_tool_category(name), mode, always_confirm=always
    )

check("DeleteFile 任何模式都要确认且 force",
      nc("DeleteFile", {"paths": ["a.txt"]}) == (True, "删除文件不可恢复", True))

for cmd in ["rm -rf /tmp/x", "git reset --hard", "git clean -fd", "git push --force",
            "git checkout -- .", "del /f x.txt"]:
    r = nc("Bash", {"command": cmd})
    check(f"破坏性命令需确认: {cmd}", r[0] is True and r[2] is True, str(r))

check("普通命令 auto 模式不打扰", nc("Bash", {"command": "ls -la"}) == (False, "", False))
check("普通命令 ask 模式也不打扰",
      nc("Bash", {"command": "ls -la"}, mode="ask")[0] is False)
check("ask 模式下写类需确认但非 force",
      nc("Write", {"path": "a.py"}, mode="ask") == (True, "当前权限模式为「询问」", False))
check("auto 模式下写类不打扰（有 diff 兜底）",
      nc("Write", {"path": "a.py"})[0] is False)
check("GitCommit 类别已改为 write",
      toolmod.get_tool_category("GitCommit") == "write")
check("GitCommit 在 ask 模式会被拦",
      nc("GitCommit", {"message": "x"}, mode="ask")[0] is True)
check("关闭 confirm_destructive 后不再强制",
      nc("DeleteFile", {"paths": ["a"]}, always=False) == (False, "", False))

print(f"\n结果: {ok} 通过 / {fail} 失败")
shutil.rmtree(TMP, ignore_errors=True)

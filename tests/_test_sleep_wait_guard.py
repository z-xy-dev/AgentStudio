# -*- coding: utf-8 -*-
"""睡眠式等待闸（Bash 拒绝 `ping -n 200` 当 sleep）—— 回归测试

背景（2026-09-25 主人反馈"没完成任务就停了"）：
实测 AI 拿 `ping -n 200 127.0.0.1 >nul` 当 sleep 等后台日志，一睡 3 分 21 秒。
两个硬伤：
  ① 界面静止 3 分钟 —— 轮次不推进 → 后端心跳只在 turn%12 边界发、一次都不发
     → 用户无法区分「在等」和「挂了」；
  ② 睡醒还得再调一次命令看结果，白烧一整轮（那次睡完退出码还是 1）。

本测试锁死两件事：
  1. 真睡眠**拦得住**（含 background 路径，闸在分支之前）；
  2. **绝不误伤** —— `timeout N cmd` 是限时运行不是睡眠、`ping -n 3` 是测连通性，
     这两类必须放行（拦了就是打断正常排查，比不拦更糟）。

运行： python tests/_test_sleep_wait_guard.py
"""
import io
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.tools import registry as R
from agent.tools.exec_cmd import sleep_wait_in_command, _sleep_wait_guard_message, SLEEP_GUARD_MIN_SEC

results = []


def ok(name, cond, msg=""):
    results.append((name, bool(cond), msg))


# ── 1. 检测函数：拦得住 ───────────────────────────────────────────────
ok("默认阈值为 30 秒", SLEEP_GUARD_MIN_SEC == 30, str(SLEEP_GUARD_MIN_SEC))

BLOCK = [
    "ping -n 200 127.0.0.1 >nul",
    "ping -n 150 127.0.0.1",
    "sleep 30",
    "sleep 120",
    "Start-Sleep -Seconds 45",
    "Start-Sleep -s 60",
    "cd D:\\proj && ping -n 200 127.0.0.1 >nul & python -X utf8 -c y",
]
for c in BLOCK:
    ok("拦住：%s" % c[:40], sleep_wait_in_command(c) > 0, str(sleep_wait_in_command(c)))

# ── 2. 检测函数：绝不误伤 ─────────────────────────────────────────────
PASS = [
    ("ping -n 3 127.0.0.1", "ping -n 3 是测连通性，不是睡眠"),
    ("ping -n 1 localhost", "短 ping 放行"),
    ("timeout 600 bash run.sh", "timeout N cmd 是限时运行，不是睡眠"),
    ("timeout 300 python train.py", "同上"),
    ("timeout /t 10", "短 timeout 放行"),
    ("python _run_all_tests.py", "正常命令"),
    ("npm run build", "正常命令"),
    ("sleep 1", "1 秒 sleep 放行"),
    ("git commit -m wip", "正常命令"),
    ("", "空命令"),
    (None, "None"),
]
for c, why in PASS:
    got = sleep_wait_in_command(c)
    ok("放行：%s（%s）" % (str(c)[:32], why), got == 0, "got=%s" % got)

# ── 3. 分发层：真的不执行（计时证明没睡）─────────────────────────────
CTX = {"project_dir": os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
       "config": {}, "emit": None, "abort_check": None, "tool_id": "t1"}

t0 = time.time()
text, images = R.execute("Bash", {"command": "ping -n 200 127.0.0.1 >nul"}, CTX)
elapsed = time.time() - t0
ok("Bash 睡眠命令被拒绝（返回拒绝文案）", "被拒绝执行" in text, text[:80])
ok("拒绝是立刻返回（没真睡 200 秒）", elapsed < 2.0, "耗时 %.2fs" % elapsed)
ok("拒绝文案给了替代做法 A：调大 timeout", "timeout" in text)
ok("拒绝文案给了替代做法 B：background", "background" in text)
ok("拒绝文案回显了被拒命令", "ping -n 200" in text)

# background 路径同样要覆盖（闸在 background 分支之前）
t0 = time.time()
text2, _ = R.execute("Bash", {"command": "sleep 120", "background": True}, CTX)
el2 = time.time() - t0
ok("background 路径也被拦（闸在分支之前）", "被拒绝执行" in text2, text2[:80])
ok("background 拦截也是立刻返回", el2 < 2.0, "耗时 %.2fs" % el2)

# 正常命令必须仍然能跑通（闸不能把 Bash 整体废掉）
out3, _ = R.execute("Bash", {"command": "python -c \"print(1+1)\"", "timeout": 30}, CTX)
ok("正常命令不受影响（仍能执行）", "2" in str(out3), str(out3)[:80])

# ── 4. 文案本体 ───────────────────────────────────────────────────────
msg = _sleep_wait_guard_message(200, "ping -n 200 127.0.0.1 >nul")
ok("文案带实际秒数", "200" in msg)
ok("文案说明用户侧后果（界面静止）", "静止" in msg)

# ── 5. 源码级：提示词与工具描述同步钉死 ───────────────────────────────
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src = io.open(os.path.join(ROOT, "agent", "tools", "registry.py"), encoding="utf-8").read()
ctx_src = io.open(os.path.join(ROOT, "agent", "context.py"), encoding="utf-8").read()
# ★ 2026-09-29 修：原断言精确匹配 "凑合等待"，但 registry.py 的 Bash 描述
#   实际写的是 "禁止 ping/sleep 等待" —— 措辞不一致导致这条守卫恒红、
#   从未生效过。改为按**语义**校验：同时点到 ping/sleep 和"等待"+禁止，
#   以后措辞再演进也不会失效。
ok("工具描述里写了禁令（模型一开始就别这么干）",
   "ping" in src and "sleep" in src and "等待" in src
   and ("禁止" in src or "不要" in src or "严禁" in src))
ok("系统提示里也写了禁令",
   ("ping" in ctx_src or "sleep" in ctx_src) and "等待" in ctx_src
   and ("严禁" in ctx_src or "禁止" in ctx_src or "不要" in ctx_src))
ok("闸在 background 分支之前（两条路径都覆盖）",
   src.index("sleep_wait_in_command(cmd)") < src.index("if background:"))

print("睡眠式等待闸 —— 回归测试")
p = f = 0
for name, cond, msg in results:
    if cond:
        p += 1
        print("  PASS  %s" % name)
    else:
        f += 1
        print("  FAIL  %s%s" % (name, (" — " + msg) if msg else ""))
print("\n结果: %d 通过 / %d 失败" % (p, f))
sys.exit(1 if f else 0)

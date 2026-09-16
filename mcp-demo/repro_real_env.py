# -*- coding: utf-8 -*-
"""在"真实服务"的环境里跑复现：无 PYTHONUTF8（cp936 父进程）+ PYTHONIOENCODING=utf-8（子进程继承）。"""
import os
import subprocess
import sys

env = os.environ.copy()
env.pop("PYTHONUTF8", None)          # 用户真实环境没有这个；WorkBuddy 会话被注入了，必须摘掉
env["PYTHONIOENCODING"] = "utf-8"    # run_with_log.py 第 10 行设置的服务环境

r = subprocess.run(
    [sys.executable, r"C:\Users\ZXY\Desktop\AgentStudio\mcp-demo\repro_agentstudio.py"],
    env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=120,
)
print(r.stdout)
print("stderr 尾部:", r.stderr[-300:] if r.stderr else "(空)")

# -*- coding: utf-8 -*-
"""项目记忆不能无限膨胀 —— 回归测试。

背景（2026-09-18 实测）：某个项目的 .agentstudio/memory.json 攒出 135 条
error_lessons，其中 116 条其实是命令 stdout 和源码片段被误当"错误经验"存下，
把系统提示词撑到 13.5 万字符（≈53K token），**每次请求都重发一遍**，
最终导致固定开销超过上下文预算、每轮空转压缩。

根因有两处，这里各守一条：
  ① loop.py 的自动捕获只看"输出里有没有出现 Error 字样"，不看命令是否真失败；
  ② memory.increment_error_count 用子串包含判重，微调过的同类错误全部重复入库。

所有用例都在临时沙盒里跑，绝不触碰真实项目记忆。
"""
import sys, os, json, shutil, tempfile, atexit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import memory as mem

ok, bad = [], []

def chk(name, cond, extra=""):
    (ok if cond else bad).append(name + (" | " + extra if extra else ""))

_sand = tempfile.mkdtemp(prefix="_tmp_memgrowth_")
atexit.register(lambda: shutil.rmtree(_sand, ignore_errors=True))

# ---- 1. 同类错误（只有数字/路径/端口不同）必须合并，不能各存一条 ----
for i, msg in enumerate([
    "EADDRINUSE: 端口 3000 被占用 (pid 1234)",
    "EADDRINUSE: 端口 3000 被占用 (pid 5678)",
    "EADDRINUSE: 端口 3000 被占用 (pid 9012)",
]):
    mem.increment_error_count(_sand, msg)
_d = mem.load_memory_json(_sand)
chk("同类错误合并为一条（不各存一条）", len(_d["error_lessons"]) == 1,
    f'{len(_d["error_lessons"])} 条')
chk("合并后计数正确累加", _d["error_lessons"][0].get("count") == 3,
    f'count={_d["error_lessons"][0].get("count")}')

# 不同路径的同一类错误也要合并（旧实现会因路径不同而重复入库）
mem.increment_error_count(_sand, "EPERM: 无法删除 C:\\proj\\a.db (os error 5)")
mem.increment_error_count(_sand, "EPERM: 无法删除 D:\\other\\bbbb.db (os error 5)")
_d = mem.load_memory_json(_sand)
chk("仅路径不同 → 判为同类并合并", len(_d["error_lessons"]) == 2,
    f'{len(_d["error_lessons"])} 条')

# ---- 2. 不同类错误应各自成条（别拦过头）----
mem.increment_error_count(_sand, "Cannot find module 'express'")
mem.increment_error_count(_sand, "TypeError: undefined is not a function")
_d = mem.load_memory_json(_sand)
chk("真正不同的错误各自成条", len(_d["error_lessons"]) == 4,
    f'{len(_d["error_lessons"])} 条')

# ---- 3. 单条长度封顶（记忆是经验，不是日志）----
mem.increment_error_count(_sand, "FATAL: " + "x" * 5000)
_d = mem.load_memory_json(_sand)
chk("超长单条被截断", max(len(i["text"]) for i in _d["error_lessons"]) <= mem.MAX_ERROR_TEXT_CHARS,
    f'max={max(len(i["text"]) for i in _d["error_lessons"])}')

# ---- 4. 总条数封顶（防无限增长）----
for i in range(150):
    mem.increment_error_count(_sand, f"TypeError: 第{i}种互不相同的故障 in module{i}")
_d = mem.load_memory_json(_sand)
chk("总条数封顶（防无限膨胀）", len(_d["error_lessons"]) <= mem.MAX_ERROR_LESSONS,
    f'{len(_d["error_lessons"])} 条 (上限 {mem.MAX_ERROR_LESSONS})')

# ---- 5. 边界：空/None 不写入、不报错 ----
_n0 = len(mem.load_memory_json(_sand)["error_lessons"])
mem.increment_error_count(_sand, "")
mem.increment_error_count(_sand, None)
mem.increment_error_count(_sand, "   ")
chk("空文本/None 不写入", len(mem.load_memory_json(_sand)["error_lessons"]) == _n0)

# ---- 6. 归一化函数本身要稳（脏输入不抛）----
chk("_norm_err 脏输入安全", mem._norm_err(None) == "" and mem._norm_err("") == "")
chk("_norm_err 忽略大小写与首尾空白",
    mem._norm_err("  Error: ABC  ") == "error: abc",
    f'{mem._norm_err("  Error: ABC  ")!r}')
chk("_norm_err 空白串折叠为单个空格",
    mem._norm_err("ERROR:   ABC") == mem._norm_err("error: abc"),
    f'{mem._norm_err("ERROR:   ABC")!r}')
chk("_norm_err 抹掉数字（pid/端口/行号不该影响判重）",
    mem._norm_err("EADDRINUSE 端口 3000 pid 1234") == mem._norm_err("EADDRINUSE 端口 8080 pid 9999"),
    f'{mem._norm_err("EADDRINUSE 端口 3000 pid 1234")!r}')

# ---- 7. loop.py 的自动捕获必须要求「命令真的失败」----
# 源码级断言：防止有人改回去只看输出内容。
_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "agent", "loop.py"), encoding="utf-8").read()
chk("自动捕获要求命令真失败（检查 tool_status）",
    'tool_status == "error"' in _src)
chk("自动捕获不再只看输出字样就入库",
    'if name == "Bash" and out:\n                        error_patterns' not in _src)

print("PASS %d / FAIL %d" % (len(ok), len(bad)))
for x in ok:
    print("  ok   -", x)
for x in bad:
    print("  FAIL -", x)
sys.exit(1 if bad else 0)

# -*- coding: utf-8 -*-
"""port-doctor 技能在 AgentStudio 里的接入测试。

两层：
  1. 跑技能自带的完整测试套件（tests/run_all.py），把它的结果并入本项目统计；
  2. 项目级断言 —— 技能能不能被 AgentStudio 发现、描述是否进了 system prompt、
     Skill 工具能不能加载它的正文、目录是否可移植。

    python _test_port_doctor.py
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

# 本文件在 tests/ 下，仓库根是它的上一级
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SKILL_ID = "port-doctor"
SKILL_DIR = os.path.join(ROOT, "builtin_skills", SKILL_ID)

_ok = 0
_bad = 0

def check(name, cond, detail=""):
    global _ok, _bad
    if cond:
        _ok += 1
        print("  [ok] %s" % name)
    else:
        _bad += 1
        print("  [FAIL] %s   %s" % (name, detail))

# ══════════════════════════════════════════════════════════════
print("=" * 68)
print("A. 技能自带测试套件")
print("=" * 68)
_runner = os.path.join(SKILL_DIR, "tests", "run_all.py")
_r = subprocess.run([sys.executable, _runner], capture_output=True,
                    encoding="utf-8", errors="replace", cwd=os.path.dirname(_runner),
                    timeout=900)
_out = _r.stdout or ""
_m = re.search(r"总计:\s*(\d+)\s*通过\s*/\s*(\d+)\s*失败", _out)
if _m:
    _sok, _sbad = int(_m.group(1)), int(_m.group(2))
    _ok += _sok
    _bad += _sbad
    print("  [ok] 技能自带测试：%d 通过 / %d 失败" % (_sok, _sbad))
else:
    _bad += 1
    print("  [FAIL] 无法解析技能自带测试结果（rc=%s）" % _r.returncode)
    print(_out[-1200:])
for _f in re.findall(r"^\s*\[FAIL\]\s*(.+)$", _out, re.M):
    print("       ✗ %s" % _f.strip()[:110])

# ══════════════════════════════════════════════════════════════
print()
print("=" * 68)
print("B. 技能能被 AgentStudio 发现")
print("=" * 68)
check("技能目录存在", os.path.isdir(SKILL_DIR))
check("SKILL.md 存在", os.path.isfile(os.path.join(SKILL_DIR, "SKILL.md")))
check("主脚本存在", os.path.isfile(os.path.join(SKILL_DIR, "scripts", "port_doctor.py")))
check("测试脚本存在", os.path.isfile(_runner))

from agent.context import build_system_prompt, load_available_skills  # noqa: E402

_skills = load_available_skills(ROOT)
_sk = _skills.get(SKILL_ID, {})
check("load_available_skills 里能找到它", bool(_sk), "现有：%s" % list(_skills))
check("来源标记为 builtin（产品内置）", _sk.get("source") == "builtin",
      str(_sk.get("source")))
check("有 name", bool(_sk.get("name")), str(_sk.get("name")))
check("有非空 description（标准必需）", len(_sk.get("description") or "") > 60,
      str(len(_sk.get("description") or "")))
check("技能 id 与目录名一致", _sk.get("id") in (None, SKILL_ID), str(_sk.get("id")))
check("磁盘空间体检与端口排查能共存",
      "disk-space-doctor" in _skills and SKILL_ID in _skills, str(list(_skills)))

_prompt = build_system_prompt(ROOT, {})
check("system prompt 里出现了它的 id（模型据此决定何时用）", SKILL_ID in _prompt)
check("system prompt 里出现了它的读法说明（端口/占用相关词）",
      "端口" in _prompt)
check("正文没有混进 prompt（渐进式披露）",
      "PORT_DOCTOR_PROTECT_PORTS" not in _prompt)

# ══════════════════════════════════════════════════════════════
print()
print("=" * 68)
print("C. Skill 工具能加载它的正文")
print("=" * 68)
import agent.tools as tools  # noqa: E402

CTX = {"project_dir": ROOT, "config": {}, "emit": None, "abort_check": None}
_body, _ = tools.execute("Skill", {"name": SKILL_ID}, CTX)
check("返回技能头", "═══ Skill:" in _body, _body[:120])
check("返回技能目录（模型据此跑脚本）", "技能目录：" in _body, _body[:200])
check("正文含 release 的闸门说明", "--confirm" in _body)
check("正文含硬拒绝说明", "系统关键进程" in _body or "硬拒绝" in _body)
check("正文长度 > 3000（整份都载入了）", len(_body) > 3000, str(len(_body)))
check("正文里带了脚本相对路径写法", "<SKILL_DIR>/scripts/port_doctor.py" in _body)

_list, _ = tools.execute("Skill", {}, CTX)
check("不传 name 时能列出本技能", SKILL_ID in _list, _list[:200])

# ══════════════════════════════════════════════════════════════
print()
print("=" * 68)
print("D. 可移植性：技能目录里没有机器专属内容")
print("=" * 68)
_marks = ["Z" + "XY", "work" + "buddy", "C:" + "\\" + "Users", "D:" + "\\" + "downloads"]
_offenders = []
_scanned = 0
for _dp, _dn, _fn in os.walk(SKILL_DIR):
    _dn[:] = [d for d in _dn if d not in (".state", "__pycache__")]
    for _f in _fn:
        _p = os.path.join(_dp, _f)
        _scanned += 1
        try:
            _t = open(_p, encoding="utf-8", errors="replace").read()
        except Exception:  # noqa: BLE001
            continue
        for _mk in _marks:
            if _mk.lower() in _t.lower():
                _offenders.append("%s: %s" % (_f, _mk))
check("没有机器专属路径/用户名/私有目录名", not _offenders, "; ".join(_offenders[:6]))
check("确实扫到了文件（不是空扫）", _scanned >= 4, "scanned=%d" % _scanned)

_src = open(os.path.join(SKILL_DIR, "scripts", "port_doctor.py"),
            encoding="utf-8").read()
check("主脚本不依赖第三方库", not re.search(r"^\s*(import|from)\s+psutil", _src, re.M))
check("主脚本给宿主留了保护钩子", "PORT_DOCTOR_PROTECT_PORTS" in _src)
check("主脚本把祖先进程写进硬拒绝逻辑", "进程链" in _src)

print()
print("结果: %d 通过 / %d 失败" % (_ok, _bad))
sys.exit(1 if _bad else 0)

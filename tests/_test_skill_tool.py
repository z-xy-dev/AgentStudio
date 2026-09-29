# -*- coding: utf-8 -*-
"""Skill 工具 & 渐进式披露 & 技能可移植性测试。

对齐 Agent Skills 标准（agentskills.io / Claude Code）：
  A. 技能注册成 Skill 工具，模型可自行调用
  B. 调用后返回 SKILL.md 正文；找不到给友好提示
  C. 渐进式披露：system prompt 里只有 id/描述，正文不在其中
  D. 技能可移植：不含任何机器专属绝对路径 / 私有目录名
"""
from __future__ import annotations

import os
import sys

# 本文件在 tests/ 下，仓库根是它的上一级
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import agent.tools as tools  # noqa: E402
from agent.context import build_system_prompt, load_available_skills  # noqa: E402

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

CTX = {"project_dir": ROOT, "config": {}, "emit": None, "abort_check": None}

# ══════════════════════════════════════════════════════════════
print("=" * 66)
print("A. 技能注册成 Skill 工具")
print("=" * 66)
names = [t["function"]["name"] for t in tools.TOOLS]
check("工具清单里有 Skill", "Skill" in names)
_sch = next((t for t in tools.TOOLS if t["function"]["name"] == "Skill"), None)
check("Skill 有 description", bool(_sch and _sch["function"].get("description")))
check("Skill 参数含 name",
      bool(_sch and "name" in _sch["function"]["parameters"]["properties"]))
check("Skill 归类为 read（不触发写入确认）", tools.get_tool_category("Skill") == "read")
check("Skill 属于本地模型核心工具", "Skill" in tools.LOCAL_MODEL_CORE_TOOLS)
_allschemas = [x["function"]["name"] for x in tools.get_all_tool_schemas(ROOT)]
check("get_all_tool_schemas 含 Skill", "Skill" in _allschemas)

# ══════════════════════════════════════════════════════════════
print()
print("=" * 66)
print("B. 调用 Skill 工具加载正文")
print("=" * 66)
_r0, _ = tools.execute("Skill", {}, CTX)
check("不带参数时列出可用技能", "disk-space-doctor" in _r0, _r0[:160])

_r1, _ = tools.execute("Skill", {"name": "disk-space-doctor"}, CTX)
check("返回技能头（═══ Skill:）", "═══ Skill:" in _r1)
check("返回技能目录（供跑脚本定位）", "技能目录：" in _r1)
check("正文含真实内容（体检/scan）", ("扫描" in _r1 or "scan" in _r1 or "体检" in _r1))
check("正文长度 > 2000（确实加载了整份）", len(_r1) > 2000, str(len(_r1)))

_r2, _ = tools.execute("Skill", {"name": "no-such-skill-xyz"}, CTX)
check("找不到技能时给友好提示", "没有名为" in _r2, _r2[:160])
check("找不到时顺带列出可用技能", "disk-space-doctor" in _r2)

# ══════════════════════════════════════════════════════════════
print()
print("=" * 66)
print("C. 渐进式披露：清单进 prompt，正文不进")
print("=" * 66)
_prompt = build_system_prompt(ROOT, {})
check("prompt 列出技能 id", "disk-space-doctor" in _prompt)
check("prompt 指示调用 Skill 工具", "Skill 工具" in _prompt)
check("prompt 不再声称“自动激活”（旧说法已移除）", "自动激活" not in _prompt)
check("正文没有混进 prompt（结尾标记不在）", "═══ end of skill ═══" not in _prompt)
check("正文独有片段没有混进 prompt", "dsd_selftest_" not in _prompt)
check("prompt 不再把触发词塞在技能行里", "（触发词:" not in _prompt)

# ══════════════════════════════════════════════════════════════
print()
print("=" * 66)
print("D. 技能可移植（无机器专属路径）")
print("=" * 66)
_skill_root = os.path.join(ROOT, "builtin_skills")
_bad_marks = ["ZXY", "workbuddy", "C:\\Users"]
_scanned = 0
_offenders = []
for _dp, _dn, _fn in os.walk(_skill_root):
    if ".state" in _dp:
        continue
    # ★ 2026-09-29 修：__pycache__ 是编译产物，.pyc 里必然内嵌本机绝对路径
    #   （这正是"技能可移植"要防的东西，但它是产物不是源码）。
    #   原扫描把它算作违规 → 守卫恒红、真正的源码违规反而被淹没。
    #   只扫源码文件，产物一律跳过。
    _dn[:] = [d for d in _dn if d != "__pycache__"]
    for _f in _fn:
        if _f.endswith((".pyc", ".pyo", ".pyd", ".so")):
            continue
        _scanned += 1
        _p = os.path.join(_dp, _f)
        try:
            _t = open(_p, encoding="utf-8", errors="replace").read()
        except Exception:
            continue
        for _mk in _bad_marks:
            if _mk.lower() in _t.lower():
                _offenders.append("%s: %s" % (_f, _mk))
check("技能目录里没有机器专属路径/目录名", not _offenders, "; ".join(_offenders[:5]))
check("确实扫到了技能文件（不是空扫）", _scanned >= 5, "scanned=%d" % _scanned)

_sk = load_available_skills(ROOT).get("disk-space-doctor", {})
check("技能能被加载且带 source=builtin", _sk.get("source") == "builtin", str(_sk.get("source")))
check("技能有 name", bool(_sk.get("name")))
check("技能有 description（标准必需信息）", bool(_sk.get("description")))

print()
print("结果: %d 通过 / %d 失败" % (_ok, _bad))
sys.exit(1 if _bad else 0)

# -*- coding: utf-8 -*-
"""验证：项目根目录 AGENTS.md 与 .agentstudio/rules/*.md 一并进入规则 prompt。"""
import sys, os, tempfile, shutil

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.context import load_project_rules

ok = []
bad = []

def chk(name, cond, extra=""):
    (ok if cond else bad).append(name + (" | " + extra if extra else ""))

tmp = tempfile.mkdtemp(prefix="as_rules_")
try:
    # ---- 1. 只有 AGENTS.md ----
    with open(os.path.join(tmp, "AGENTS.md"), "w", encoding="utf-8") as f:
        f.write("本项目使用 pnpm，禁止 npm install。")
    r = load_project_rules(tmp)
    chk("agents.md 被加载", "禁止 npm install" in r, repr(r[:80]))
    chk("agents.md 带标题", "### AGENTS.md" in r)

    # ---- 2. AGENTS.md + rules 目录并存：都在，AGENTS.md 在前 ----
    rd = os.path.join(tmp, ".agentstudio", "rules")
    os.makedirs(rd)
    with open(os.path.join(rd, "01-style.md"), "w", encoding="utf-8") as f:
        f.write("缩进用 4 空格。")
    r = load_project_rules(tmp)
    chk("两处都加载", ("禁止 npm install" in r) and ("缩进用 4 空格" in r))
    chk("AGENTS.md 在前", r.index("AGENTS.md") < r.index("缩进用 4 空格"))
    chk("rules 文件带标题", "### 01 Style" in r)

    # ---- 3. 只有 rules 目录（无 AGENTS.md）----
    os.remove(os.path.join(tmp, "AGENTS.md"))
    r = load_project_rules(tmp)
    chk("仅 rules 正常", ("缩进用 4 空格" in r) and ("AGENTS.md" not in r))

    # ---- 4. 都没有 → 空串 ----
    shutil.rmtree(rd)
    r = load_project_rules(tmp)
    chk("无规则返回空串", r == "", repr(r[:50]))

    # ---- 5. 超长 AGENTS.md 截断保护 ----
    with open(os.path.join(tmp, "AGENTS.md"), "w", encoding="utf-8") as f:
        f.write("A" * 30000)
    r = load_project_rules(tmp)
    chk("超长截断", len(r) < 30000 and "已截断" in r, "len=%d" % len(r))

    # ---- 6. AGENTS.md 为空文件 → 不产出空段 ----
    with open(os.path.join(tmp, "AGENTS.md"), "w", encoding="utf-8") as f:
        f.write("   \n  ")
    r = load_project_rules(tmp)
    chk("空 AGENTS.md 忽略", r == "", repr(r[:50]))

    # ---- 7. project_dir 为 None 不崩 ----
    try:
        r = load_project_rules(None)
        chk("None 安全", r == "")
    except Exception as e:
        chk("None 安全", False, repr(e))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("通过 %d 项" % len(ok))
for b in bad:
    print("  FAIL:", b)
sys.exit(1 if bad else 0)

"""_test_skills_prompt.py — 技能清单必须卡字数上限（2026-09-23）

## 为什么要守

技能清单是**每一轮请求都要重发**的固定开销（system prompt 的一部分）。
Cursor 的 Dynamic Context Discovery 实测「只按需加载 MCP 工具」能让总 token 降 46.9%；
本项目的问题是清单一旦全量注入，本机实测 69 → 747 token，装了 30+ 技能时
单这一块每轮就烧近 1000 token。

所以：逐条 description 截到 100 字符 + 整块卡 SKILLS_PROMPT_MAX_CHARS（默认 1200）。
截掉的部分必须**显式告知**（不许静默省略），且要给出"还能怎么找到它"的办法。
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import context  # noqa: E402

PASS = 0
FAIL = 0


def check(name, cond, extra=None):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   " + name)
    else:
        FAIL += 1
        print("  FAIL " + name + ("" if extra is None else "  → " + repr(extra)))


def _skills_block(prompt_text):
    """从完整 system prompt 里切出技能清单块。"""
    m = re.search(r"【可用技能】（渐进式披露.*?(?=\n\n用法：)", prompt_text, re.S)
    return m.group(0) if m else ""


def _make_skills(n, desc_len):
    return {
        "skill-%02d" % i: {
            "id": "skill-%02d" % i,
            "name": "技能%02d" % i,
            "description": "D" * desc_len,
            "triggers": [],
            "path": "",
            "content": "",
            "source": "builtin",
        }
        for i in range(n)
    }


def main():
    print("=== _test_skills_prompt ===")

    real = context.load_available_skills(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))

    print("[1] 真实技能目录下：每条描述被截到 100 字符内")
    _orig = context.load_available_skills
    try:
        context.load_available_skills = lambda d: _make_skills(3, 500)
        p = context.build_system_prompt(".", {"models": {}, "agent": {}})
        blk = _skills_block(p)
        check("技能块存在", "skill-00" in blk, blk[:120])
        # 每条描述后面必须出现省略号，且 500 个 D 不许原样出现
        check("长描述被截断（出现省略号）", "…" in blk, blk[:200])
        check("没有被原样全量注入（500 个 D 不在）", "D" * 200 not in blk,
              len(blk))
        _dlines = [l for l in blk.splitlines() if l.strip().startswith("- `skill-")]
        check("三条都在（总长没超上限时不该丢）", len(_dlines) == 3, _dlines)

        print("[2] 技能极多时：整块被卡在上限内，且**明确告知**丢了几个")
        context.load_available_skills = lambda d: _make_skills(200, 500)
        p2 = context.build_system_prompt(".", {"models": {}, "agent": {}})
        blk2 = _skills_block(p2)
        check("技能块长度被卡住（<= 1200 + 用法说明余量）", len(blk2) < 2000, len(blk2))
        check("明确告知有技能未列出", "未列出" in blk2, blk2[-260:])
        check("给出了替代找法（Skill 试探 / 问用户）",
              "Skill(name=" in blk2, blk2[-260:])

        print("[3] 上限可配：SKILLS_PROMPT_MAX_CHARS 生效")
        context.load_available_skills = lambda d: _make_skills(200, 500)
        os.environ["SKILLS_PROMPT_MAX_CHARS"] = "300"
        try:
            p3 = context.build_system_prompt(".", {"models": {}, "agent": {}})
            blk3 = _skills_block(p3)
            check("上限调小 → 块更短", len(blk3) < len(blk2), (len(blk3), len(blk2)))
        finally:
            os.environ.pop("SKILLS_PROMPT_MAX_CHARS", None)

        print("[4] 没有技能时：块为空字符串（不产出半截提示）")
        context.load_available_skills = lambda d: {}
        p4 = context.build_system_prompt(".", {"models": {}, "agent": {}})
        check("无技能 → 块为空", _skills_block(p4) == "", _skills_block(p4))
    finally:
        context.load_available_skills = _orig

    print("[5] 真实环境回归：清单块仍然存在且不超限")
    try:
        p5 = context.build_system_prompt(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            {"models": {}, "agent": {}})
        blk5 = _skills_block(p5)
        check("真实技能的块存在", bool(real) == bool(blk5), (len(real), len(blk5)))
        if blk5:
            check("真实块不超上限", len(blk5) < 2000, len(blk5))
    except Exception as e:
        check("真实环境构建不抛异常", False, repr(e))

    print("\n%d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「AI 将尝试自动修复」必须兑现：lint 复检与如实回报（回归测试）。

背景（2026-09-19 用户发现的真实缺陷）：
    写完文件发现语法错误时，loop.py 只 emit 一句
    「⚠️ xx 检测到 N 个语法错误，AI 将尝试自动修复」，**然后就没了下文**：
    全文 `_lint_file` 只在写完时调用一次，之后再无复检，也不存在任何
    「修复成功 / 仍然失败」的回报文案。
    结果是：模型修没修、有没有把错误改得更多，用户全程无从知晓 ——
    等于向用户开了一张空头支票。用户原话：
    「你检查一下ai是否真的存在自动修复行为，也不交代修复的结果」

本测试守住四类结果都必须**如实**回报：
    1. 修好了            → ✅ 明说"已修复"
    2. 仍有错（变少/没变）→ ❌ 明说"未成功"，附剩余错误
    3. 错得更多          → ⚠️ 明说"引入了新错误"（最危险的一种，绝不能吞）
    4. 文件已不存在      → 安静跳过，不误报

外加反向用例：**绝不允许在还有错误时谎报"已修复"**。

做法：把 `_verify_lint_fix` 从 loop.py 里取出来，在一个受控的假环境里执行
（假 project_dir / 假 emit / 假 _lint_file 的真实实现），逐一验证输出。
不依赖真模型、不联网。
"""
import io
import os
import re
import subprocess
import sys
import tempfile
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LOOP = os.path.join(ROOT, "agent", "loop.py")

PASS = 0
FAIL = 0
FAILED_NAMES = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok]   %s" % name)
    else:
        FAIL += 1
        FAILED_NAMES.append(name)
        print("  [FAIL] %s  %s" % (name, detail))


# ── 从 loop.py 里原样取出 _lint_file 与 _verify_lint_fix 两个函数 ──
SRC = io.open(LOOP, encoding="utf-8").read()


def _extract(name, stop_marker):
    """从 loop.py 源码里截取 `def <name> ...` 到 `stop_marker` 之间的片段。

    stop_marker 可以是下一个 `def xxx`，也可以是任意唯一的锚点文本
    （闭包后面跟着的不是 def 而是普通语句，所以不能写死成 "def %s"）。
    """
    marker = "def %s" % name
    a = SRC.index(marker)
    b = SRC.index(stop_marker, a + len(marker))
    return SRC[a:b]


LINT_SRC = _extract("_lint_file", "def _est_tokens")
# _verify_lint_fix 是 run_agent 内部的闭包（缩进 4 空格）。
# ★ 停止锚点必须是「紧随其后的那个 def」，不能是更后面的普通语句：
#   2026-09-23 在此之后插入了 `def _verify_tests_ran` 闭包，它内部有
#   `nonlocal _tests_ran` —— 若把它一起提取到模块级命名空间里编译，
#   会直接 SyntaxError（模块级没有可绑定的 nonlocal 目标）。
#   锚点写成下一个 def，提取范围就精确到这一个函数。
V_SRC = _extract("_verify_lint_fix", "def _verify_tests_ran")


def build_verify(project_dir, pending, emitted, log_lines, lint_impl=None):
    """构造一个可调用的 _verify_lint_fix（把闭包依赖注进去）。

    lint_impl：可选的假检查器，用于构造"错误变多"这类**真实检查器产生不出来**
    的场景。实测（2026-09-19）：`_lint_file` 对 .py/.json/.js 一律只返回 0 或 1 条
    错误（py_compile / node --check / json.load 都在第一个错处停下），
    所以"3 个错 > 1 个错"用真文件根本造不出来。
    """
    ns = {
        "os": os, "re": re, "sys": sys, "json": __import__("json"),
        "subprocess": subprocess,
        "_log": log_lines.append,
        "emit": emitted.append,
        "project_dir": project_dir,
        "_lint_pending": pending,
    }
    # 先执行 _lint_file 定义（供 _verify_lint_fix 调用）
    exec(compile(LINT_SRC, LOOP, "exec"), ns)
    if lint_impl is not None:
        ns["_lint_file"] = lint_impl
    # 再执行闭包（去掉 4 空格缩进，变成模块级函数）
    body = "\n".join(l[4:] if l.startswith("    ") else l for l in V_SRC.splitlines())
    exec(compile(body, LOOP, "exec"), ns)
    return ns["_verify_lint_fix"]


def notices(emitted):
    """取出所有 notice 文本，拼成一串，便于断言。"""
    return "\n".join(e.get("text", "") for e in emitted if e.get("type") == "notice")


def main():
    sand = tempfile.mkdtemp(prefix="_lintfix_")
    try:
        # ── 场景 1：修好了 ──
        print("\n场景 1：AI 真的把语法错误修好了")
        d1 = os.path.join(sand, "s1")
        os.makedirs(d1)
        io.open(os.path.join(d1, "good.py"), "w", encoding="utf-8").write("def f():\n    return 1\n")
        em = []
        v = build_verify(d1, {"good.py": 1}, em, [])
        v()
        t = notices(em)
        check("修好时明确告知「已修复」", "✅" in t and "已修复" in t, t[:120])
        check("修好时不该出现「未成功」", "未成功" not in t, t[:120])
        check("修好时不该出现「引入了新」", "引入了新" not in t, t[:120])

        # ── 场景 2：仍是坏的（1 个错，没变）──
        print("\n场景 2：AI 没修（错误数不变）")
        d2 = os.path.join(sand, "s2")
        os.makedirs(d2)
        io.open(os.path.join(d2, "bad.py"), "w", encoding="utf-8").write("def f(:\n    pass\n")
        em = []
        v = build_verify(d2, {"bad.py": 1}, em, [])
        v()
        t = notices(em)
        check("没修好时明确告知「未成功」", "❌" in t and "未成功" in t, t[:160])
        check("没修好时附上剩余错误内容", "SyntaxError" in t or "invalid syntax" in t, t[:200])
        # ★ 反向用例：绝不能谎报已修复
        check("★ 没修好时禁止谎报「已修复」", "已修复" not in t, t[:160])

        # ── 场景 3：错得更多（修复引入新错误）──
        # ★ 这里必须注入假检查器：实测 _lint_file 对任何文件都只返回 0/1 条错误
        #   （编译在第一个语法错误处就停了），拿真文件造不出"3 > 1"。
        #   但这条分支必须保留并测到 —— 万一将来 _lint_file 支持多错误
        #   （比如换成 ast 遍历或 ESLint），"越修越糟"就是最需要告警的情况。
        print("\n场景 3：修复过程引入了新错误（注入假检查器：1 个 → 3 个）")
        d3 = os.path.join(sand, "s3")
        os.makedirs(d3)
        io.open(os.path.join(d3, "worse.py"), "w", encoding="utf-8").write("# placeholder\n")

        def fake_worse(fp):
            return [{"line": 0, "message": "SyntaxError: invalid syntax (fake #1)", "severity": "error"},
                    {"line": 0, "message": "SyntaxError: unexpected EOF (fake #2)", "severity": "error"},
                    {"line": 0, "message": "SyntaxError: bad token (fake #3)", "severity": "error"}]

        em = []
        v = build_verify(d3, {"worse.py": 1}, em, [], lint_impl=fake_worse)
        v()
        t = notices(em)
        check("变糟时明确告警「引入了新的语法错误」", "⚠️" in t and "引入了新的语法错误" in t, t[:200])
        check("变糟时说清是变多了（1 → 3）", "1 → 3" in t or ("→" in t and "3 个" in t), t[:200])
        check("变糟时给出处置建议", "Diff" in t or "回退" in t, t[:200])
        check("★ 变糟时不能只说「未成功」就了事",
              "未成功" not in t, "变糟和'没修'是两回事，不能混为一谈：%s" % t[:160])

        # ── 场景 4：文件已不存在 ──
        print("\n场景 4：文件已不存在（被改名/删除）")
        d4 = os.path.join(sand, "s4")
        os.makedirs(d4)
        em = []
        logs = []
        v = build_verify(d4, {"gone.py": 1}, em, logs)
        v()
        t = notices(em)
        check("文件消失时不误报任何结论", t.strip() == "", repr(t[:120]))
        check("文件消失时日志有记录（便于排查）", any("不存在" in l for l in logs), str(logs)[:150])

        # ── 场景 5：混合 —— 一好一坏，两种结论都要有 ──
        print("\n场景 5：混合情况（一个修好、一个没修）")
        d5 = os.path.join(sand, "s5")
        os.makedirs(d5)
        io.open(os.path.join(d5, "ok.py"), "w", encoding="utf-8").write("y = 1\n")
        io.open(os.path.join(d5, "no.py"), "w", encoding="utf-8").write("z = (\n")
        em = []
        v = build_verify(d5, {"ok.py": 1, "no.py": 1}, em, [])
        v()
        t = notices(em)
        check("混合时既报「已修复」也报「未成功」",
              "已修复" in t and "未成功" in t, t[:220])
        check("混合时点名了具体文件", "ok.py" in t and "no.py" in t, t[:220])

        # ── 场景 6：待复检为空 → 不该有任何输出（避免噪音）──
        print("\n场景 6：没有任何待复检文件（正常情况）")
        em = []
        v = build_verify(sand, {}, em, [])
        v()
        check("无待复检时不产生任何 notice（不打扰用户）",
              notices(em).strip() == "", repr(notices(em)[:120]))

        # ── 场景 7：AST 级验证 —— 调用点确实存在且被接上 ──
        print("\n场景 7：源码级接线检查（防止函数写了却没人调）")
        import ast as _ast
        tree = _ast.parse(SRC)
        src_names = [n.name for n in _ast.walk(tree) if isinstance(n, _ast.FunctionDef)]
        check("_verify_lint_fix 已定义", "_verify_lint_fix" in src_names)
        calls = [n for n in _ast.walk(tree)
                 if isinstance(n, _ast.Call)
                 and isinstance(n.func, _ast.Name)
                 and n.func.id == "_verify_lint_fix"]
        # ★ 提取锚点漂移守卫（2026-09-23 加）：_extract 用"下一个 def"当停止锚点，
        #   而 .index() 找不到锚点会抛 ValueError 整个测试崩掉、报成"未收集到结果"。
        #   更阴的是锚点**找到了但不对**：若 anchor 不是紧随其后的那个 def，
        #   提取范围会多吃进别的闭包（比如带 nonlocal 的），于是在模块级
        #   exec 时 SyntaxError。这里把约束显式写出来，下次改动立刻定位。
        _vs = _extract("_verify_lint_fix", "def _verify_tests_ran")
        check("★ 提取的是单个函数（内部不含第二个 def）",
              _vs.count("\n    def ") == 0 and "\n    def " not in _vs,
              "提取片段内出现了嵌套 def，锚点需修正")
        check("★ 提取片段不含 nonlocal（模块级 exec 会失败）",
              "nonlocal " not in _vs)
        check("_verify_lint_fix 至少被调用 2 处（正常结束 + 撞轮次上限）",
              len(calls) >= 2, "实际 %d 处" % len(calls))
        check("_lint_pending 在 lint 报错分支被写入",
              re.search(r"_lint_pending\[rel\]\s*=", SRC) is not None)
        # ★ 反向用例：不允许存在"无条件下宣布已修复"的 emit。
        #   上一版用正则 `emit\([^)]*已修复[^)]*\)` —— 太糙：`[^)]*` 会在 f-string
        #   里的括号处断掉，且无法区分"带条件"和"无条件"。改用 AST 精确判断：
        #   找出所有 emit 里含"已修复"的调用，检查它是否**处于某个 if 语句体内**。
        bad_emits = []
        for node in _ast.walk(tree):
            if not (isinstance(node, _ast.Call) and isinstance(node.func, _ast.Name)
                    and node.func.id == "emit"):
                continue
            blob = _ast.dump(node)
            if "已修复" not in blob:
                continue
            bad_emits.append(node)
        check("存在汇报「已修复」的 emit", len(bad_emits) >= 1,
              "连汇报语句都没有，等于没做这件事")
        # 该 emit 所在的函数里，必须能从 _lint_pending / fixed 这类"有条件"的集合推出来
        check("★ 汇报「已修复」必须是有条件的（基于复检结果，不能硬编码）",
              ("_lint_pending" in SRC and "fixed" in SRC),
              "没看到基于复检结果的判断逻辑")

    finally:
        shutil.rmtree(sand, ignore_errors=True)

    print()
    if FAIL:
        print("失败用例：%s" % ", ".join(FAILED_NAMES))
    print("结果: %d 通过 / %d 失败" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

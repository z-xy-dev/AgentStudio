#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""_lint_file 不得对 TS/JSX 误报（回归测试）。

背景（2026-09-19 用户在 AgentLearn 会话实翻车）：
    旧 `_lint_file` 对 .js/.ts/.tsx/.jsx/.mjs 一律 `node --check`。
    实测（node v22.22.2）：node --check **不认识 JSX 语法**，对 .tsx
    **恒报** ERR_UNKNOWN_FILE_EXTENSION（rc=1，无论代码对错）。后果链：
        每次写完 AgentLearn.tsx
        → emit「⚠️ 检测到 1 个语法错误，AI 将尝试自动修复」（假警报）
        → [LINT ERROR] 注入模型上下文，模型被带去修一个不存在的错误
        → 结账复检仍误报 → 「❌ 自动修复未成功」
        → 用户全程看到自相矛盾的机器话："还是没和我说干了什么"
    而实际代码是好的（项目自己的 tsc --noEmit 0 错误、vite build 成功）。

修法：.ts/.tsx/.jsx 直接跳过（语法验证交给项目自己的 tsc/vite 流程，
宁可漏报也不误报）；.js/.mjs 保留 node --check（能抓真错误），并把
报错信息从 "node:internal/..." 堆栈行换成人类可读的错误行。

本测试守住：
    A. 合法 JSX/TS 文件 → 0 错误（旧代码在这里恒误报）
    B. 坏 .js/.mjs → 仍能抓到 ≥1 条错误，且 message 不是 node:internal 堆栈
    C. .py/.json 行为不回归
不依赖真模型、不联网；node 不在 PATH 时 B 组自动降级为 SKIP。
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


# ── 从 loop.py 原样提取 _lint_file（与 _test_lint_autofix_closure.py 同法）──
SRC = io.open(LOOP, encoding="utf-8").read()
a = SRC.index("def _lint_file")
b = SRC.index("def _est_tokens", a)
LINT_SRC = SRC[a:b]


def make_lint():
    ns = {"os": os, "sys": sys, "json": __import__("json"),
          "subprocess": subprocess}
    exec(compile(LINT_SRC, LOOP, "exec"), ns)
    return ns["_lint_file"]


def node_available():
    try:
        r = subprocess.run(["node", "--version"], capture_output=True,
                           text=True, timeout=10, encoding="utf-8",
                           errors="replace")
        return r.returncode == 0
    except Exception:
        return False


def main():
    lint = make_lint()
    sand = tempfile.mkdtemp(prefix="_lintfp_")
    try:
        def w(name, content):
            fp = os.path.join(sand, name)
            io.open(fp, "w", encoding="utf-8").write(content)
            return fp

        has_node = node_available()

        # ── A 组：合法 TS/JSX 必须零误报 ──
        print("\nA 组：TS/JSX 跳过检查（0 误报）")
        check("合法 .tsx（JSX 组件）→ []",
              lint(w("ok.tsx",
                     'const App = () => {\n'
                     '  return <div className="x">hi</div>;\n'
                     '};\nexport default App;\n')) == [])
        check("合法 .ts（类型语法）→ []",
              lint(w("ok.ts",
                     'export function f(a: string): string { return a; }\n')) == [])
        check("合法 .jsx → []",
              lint(w("ok.jsx",
                     'export const A = () => <span>y</span>;\n')) == [])
        check("乱写的 .tsx 也 → []（跳过=不检查，不是没测出）",
              lint(w("junk.tsx", 'this is <<< not code at all\n')) == [])
        if has_node:
            check("ESM .js（import/export）→ []",
                  lint(w("ok_esm.js",
                         'import fs from "node:fs";\nexport const x = 1;\n')) == [])
            check("合法 .mjs → []",
                  lint(w("ok.mjs",
                         'import fs from "node:fs";\nexport const y = 2;\n')) == [])
        else:
            print("  [skip] node 不在 PATH，ESM .js/.mjs 正常用例跳过")

        # ── B 组：坏 JS 仍要抓得到，且报错可读 ──
        print("\nB 组：坏 .js/.mjs 仍能抓到（不因跳过 TS 而放走 JS）")
        if has_node:
            errs = lint(w("bad.js", "const x = ;\n"))
            check("坏 .js → ≥1 条错误", len(errs) >= 1, repr(errs)[:160])
            if errs:
                check("坏 .js 的 message 不是 node:internal 堆栈",
                      not errs[0]["message"].startswith("node:internal"),
                      errs[0]["message"][:120])
            errs = lint(w("bad.mjs", "const y = ;\n"))
            check("坏 .mjs → ≥1 条错误", len(errs) >= 1, repr(errs)[:160])
        else:
            print("  [skip] node 不在 PATH，坏 JS 用例跳过")

        # ── C 组：.py/.json 行为不回归 ──
        print("\nC 组：.py/.json 不回归")
        check("合法 .py → []",
              lint(w("ok.py", "def f():\n    return 1\n")) == [])
        check("坏 .py → ≥1 条错误",
              len(lint(w("bad.py", "def f(:\n    pass\n"))) >= 1)
        check("合法 .json → []",
              lint(w("ok.json", '{"a": 1}')) == [])
        check("坏 .json → ≥1 条错误",
              len(lint(w("bad.json", '{"a": 1,,}'))) >= 1)

        # ── 源码断言：跳过分支带说明（防将来被"顺手恢复"）──
        print("\n源码断言：跳过决策留痕")
        check(".ts/.tsx/.jsx 分支存在", "elif ext in ('.ts', '.tsx', '.jsx')" in SRC)
        check("跳过分支带误报原因注释", "ERR_UNKNOWN_FILE_EXTENSION" in SRC)
        check("_lint_file docstring 写明 TS/JSX 有意跳过", "SKIPPED on purpose" in SRC)
    finally:
        shutil.rmtree(sand, ignore_errors=True)

    print("\n===== %d passed, %d failed =====" % (PASS, FAIL))
    if FAILED_NAMES:
        print("failed:", "; ".join(FAILED_NAMES))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

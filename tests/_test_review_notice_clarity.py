#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""代码审查 / 参数错误通知必须"点名道姓"（回归测试）。

背景（2026-09-19 用户反馈"现在是代码审查那里不明确了"）：
    自动代码审查是**逐文件**跑的（_auto_code_review 对 _turn_edited_files
    每个文件调一次 CodeReview），但进度文案是
    「🔍 正在进行代码审查（quick），约 1 个文件...」——不带文件名。
    一次审 4 个文件 = 4 张一模一样的卡片，用户：
      1. 不知道在审哪个文件；
      2. 没法把"正在进行"和后面的"审查完成/未产出"对上号；
      3. 看到两条一样的卡片以为是重复 bug。
    完成报告同样写「（quick 深度，1 个文件）」不带名。

    另发现工具参数 JSON 解析失败会播**两遍** notice（解析阶段与执行阶段
    各一条、措辞略不同），用户以为是两个问题。

守住三件事：
    A. 单文件审查的进度/完成文案必须带文件名；
    B. loop.py 不得对同一 parse_error 发第二遍 notice；
    C. 非单文件路径（diff/all）仍有进度提示，不因改动而消失。
源码断言为主（文案分支不涉及复杂逻辑），与既有测试风格一致。
"""
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GIT_OPS = os.path.join(ROOT, "agent", "tools", "git_ops.py")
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


GIT = io.open(GIT_OPS, encoding="utf-8").read()
LOOP_SRC = io.open(LOOP, encoding="utf-8").read()


def main():
    print("\nA 组：审查文案点名文件")
    check("单文件进度文案带文件名（正在审查 {file}）",
          'f"🔍 正在审查 {file}（{depth} 深度）…"' in GIT,
          "git_ops.py 缺少带文件名的进度文案")
    check("进度文案分支以 scope/file 判断",
          'if scope == "file" and file:' in GIT)
    check("完成报告标签带文件名（_label）",
          "_label = file if (scope == \"file\" and file)" in GIT
          and "_label}）：\\n\\n{result}" in GIT)
    check("旧的无名进度文案已移除",
          'f"🔍 正在进行代码审查（{depth}），约 {files_count} 个文件..."' not in GIT)

    print("\nB 组：parse_error 只播一遍")
    check("执行阶段的重复 notice 已删除",
          "因参数格式错误已跳过执行" not in LOOP_SRC)
    check("解析阶段的通知仍在（保留信息更全的那条）",
          "参数 JSON 格式不正确" in LOOP_SRC)
    check("解析阶段通知带截断提示",
          "请检查参数是否被截断" in LOOP_SRC)

    print("\nC 组：非单文件路径仍有进度提示")
    check("diff/all 路径的进度文案存在",
          "涉及约 {files_count} 个文件..." in GIT)

    print("\n===== %d passed, %d failed =====" % (PASS, FAIL))
    if FAILED_NAMES:
        print("failed:", "; ".join(FAILED_NAMES))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

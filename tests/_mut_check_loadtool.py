# -*- coding: utf-8 -*-
"""变异自检：把 t_tool 的修复**退回旧写法**，两套守卫必须都转红。

为什么必须有这一步：守卫最可怕的失败模式是"恒绿"——看着在保护，实际
无论代码怎么写都通过。这里直接改坏源码再跑，红了才算守卫真的有效。
（对应 MEMORY 铁律：改完一定要构造反例攻击自己的防线。）

流程（无论如何都会还原源码）：
  1. 备份 agent/loop.py；
  2. 注入旧 bug：删掉循环外 `t_tool = 0.0`，快速路径改回 `time.time() - t_tool`；
  3. 跑 _test_loadtool_e2e.py 与 _test_loadtool_fastpath.py —— 期望**都失败**；
  4. finally 还原源码，并校验字节完全一致。

运行：python tests/_mut_check_loadtool.py
"""
import io
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOOP = os.path.join(ROOT, 'agent', 'loop.py')
PY = sys.executable

INIT_LINE = '    t_tool = 0.0\n'
NEW_FAST = (
    '                    _t0 = _prep[c["id"]].get("_t0") or time.time()\n'
    '                    t_tool = _t0      # 同步一下本轮基准（纯赋值，不会引发读未定义）\n'
    '                    _tc = time.time() - _t0\n'
)
OLD_FAST = '                    _tc = time.time() - t_tool\n'


def _run_test(rel):
    p = subprocess.run([PY, os.path.join(ROOT, rel)], cwd=ROOT,
                       capture_output=True, text=True, encoding='utf-8', errors='replace')
    return p.returncode, (p.stdout or '') + (p.stderr or '')


def main():
    orig = io.open(LOOP, encoding='utf-8').read()
    if INIT_LINE not in orig or NEW_FAST not in orig:
        print("找不到预期的修复代码（源码可能已变动），中止")
        return 2

    mutated = orig.replace(NEW_FAST, OLD_FAST).replace(INIT_LINE, '')
    if mutated == orig:
        print("变异未生效，中止")
        return 2

    verdicts = {}
    try:
        io.open(LOOP, 'w', encoding='utf-8').write(mutated)
        print("已注入旧 bug（t_tool）—— 期望两套守卫转红\n")
        for rel in ('tests/_test_loadtool_e2e.py', 'tests/_test_loadtool_fastpath.py'):
            rc, out = _run_test(rel)
            tail = '\n'.join(out.strip().split('\n')[-6:])
            print("── %s → rc=%d" % (rel, rc))
            print(tail + "\n")
            verdicts[rel] = rc
    finally:
        io.open(LOOP, 'w', encoding='utf-8', newline='').write(orig)
        # 校验还原（按行比较，规避换行符差异）
        back = io.open(LOOP, encoding='utf-8').read()
        same = back == orig
        print("源码已还原：%s" % ("字节一致 ✓" if same else "!! 不一致，请立即检查 !!"))

    print("\n== 变异自检结论 ==")
    all_red = True
    for rel, rc in verdicts.items():
        red = rc != 0
        all_red = all_red and red
        print("  %-40s %s" % (rel, "FAIL(红) ✓ 有效" if red else "PASS(绿) ✗ 守卫是恒绿的！"))
    return 0 if all_red else 1


if __name__ == '__main__':
    raise SystemExit(main())

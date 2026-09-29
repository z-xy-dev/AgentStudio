"""守卫：AgentStudio 主循环里"分支早于赋值就读局部变量"必须为 0（否则整轮打崩）。

已修的两个同类真实 bug（都是主人截图看到的那个红叉）：
  1. `t_tool` —— LoadTool 是懒加载元工具，走**快速路径**：在 `emit(running)`
     和正常路径的 `t_tool = time.time()` **之前**就算耗时并 `continue`。
     旧代码在这里读 `t_tool` → 只要模型调一次 LoadTool，整轮 UnboundLocalError，
     前端只剩一张工具卡片 + 红叉，没有总结也没有可用错误信息。
  2. `_overhead` —— history 压缩块读 `_overhead` 算 `_hist_cap`，而它在本行
     **之后**才赋值 → UnboundLocalError 被 `except Exception` 吞成 `_hist_cap=0`，
     那个"历史最多占多少预算"的 clamp 静默失效。

守卫分五层（互相独立，任何一层失效都能暴露）：
  A. 静态不变量（AST + 作用域感知）—— 主循环函数**自己作用域**内不允许"先读后写"。
     ★ 必须跳过嵌套函数/lambda/类，否则形参与闭包变量会变成一堆误报。
  B. 行为复现 —— 从 loop.py **原样**抽快速路径块，放进一个**没有**预置
     `t_tool` 的合成函数里跑：跑通才说明修复有效。
  C. 变异自检 —— 把 B 的源码改回"读 t_tool"的旧写法，必须**真的**抛
     UnboundLocalError 且点名 t_tool。保证 B 不是恒绿的假守卫。
  D. 防御分支 —— `_t0` 缺失时退化成"耗时≈0"，不能把整轮打崩。
  E. 预处理校验 —— LoadTool 预处理必须记下 `_t0`，否则 D 的真实耗时无从谈起。
  F. `_overhead` 专项钉死（主循环里读的每个"以后才赋值"的名字都要先写后读）。

运行：python tests/_test_loadtool_fastpath.py
"""
import ast
import importlib.util
import io
import os
import sys
import textwrap
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LOOP_PY = os.path.join(ROOT, 'agent', 'loop.py')

# 复用作用域感知扫描器（同一套判据，避免两处各写一遍）
_spec = importlib.util.spec_from_file_location(
    "_fui", os.path.join(HERE, '_find_unbound_in_loop.py'))
fui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fui)

PASS = []
FAIL = []


def ok(name, detail=''):
    PASS.append(name)
    print("  [PASS] %s %s" % (name, detail))


def bad(name, detail=''):
    FAIL.append(name)
    print("  [FAIL] %s %s" % (name, detail))


def check(cond, name, detail=''):
    (ok if cond else bad)(name, detail)


def _src_lines():
    return io.open(LOOP_PY, encoding='utf-8').read().split('\n')


def _src_text():
    return io.open(LOOP_PY, encoding='utf-8').read()


# ════════════════════════════════════════════════════════════════
# A. 静态不变量（作用域感知）
# ════════════════════════════════════════════════════════════════
def test_a_no_read_before_write():
    print("\n== A. 主循环裸名：必须先写后读 ==")
    res = fui.analyze(_src_text())
    check(res is not None, 'A1', '定位到主循环函数')
    if res is None:
        return
    check(not res['violations'], 'A2',
          '无"先读后写"裸名' if not res['violations']
          else '违规（会 UnboundLocalError）: %s' % res['violations'])

    # A2b 扫描器自检：喂一个**已知有 bug** 的合成源码，必须被抓到。
    #      （证明 A2 不是恒绿——审查代码的人最怕"守卫永远绿"。）
    buggy = textwrap.dedent('''
        def f(x):
            if x:
                return y          # ← 这里读 y，而 y 在下面才赋值 → 真 bug
            y = 1
            return y
    ''')
    rb = fui.analyze(buggy, attr='y')
    check(rb is not None and any(v[0] == 'y' for v in rb['violations']),
          'A2b', '扫描器自检：合成 bug 被正确标记为违规')

    # A2c 扫描器自检：嵌套函数的形参不能误报（否则守卫恒红）。
    nested = textwrap.dedent('''
        def f(v):
            def helper(p):
                return p + 1
            return helper(v)
    ''')
    rn = fui.analyze(nested, attr='helper')
    check(rn is not None and not rn['violations'],
          'A2c', '扫描器自检：嵌套函数形参不误报')

    # A3：t_tool 必须在 while 主循环**之外**就有初始值
    fn = res['func']
    while_line = None
    for n in ast.walk(fn):
        if isinstance(n, ast.While):
            seg = ast.get_source_segment(_src_text(), n) or ''
            if 'max_turns' in seg:
                while_line = n.lineno
                break
    check(while_line is not None, 'A4', '定位到 while 主循环（L%s）' % while_line)
    if while_line is None:
        return
    pre = [ln for ln in res['stores'].get('t_tool', []) if ln < while_line]
    check(bool(pre), 'A3',
          't_tool 在 while(L%d) 之前已初始化 @L%s' % (while_line, pre) if pre
          else 't_tool 在 while 之前**没有**初始化 → 会 UnboundLocalError')

    # A6：快速路径里**不许读** t_tool（只允许赋值）
    block = _extract_fastpath_block()
    check(block is not None, 'A5', '能抽出 LoadTool 快速路径代码块')
    if not block:
        return
    reads = _names_read_in(block, 't_tool')
    check(not reads, 'A6',
          '快速路径不读 t_tool' if not reads
          else '快速路径仍读 t_tool（块内第 %s 行）' % reads)

    # A7 变异自检：把快速路径改回旧写法（读 t_tool），A6 的检查必须转红。
    mutated = block.replace('time.time() - _t0', 'time.time() - t_tool')
    check(mutated != block, 'A7', '成功构造旧写法（读 t_tool）')
    if mutated != block:
        reads_m = _names_read_in(mutated, 't_tool')
        check(bool(reads_m), 'A8',
              '变异体里检查**确实**报出 t_tool 读取（A6 非恒绿）')


def _names_read_in(src, name):
    """返回 src 里 name 被**读取**（非赋值）的行号列表。"""
    reads = []
    for n in ast.walk(ast.parse(textwrap.dedent(src))):
        if isinstance(n, ast.Name) and n.id == name and not isinstance(n.ctx, ast.Store):
            reads.append(n.lineno)
    return reads


# ════════════════════════════════════════════════════════════════
# 抽取快速路径块（原样，不硬编码行号）
# ════════════════════════════════════════════════════════════════
def _extract_fastpath_block():
    """按**语义边界**抽出 `_lr = ...` + `if _lr is not None: ... continue` 整块。

    ★ 起点必须是 `_lr = _prep[...].get("_loadtool_result")` —— 从 `if _lr ...`
    开始的话块里引用了未定义的 `_lr`，探针直接 NameError（首次实现的坑）。
    不写死行号：前面加几行注释也不会让抽取错位。
    """
    lines = _src_lines()
    if_idx = None
    for i, ln in enumerate(lines):
        if ln.strip() == 'if _lr is not None:':
            if_idx = i
            break
    if if_idx is None:
        return None
    indent = len(lines[if_idx]) - len(lines[if_idx].lstrip())
    # 起点往前找同一缩进的 `_lr = ...` 赋值行（让块自洽）
    start = if_idx
    for j in range(if_idx - 1, max(if_idx - 4, -1), -1):
        ln = lines[j]
        cur = len(ln) - len(ln.lstrip())
        if ln.strip().startswith('_lr = ') and cur == indent:
            start = j
            break
    # 终点：if 体内（缩进更深）的 continue
    body_indent = indent + 4
    end = None
    for j in range(if_idx + 1, len(lines)):
        ln = lines[j]
        cur = len(ln) - len(ln.lstrip())
        if ln.strip() == 'continue' and cur == body_indent:
            end = j
            break
    if end is None:
        return None
    return '\n'.join(lines[start:end + 1])


def _build_probe(block_src, params):
    """把抽出来的块包进一个**没有**预置 t_tool 的合成函数。

    末尾的 `continue` 换成探针——exec 里裸 continue 不在循环中会报
    "not properly in loop"（MEMORY 记过的坑）。探针保持原缩进，这样
    "只有走进 if 分支才 hit" 的语义不被破坏。
    """
    ded = textwrap.dedent(block_src)
    out = []
    for ln in ded.split('\n'):
        if not ln.strip():
            out.append(ln)
            continue
        new = '    ' + ln
        if ln.strip() == 'continue':
            ind = ' ' * (len(new) - len(new.lstrip()))
            out.append(ind + '_hit()')
            out.append(ind + 'return "ok"')
        else:
            out.append(new)
    header = 'def _probe(%s):\n' % ', '.join(params)
    return header + '\n'.join(out) + '\n'


def _run_probe(block_src, prep_entry, c_entry, hit_sink):
    params = ['_prep', 'c', 'name', 'emit', 'truncate_tool_output',
              'tool_out_max', 'messages', 'produced', 'time', '_hit']
    src = _build_probe(block_src, params)
    ns = {}
    exec(compile(src, '<fastpath-probe>', 'exec'), ns)
    probe = ns['_probe']

    emitted = []

    def emit(ev):
        emitted.append(ev)

    def _hit():
        hit_sink.append(1)

    def trunc(s, n):
        return s[:n]

    messages, produced = [], []
    rc = probe(prep_entry, c_entry, "LoadTool", emit, trunc,
               5000, messages, produced, time, _hit)
    return rc, emitted, messages, produced


# ════════════════════════════════════════════════════════════════
# B. 行为：快速路径在没有预置 t_tool 的函数里能跑通
# ════════════════════════════════════════════════════════════════
def test_b_fastpath_runs():
    print("\n== B. 快速路径实跑（无预置 t_tool）==")
    block = _extract_fastpath_block()
    if not block:
        bad('B0', '抽不到快速路径块')
        return

    hit = []
    prep = {"tc1": {"_loadtool_result": "[LoadTool] ✅ 工具 'X' 已加载。",
                    "_loadtool_status": "done",
                    "_t0": time.time() - 0.25}}
    try:
        rc, emitted, messages, produced = _run_probe(block, prep, {"id": "tc1"}, hit)
    except Exception as e:
        bad('B1', '快速路径抛异常: %s: %s' % (type(e).__name__, e))
        return
    ok('B1', '快速路径跑通，未抛 UnboundLocalError')

    check(hit == [1], 'B2', '走进了 if 分支并命中 continue 探针')
    check(rc == 'ok', 'B2b', '探针返回 ok（说明 continue 被走到）')
    check(len(messages) == 1 and messages[0]['role'] == 'tool',
          'B3', '结果以 tool 消息回填 messages')
    check(len(produced) == 1 and produced[0]['tool_call_id'] == 'tc1',
          'B4', 'produced 也写了同一条 tool_call_id')
    tool_ev = [e for e in emitted if e.get('type') == 'tool']
    check(len(tool_ev) == 1 and tool_ev[0]['status'] == 'done',
          'B5', 'emit 了一条 status=done 的 tool 事件')

    # B6：非 LoadTool（_lr 为 None）时必须**不**走快速路径（探针不触发）
    hit2 = []
    try:
        rc2, _e2, _m2, _p2 = _run_probe(block, {"tc1": {}}, {"id": "tc1"}, hit2)
    except Exception as e:
        bad('B6', '非 LoadTool 路径抛异常: %s: %s' % (type(e).__name__, e))
    else:
        check(hit2 == [] and rc2 is None, 'B6',
              '_lr 为 None 时不走快速路径（直接落到正常执行）')

    # D：耗时必须是真实值（_t0 记得是 0.25 秒前）
    tr = [e for e in emitted if e.get('type') == 'trace']
    check(len(tr) == 1, 'D1', 'emit 了 trace 事件')
    if tr:
        d = tr[0]['trace'].get('duration', 0)
        check(d >= 0.2, 'D2', 'trace duration=%.2fs（真实耗时，不是恒 0）' % d)


# ════════════════════════════════════════════════════════════════
# D3：_t0 缺失时也必须不崩（防御分支）
# ════════════════════════════════════════════════════════════════
def test_d_missing_t0():
    print("\n== D3. _t0 缺失时退化而不崩 ==")
    block = _extract_fastpath_block()
    if not block:
        bad('D3', '抽不到块')
        return
    hit = []
    prep = {"tc1": {"_loadtool_result": "找不到工具", "_loadtool_status": "error"}}
    try:
        rc, emitted, messages, produced = _run_probe(block, prep, {"id": "tc1"}, hit)
    except Exception as e:
        bad('D3', '_t0 缺失时抛异常: %s: %s' % (type(e).__name__, e))
        return
    ok('D3', '_t0 缺失也能跑完（退化成耗时≈0），不崩')
    check(len(messages) == 1, 'D4', '仍然把错误结果回填给了模型')


# ════════════════════════════════════════════════════════════════
# C. 变异自检：改回旧写法必须真的炸（证明 B 不是恒绿）
# ════════════════════════════════════════════════════════════════
def test_c_mutation():
    print("\n== C. 变异自检：改回旧写法必须炸 ==")
    block = _extract_fastpath_block()
    if not block:
        bad('C0', '抽不到块')
        return
    mutated = []
    replaced = False
    for ln in block.split('\n'):
        if ('_t0' in ln and 'get(' in ln and not ln.strip().startswith('#')):
            indent = ln[:len(ln) - len(ln.lstrip())]
            mutated.append(indent + '_t0 = t_tool      # ← 变异：回到 2026-09-30 之前的旧写法')
            replaced = True
        else:
            mutated.append(ln)
    check(replaced, 'C1', '成功把 _t0 那行变异成旧写法')
    if not replaced:
        return
    hit = []
    prep = {"tc1": {"_loadtool_result": "x", "_loadtool_status": "done", "_t0": time.time()}}
    err = None
    try:
        _run_probe('\n'.join(mutated), prep, {"id": "tc1"}, hit)
    except Exception as e:
        err = e
    check(isinstance(err, UnboundLocalError), 'C2',
          '变异体抛出 UnboundLocalError: %s' % (err,))
    check(err is not None and 't_tool' in str(err), 'C3',
          '错误信息点名 t_tool（与主人截图一致）')


# ════════════════════════════════════════════════════════════════
# E. LoadTool 预处理必须记 _t0
# ════════════════════════════════════════════════════════════════
def test_e_prep_records_t0():
    print("\n== E. LoadTool 预处理记录起始时刻 ==")
    lines = _src_lines()
    start = None
    for i, ln in enumerate(lines):
        if ln.strip() == 'if nm != "LoadTool":':
            start = i
            break
    check(start is not None, 'E1', '定位到 LoadTool 预处理循环')
    if start is None:
        return
    # ★ 不能按缩进"变浅就停"来切：这里用的是守卫子句写法
    #   `if nm != "LoadTool":\n    continue`，紧随的 _t0 赋值行缩进与 if 同级，
    #   按缩进切会把它切掉（首次实现的坑）。直接在锚点后的窗口里找即可。
    joined = '\n'.join(lines[start:start + 20])
    check('"_t0"' in joined, 'E2',
          '预处理块里写了 _t0' if '"_t0"' in joined else '预处理块里**没有** _t0 → 耗时恒为 0')


# ════════════════════════════════════════════════════════════════
# F. _overhead 专项：必须在读之前赋值（2026-09-30 第二个同类 bug）
# ════════════════════════════════════════════════════════════════
def test_f_overhead_defined_first():
    print("\n== F. _overhead 先写后读（2026-09-30 修复）==")
    res = fui.analyze(_src_text())
    if res is None:
        bad('F1', '找不到主循环函数')
        return
    rd, wr = res['loads'].get('_overhead', []), res['stores'].get('_overhead', [])
    check(bool(wr), 'F1', '_overhead 有赋值点 @L%s' % (wr or '无'))
    check(bool(rd) and bool(wr) and min(wr) < min(rd), 'F2',
          '首次赋值 L%s 早于首次读取 L%s' % (min(wr) if wr else '?', min(rd) if rd else '?'))


def main():
    print("LoadTool 快速路径 + 先读后写守卫 —— %s" % LOOP_PY)
    test_a_no_read_before_write()
    test_b_fastpath_runs()
    test_d_missing_t0()
    test_c_mutation()
    test_e_prep_records_t0()
    test_f_overhead_defined_first()
    print("\n" + "=" * 56)
    print("通过 %d，失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项: %s" % FAIL)
    print("=" * 56)
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())

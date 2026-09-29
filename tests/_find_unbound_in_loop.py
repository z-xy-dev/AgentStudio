"""静态扫 loop.py 主循环函数：找出**它自己作用域里**"先读后写"的裸名。

背景（这类 bug 在本项目反复出现）：
  - 2026-09-30 `t_tool`：LoadTool 快速路径在 `t_tool = time.time()` 之前就读它
    → 调一次 LoadTool 整轮崩（前端只剩工具卡片 + 红叉）。
  - 2026-09-30 `_overhead`：history 压缩块读 `_overhead`，而它在本行之后才赋值
    → 被 `except Exception` 吞成 `_hist_cap=0`，那个 clamp 静默失效。
两者同源：**函数内某分支早于赋值就读同名局部变量**，Python 一律 UnboundLocalError。

★ 关键实现教训（首次实现踩过的坑）：
  必须**跳过嵌套函数 / lambda / 类的 body**。否则会把
    - 嵌套函数的形参（`emit(ev)`、`_touch_file(p)`、`_stash_notices(produced)`）
    - 闭包变量（`_emit_done` 里读的 `mid`、`_auto_code_review` 里读的 `prov_cfg`）
  当成主函数的局部名 → 一堆误报，守卫变成"恒红"，毫无价值。

判据：对主函数自己作用域里的每个裸名，若它在本作用域**有**赋值（是局部变量），
且 `min(写行号) > min(读行号)` → 嫌疑（读发生在任何一次赋值之前）。

用法：
  python tests/_find_unbound_in_loop.py          # CLI，打印报告；有嫌疑 exit 2
  import _find_unbound_in_loop as fui; fui.analyze()   # 供守卫测试复用
"""
import ast
import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P = os.path.join(ROOT, 'agent', 'loop.py')


def _own_scope_sites(func_node):
    """收集 func_node 自己作用域里的 Name 读/写行号（不进嵌套作用域）。"""
    loads, stores = {}, {}

    class _V(ast.NodeVisitor):
        def visit_Name(self, node):
            d = stores if isinstance(node.ctx, ast.Store) else loads
            d.setdefault(node.id, []).append(node.lineno)

        # 嵌套作用域一律不进（形参/闭包变量属于它们自己，不属于主函数）
        def visit_FunctionDef(self, node):
            pass

        def visit_AsyncFunctionDef(self, node):
            pass

        def visit_Lambda(self, node):
            pass

        def visit_ClassDef(self, node):
            pass

        def visit_ExceptHandler(self, node):
            # `except E as e:` 的 e 是 Store，但它不是 Name 节点（py3 是 str）
            if node.name:
                stores.setdefault(node.name, []).append(node.lineno)
            for st in node.body:
                self.visit(st)

    v = _V()
    for st in func_node.body:
        v.visit(st)
    return loads, stores


def find_target(attr='t_tool', src=None):
    """定位主循环函数（用某个只在它里面出现的名字钉，不依赖函数名）。"""
    src = src if src is not None else io.open(P, encoding='utf-8').read()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for n in ast.walk(node):
                if isinstance(n, ast.Name) and n.id == attr:
                    return node
    return None


def analyze(src=None, attr='t_tool'):
    """返回 dict：func / loads / stores / violations。找不到目标函数返回 None。"""
    src = src if src is not None else io.open(P, encoding='utf-8').read()
    fn = find_target(attr, src)
    if fn is None:
        return None
    loads, stores = _own_scope_sites(fn)
    violations = []
    for name, ls in loads.items():
        st = stores.get(name)
        if not st:
            continue                      # 参数 / 闭包 / 全局 / 内建：不管
        if min(st) > min(ls):
            violations.append((name, min(ls), min(st)))
    return {
        'func': fn,
        'loads': loads,
        'stores': stores,
        'violations': sorted(violations, key=lambda x: x[1]),
    }


def main():
    res = analyze()
    if res is None:
        print("未找到含 t_tool 的主循环函数")
        return 1
    fn = res['func']
    print("目标函数: %s（第 %d 行）" % (fn.name, fn.lineno))

    print("\n== 本作用域内『先读后写』的裸名（UnboundLocalError 嫌疑）==")
    if not res['violations']:
        print("  无（全部先写后读）")
    for name, fl, fs in res['violations']:
        print("  %-22s 首次读 L%-6d 首次写 L%-6d" % (name, fl, fs))

    print("\n== t_tool 专项 ==")
    print("  读:", sorted(res['loads'].get('t_tool', [])))
    print("  写:", sorted(res['stores'].get('t_tool', [])))
    print("\n== _overhead 专项（2026-09-30 修复）==")
    print("  读:", sorted(res['loads'].get('_overhead', [])))
    print("  写:", sorted(res['stores'].get('_overhead', [])))
    return 0 if not res['violations'] else 2


if __name__ == "__main__":
    raise SystemExit(main())

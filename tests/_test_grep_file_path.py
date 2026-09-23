"""_test_grep_file_path.py — Grep 用 path 指向**单个文件**时必须能搜到（2026-09-23）

## 这是预存缺陷，被"工具输出转存"这条链路暴露出来

```python
base = _resolve_or_error(subpath, project_dir, "Grep")
...
for root, dirs, files in os.walk(base):   # ← base 是文件时，os.walk 什么都不产出
```

`os.walk` 只遍历**目录**。传一个文件路径进去，它不会报错、也不会产出该文件，
于是 `Grep(pattern, path="某个文件.txt")` **永远返回「无匹配」**，
哪怕那个文件里明明就有这个字符串。

实测（修复前）：
    Grep('L01500')                          → 命中 `tool_outputs_archive\\a.txt:2`
    Grep('L01500', path='tool_outputs_archive/a.txt') → 「无匹配」

## 为什么这条现在很要紧

"超大工具输出转存为文件"给模型的使用说明就是：
**`Grep` 在该归档文件里定位关键词拿行号 → `Read` 带 offset 精读那一段**。
第一步就卡死，等于转存出去的是一份**取不回来**的文件 ——
第 4 级压缩保下来的信息，模型实际拿不到。

## 顺带确立的边界

点名读取一个具体文件时**不套 ignore 规则**：ignore 的本意是"搜索时别带上产物文件"，
不是"禁止点名读取"。否则 `.gitignore` 类规则会把归档文件锁死。
"""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.tools.fs import _grep  # noqa: E402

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


def build_tree():
    d = tempfile.mkdtemp(prefix="_tmp_grepfile_")
    os.makedirs(os.path.join(d, "pkg"), exist_ok=True)
    os.makedirs(os.path.join(d, "ignored_dir"), exist_ok=True)
    with open(os.path.join(d, "a.py"), "w", encoding="utf-8") as f:
        f.write("import os\nNEEDLE_AAA = 1\nmore\n")
    with open(os.path.join(d, "pkg", "b.py"), "w", encoding="utf-8") as f:
        f.write("NEEDLE_AAA = 2\n")
    with open(os.path.join(d, "ignored_dir", "c.txt"), "w", encoding="utf-8") as f:
        f.write("NEEDLE_AAA = 3\n")
    # 模拟"被 ignore 规则覆盖的目录"（与 .agentstudio/ 的情形同构）
    with open(os.path.join(d, ".gitignore"), "w", encoding="utf-8") as f:
        f.write("ignored_dir/\n")
    return d


def main():
    print("=== _test_grep_file_path ===")

    d = build_tree()
    try:
        print("[1] 全项目搜索：既有行为不变（两个可搜到的文件都命中）")
        all_hit = _grep("NEEDLE_AAA", None, None, d)
        check("命中 a.py", "a.py" in all_hit.replace("\\", "/"), all_hit[:200])
        check("命中 pkg/b.py", "b.py" in all_hit, all_hit[:200])
        check("遵守 ignore 规则（ignored_dir 不出现）",
              "c.txt" not in all_hit, all_hit[:300])

        print("[2] ★ path 指向单个文件：必须能搜到（修复前是「无匹配」）")
        one = _grep("NEEDLE_AAA", None, "a.py", d)
        check("单个文件内能命中", "NEEDLE_AAA" in one, one[:200])
        check("带行号（模型可据此 Read）", ":2:" in one.replace("\\", "/"), one[:200])
        nested = _grep("NEEDLE_AAA", None, "pkg/b.py", d)
        check("嵌套路径也能命中", "NEEDLE_AAA" in nested, nested[:200])

        print("[3] 单个文件里确实没有该字符串时：如实说「在 xx 中无匹配」")
        none = _grep("NOT_PRESENT_XYZ", None, "a.py", d)
        check("如实报告无匹配（不假装搜了）",
              "无匹配" in none and "a.py" in none.replace("\\", "/"), none[:200])

        print("[4] 点名读取时不套 ignore 规则（否则归档文件会被规则锁死）")
        named = _grep("NEEDLE_AAA", None, os.path.join("ignored_dir", "c.txt"), d)
        check("★ 被 ignore 的文件也能点名搜到", "NEEDLE_AAA" in named, named[:200])
        # 但"全项目搜索"仍要尊重 ignore（上面 [1] 已断言）→ 说明两者边界清楚

        print("[5] glob 过滤 + 目录路径：既有行为不变")
        only_py = _grep("NEEDLE_AAA", "*.py", "pkg", d)
        check("目录 + glob 过滤正常", "b.py" in only_py, only_py[:200])

        print("[6] 不存在的文件：给出可读错误（不静默成「无匹配」）")
        ghost = _grep("NEEDLE_AAA", None, "no_such_file.py", d)
        check("明确报文件不存在", "不存在" in ghost, ghost[:200])
    finally:
        shutil.rmtree(d, ignore_errors=True)

    print("\n%d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

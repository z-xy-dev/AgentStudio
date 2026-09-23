"""_test_read_archive.py — Read 工具「转存而非静默截断」（2026-09-23）

## 旧实现的三个真缺陷

```python
if len(body) > 12000:
    body = body[:12000] + "\\n... (内容过长已截断)"
```

1. **静默**：模型完全不知道被砍了，于是基于"文件里没有这个函数"做出错误判断。
2. **不可取回**：砍掉的部分没有任何回收路径（重读还是被砍）。
3. **与调用方参数打架**：loop.py 按预算把单条上限放到 30000，这里硬编码 12000
   —— 谁小谁说了算，"调大上限"这个配置对 Read 完全无效。

## 新契约

· 上限从 ctx 的 agent_cfg.tool_output_max_chars 取，与全局口径一致，默认 30000；
· 超限时把**这一段完整内容**转存成文件，返回预览 + 归档相对路径 + 取回方式；
· 归档失败才退回截断，且**明确写清被砍了多少字符**（不许静默）。
"""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.tools.fs import _read  # noqa: E402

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


def make_project(n_lines=3000, line_len=40):
    d = tempfile.mkdtemp(prefix="_tmp_readarch_")
    p = os.path.join(d, "big.py")
    with open(p, "w", encoding="utf-8") as f:
        for i in range(1, n_lines + 1):
            f.write("L%05d %s\n" % (i, "x" * line_len))
    return d, p


def main():
    print("=== _test_read_archive ===")

    # ── [1] 小文件：原样返回，不产生任何归档 ──
    print("[1] 小文件原样返回（不制造无谓归档）")
    d, p = make_project(n_lines=50, line_len=30)
    try:
        out = _read("big.py", d, 1, 2000, None, read_max_chars=30000)
        check("含行号头", "共 50 行" in out, out[:80])
        check("正文都在（第 50 行可见）", "L00050" in out)
        check("没有归档提示", "tool_outputs" not in out)
    finally:
        shutil.rmtree(d, ignore_errors=True)

    # ── [2] 大文件超限：转存 + 给路径 ──
    print("[2] 大文件超限 → 转存为文件并给出取回路径")
    d, p = make_project(n_lines=3000, line_len=40)   # ≈13 万字符
    try:
        out = _read("big.py", d, 1, 3000, None, read_max_chars=20000)
        check("明确写出「没有截断任何内容」", "没有截断任何内容" in out, out[:300])
        # ★ 路径行必须**唯一可解析**：全文只允许出现一次 `完整内容：`
        #   （第一版说明句里也含"完整内容"四字，导致按 startswith 取路径时会
        #    先命中说明行、取到垃圾尾巴 —— 这是本次实测抓到的真缺陷）
        _path_lines = [l for l in out.splitlines() if l.startswith("完整内容：")]
        check("★ 路径行唯一可解析（全文只有一个 `完整内容：` 开头行）",
              len(_path_lines) == 1, _path_lines)
        check("给出完整内容路径", "完整内容：" in out and "tool_outputs_archive/" in out, out[:300])
        check("给出取回方式（Grep）", "Grep" in out)
        check("给出取回方式（offset/limit）", "offset" in out)
        check("仍保留了头尾预览（第 1 行可见）", "L00001" in out)
        check("输出显著小于原文（真的瘦下来了）", len(out) < 130000 * 0.4,
              (len(out), 130000))

        # 落盘文件必须是**这一段完整内容**（中间行也在）
        rel = None
        for line in out.splitlines():
            if line.startswith("完整内容："):
                rel = line.split("：", 1)[1].strip()
                break
        check("能解析出归档相对路径", bool(rel), rel)
        if rel:
            ap = os.path.join(d, rel)
            check("归档文件存在", os.path.isfile(ap), ap)
            raw = open(ap, encoding="utf-8").read()
            check("归档里含中间行（L01500，未被截断）", "L01500" in raw)
            check("归档里含末行", "L03000" in raw)
    finally:
        shutil.rmtree(d, ignore_errors=True)

    # ── [3] limit 只取一小段时不触发归档 ──
    print("[3] limit 只取一小段 → 不触发归档（精准读取不该被转存）")
    d, p = make_project(n_lines=3000, line_len=40)
    try:
        out = _read("big.py", d, 1500, 30, None, read_max_chars=30000)
        check("返回的是那一小段（1500–1529，共 30 行）",
              "L01500" in out and "L01529" in out and "L01530" not in out,
              out[:60])
        check("头部行号范围正确", "显示第 1500–1529 行" in out, out[:60])
        check("没有归档", "tool_outputs" not in out)
    finally:
        shutil.rmtree(d, ignore_errors=True)

    # ── [4] 归档失败 → 退回截断，但必须说清被砍了多少 ──
    print("[4] 归档失败 → 退回截断，且明确告知被砍字符数（不许静默）")
    d, p = make_project(n_lines=3000, line_len=40)
    try:
        from agent import tool_archive
        _orig = tool_archive.store_tool_output
        tool_archive.store_tool_output = lambda *a, **k: None   # 模拟磁盘满 / 权限失败
        try:
            out = _read("big.py", d, 1, 3000, None, read_max_chars=20000)
            check("退回了截断（不再有归档路径）", "tool_outputs" not in out)
            check("明确说明归档失败无法取回", "归档失败" in out and "无法取回" in out, out[-260:])
            check("写清了被截断的字符数", "字符被截断" in out, out[-260:])
            check("给出缩小范围重读的建议", "offset" in out)
        finally:
            tool_archive.store_tool_output = _orig
    finally:
        shutil.rmtree(d, ignore_errors=True)

    # ── [5] 上限可配：read_max_chars 生效（旧版硬编码 12000 的缺陷） ──
    print("[5] 上限可配：read_max_chars 真的生效（旧版硬编码 12000）")
    d, p = make_project(n_lines=3000, line_len=40)
    try:
        small = _read("big.py", d, 1, 3000, None, read_max_chars=5000)
        big = _read("big.py", d, 1, 3000, None, read_max_chars=25000)
        check("小上限输出更小", len(small) < len(big), (len(small), len(big)))
        check("大上限确实超过旧的硬编码 12000", len(big) > 12000, len(big))
    finally:
        shutil.rmtree(d, ignore_errors=True)

    # ── [6] 不存在的文件 / 越权路径：仍是原有错误文本 ──
    print("[6] 错误路径行为不变")
    d, p = make_project(n_lines=10)
    try:
        check("文件不存在 → 原错误文本",
              _read("nope.py", d, 1, 10, None).startswith("[Read] 文件不存在"),
              _read("nope.py", d, 1, 10, None))
    finally:
        shutil.rmtree(d, ignore_errors=True)

    # ── [7] ★ 回归守卫：取回通道必须真的可用（本次实测抓到的真缺陷） ──
    print("[7] ★ 取回通道真的可用：归档路径必须能被 Grep / Read 命中")
    # 背景：归档最初放在 .agentstudio/tool_outputs/，而 .agentstudio/.gitignore
    # 里是 `*` + `!.gitignore` → ignore 规则把该目录下所有内容判为忽略 →
    # _grep 里 `if is_ignored(rel): continue` 直接跳过 → 模型按给的路径去 Grep
    # **永远"无匹配"**，等于我们发了一个取回不了的死链接。
    # 这条测试确保"给的路径"在被 Grep 时真的能搜到东西。
    d, p = make_project(n_lines=3000, line_len=40)
    try:
        out = _read("big.py", d, 1, 3000, None, read_max_chars=20000)
        rel = None
        for line in out.splitlines():
            if line.startswith("完整内容："):
                rel = line.split("：", 1)[1].strip()
                break
        check("拿到归档相对路径", bool(rel), repr(out[:200]))
        if True:
            from agent.tools.fs import _grep, _read as _read_fn
            hit = _grep("L01500", None, rel, d)
            check("★ Grep 能在归档里命中（旧位置在这里会「无匹配」）",
                  "L01500" in hit, hit[:160])
            hit2 = _grep("L01500", None, None, d)     # 全项目搜也应该能命中
            check("★ 全项目 Grep 也能命中归档内容", "L01500" in hit2, hit2[:200])
            # 反向守卫：归档目录**不能**落在 .agentstudio/ 下面
            from agent.ignore import load_ignore
            _ig = load_ignore(d)
            check("★ 归档所在目录不被 ignore 规则吞掉", not _ig(rel), rel)
            # 归档文件开头是页眉（约 10 行元信息），正文在其后。
            # 用 Grep 先定位行号、再 Read 带 offset 精读 —— 这正是给模型的使用说明。
            _ln = None
            for _l in hit.splitlines():
                if "L01500" in _l:
                    try:
                        _ln = int(_l.split(":")[1])
                    except Exception:
                        _ln = None
                    break
            check("Grep 返回了行号（模型可据此 Read）",
                  bool(_ln), {"ln": _ln, "hit_repr": repr(hit)[:200],
                              "rel_repr": repr(rel)[:200]})
            if _ln:
                back = _read_fn(rel, d, _ln, 2, None, read_max_chars=20000)
                check("★ 按 Grep 行号精读归档，取回的就是那段原文",
                      "L01500" in back, back[:160])
    finally:
        shutil.rmtree(d, ignore_errors=True)

    print("\n%d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

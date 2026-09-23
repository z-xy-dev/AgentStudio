# -*- coding: utf-8 -*-
"""repomap（代码库骨架注入）的测试。

═══ 它守的是什么缺陷（2026-09-23）═══

repo map 是"每轮请求都重发"的固定开销 + 会触发 index 构建：
  1. 预算必须卡死 —— 大项目骨架无上限 = 每轮重发一大笔 token；
  2. ignore 规则必须生效 —— node_modules/data 这类目录混进骨架，
     既烧 token 又误导模型（ignore 误吞/漏吞是本项目踩过的坑）；
  3. 失败必须安全退化 —— index 建不起来/文件读不了时返回空串，
     退回"无骨架"旧行为，绝不能让主流程崩。

★ 单因素、最小构造；断言契约（该出现的出现、该拦的拦住、超限截断）。
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import repomap as RM  # noqa: E402

_p = 0
_f = 0


def check(name, cond, extra=""):
    global _p, _f
    if cond:
        _p += 1
        print(f"  ok   {name}")
    else:
        _f += 1
        print(f"  FAIL {name}" + (f" → {extra}" if extra != "" else ""))


def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


# ══════════════════════════════════════════════════════════════════
# 1. extract_symbols：各语言、去重、上限、截断
# ══════════════════════════════════════════════════════════════════

def test_extract():
    print("[1] extract_symbols")
    py = 'import os\n\nclass Foo:\n    def bar(self):\n        pass\n\n' \
         'async def baz():\n    pass\nclass Foo:\n    pass\n'
    names = [n for n, _ in RM.extract_symbols(".py", py)]
    check("py 抽 def/class/async def 且去重",
          names == ["Foo", "bar", "baz"], f"names={names}")

    js = "export default class App {}\nfunction helper() {}\n" \
         "export async function load() {}\nconst x = 1;\n"
    names_js = [n for n, _ in RM.extract_symbols(".js", js)]
    check("js 抽 class/function（含 export/async）",
          names_js == ["App", "helper", "load"], f"names_js={names_js}")

    ts = "export interface Config { a: number }\nenum Mode { A }\nclass S {}\n"
    names_ts = [n for n, _ in RM.extract_symbols(".ts", ts)]
    check("ts 认 interface/enum", names_ts == ["Config", "Mode", "S"], f"names_ts={names_ts}")

    go = "package main\n\nfunc main() {}\nfunc (s *Srv) Start() {}\n"
    names_go = [n for n, _ in RM.extract_symbols(".go", go)]
    check("go 抽 func 含方法", names_go == ["main", "Start"], f"names_go={names_go}")

    many = "\n".join(f"def fn{i}(x): pass" for i in range(30))
    check("单文件符号数有上限", len(RM.extract_symbols(".py", many)) <= RM._MAX_SYMBOLS_PER_FILE)

    mixed = "def _hidden(): pass\ndef _hidden2(): pass\nclass Public:\n    def api(self): pass\n"
    names_mixed = [n for n, _ in RM.extract_symbols(".py", mixed)]
    check("公开符号优先、私有垫底", names_mixed == ["Public", "api", "_hidden", "_hidden2"],
          f"names_mixed={names_mixed}")

    long_line = "def f(" + "x" * 500 + "): pass"
    out = RM.extract_symbols(".py", long_line)
    check("超长签名行截断", out and len(out[0][1]) <= RM._SYMBOL_LINE_CAP + 1)

    check("不支持的语言返回空", RM.extract_symbols(".txt", "hello world") == [])


# ══════════════════════════════════════════════════════════════════
# 2. build_repo_map：契约级（重要度/ignore/预算/开关/安全退化）
# ══════════════════════════════════════════════════════════════════

def test_build():
    print("[2] build_repo_map")
    with tempfile.TemporaryDirectory() as td:
        # a.py 被两个文件 import（应排最前）；util.py 无人引用
        _write(os.path.join(td, "core.py"),
               "class Engine:\n    def start(self): pass\n")
        _write(os.path.join(td, "app.py"),
               "from core import Engine\n\ndef run(): pass\n")
        _write(os.path.join(td, "test_app.py"),
               "from core import Engine\nimport app\n\ndef test_run(): pass\n")
        _write(os.path.join(td, "util.py"), "def lonely(): pass\n")
        # ignore 目录：node_modules 里的东西绝不能进骨架
        _write(os.path.join(td, "node_modules", "pkg", "index.js"),
               "class ShouldNotAppear {}\n")

        mp = RM.build_repo_map(td)
        check("有输出且带标题", mp.startswith("【代码库骨架"))
        check("核心文件进骨架", "core.py" in mp and "Engine" in mp, f"mp={mp[:200]!r}")
        check("import 方向的重要度生效（core 排在 app 之前）",
              mp.index("core.py") < mp.index("app.py"), f"mp={mp[:300]!r}")
        check("node_modules 被 ignore 拦住", "ShouldNotAppear" not in mp and "node_modules" not in mp)

        # 预算卡死：max_chars=200 时输出必须 ≤ 预算 + 标题行
        small = RM.build_repo_map(td, max_chars=200)
        check("预算内截断", len(small) < 200 + 80, f"len={len(small)}")

        # 配置开关：repo_map_enabled=False → 空（零影响退路）
        off = RM.build_repo_map(td, config={"agent": {"repo_map_enabled": False}})
        check("config 可关", off == "")

        # 空项目安全
        with tempfile.TemporaryDirectory() as td2:
            check("空项目返回空串", RM.build_repo_map(td2) == "")

        # 损坏文件（非法 UTF-8）不炸、不进骨架
        with open(os.path.join(td, "bin.py"), "wb") as f:
            f.write(b"\xff\xfe\x00\x01def broken(:\n")
        mp2 = RM.build_repo_map(td)
        check("二进制损坏文件安全跳过", isinstance(mp2, str))

        # 不存在的目录安全退化
        check("不存在目录返回空", RM.build_repo_map(os.path.join(td, "nope")) == "")


def test_context_injection():
    print("[3] context.py 集成（骨架出现在系统提示结构区）")
    from agent import context
    with tempfile.TemporaryDirectory() as td:
        _write(os.path.join(td, "m.py"), "def api(): pass\n")
        cfg = {"models": [{"id": "m", "name": "m", "base_url": "http://x",
                           "api_key": "k"}], "active_model_id": "m"}
        sp = context.build_system_prompt(td, cfg)
        # 契约：骨架里出现 文件名 + 符号名（map 输出的是名字清单，不是原始代码行）
        check("系统提示含骨架区块", "代码库骨架" in sp and "m.py" in sp and "api" in sp)
        # 骨架必须紧跟项目结构概览（缓存前缀考虑：位于尾部动态区）
        check("骨架位于结构概览之后", sp.index("项目结构概览") < sp.index("代码库骨架"))


if __name__ == "__main__":
    test_extract()
    test_build()
    test_context_injection()
    print(f"\n通过 {_p} 项，失败 {_f} 项")
    sys.exit(1 if _f else 0)

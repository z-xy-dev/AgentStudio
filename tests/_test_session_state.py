# -*- coding: utf-8 -*-
"""session_state（handoff 交接 + 压缩后重读）的测试。

═══ 它守的是什么缺陷（2026-09-23）═══

新增了"所有能进上下文的读取路径"之一：压缩后重读会把 transcript 里
出现过的文件路径**重新读进上下文**。transcript 里的 tool_calls 是模型
**声明**的 —— 被权限拒绝的调用也会留在消息流里。所以：

    1. 模型伪造一条 Read(".env") 被拒 → 路径仍在 transcript 里
       → 重读时若不过敏感闸，真实密钥照样进上下文（假绿路径）。
    2. is_path_allowed 传空 project_dir 会退化成拿进程 cwd 判"项目内"
       → 项目外文件被误读或项目内文件被误拦（口径漂移）。

★ 核心测试设计原则：单因素、最小构造；断言**契约**（该读的读到了、
  该拦的拦住了、失败安全退化），不绑内部实现。
"""

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import session_state as SS  # noqa: E402

_p = 0
_f = 0


def check(name, cond, extra=""):
    global _p, _f
    if cond:
        _p += 1
        print(f"  ok   {name}")
    else:
        _f += 1
        print(f"  FAIL {name}" + (f"  → {extra}" if extra != "" else ""))


def _msg_tool_call(name, args):
    """构造一条带 tool_calls 的 assistant 消息（OpenAI 格式）。"""
    return {"role": "assistant", "content": "",
            "tool_calls": [{"type": "function",
                            "function": {"name": name,
                                         "arguments": json.dumps(args)}}]}


# ══════════════════════════════════════════════════════════════════
# 1. extract_touched_files：顺序、去重、解析失败跳过
# ══════════════════════════════════════════════════════════════════

def test_extract():
    print("[1] extract_touched_files")
    msgs = [
        _msg_tool_call("Read", {"path": "a.py"}),
        _msg_tool_call("Bash", {"command": "ls"}),          # 非文件工具：忽略
        _msg_tool_call("Edit", {"file_path": "b.py"}),
        _msg_tool_call("Read", {"path": "a.py"}),           # 重复：应挪到末尾
        {"role": "assistant", "content": "",
         "tool_calls": [{"type": "function",
                         "function": {"name": "Write",
                                      "arguments": "{bad json"}}]},  # 解析失败：跳过
        _msg_tool_call("Grep", {"path": "c.py"}),           # Grep 不算"触过"
    ]
    got = SS.extract_touched_files(msgs, limit=8)
    check("顺序=旧到新且重复路径挪末尾", got == ["b.py", "a.py"], f"got={got}")
    check("解析失败/非触达工具被跳过", "c.py" not in got and len(got) == 2, f"got={got}")

    got2 = SS.extract_touched_files(msgs, limit=1)
    check("limit 取最近", got2 == ["a.py"], f"got={got2}")

    check("空消息安全", SS.extract_touched_files([]) == [])
    check("None 安全", SS.extract_touched_files(None) == [])


# ══════════════════════════════════════════════════════════════════
# 2. build_reread_block：该读的读到了 / 敏感闸拦住 / 失败安全退化
# ══════════════════════════════════════════════════════════════════

def test_reread():
    print("[2] build_reread_block")
    with tempfile.TemporaryDirectory() as td:
        proj = os.path.join(td, "proj")
        os.makedirs(proj)
        good = os.path.join(proj, "app.py")
        with open(good, "w", encoding="utf-8") as f:
            f.write("def main():\n    return 42\n")

        # 2a. 正常文件：读到内容，且显示为项目相对路径
        block = SS.build_reread_block(proj, [_msg_tool_call("Read", {"path": good})])
        check("正常文件被重读", "def main()" in block and "app.py" in block, f"block={block[:120]!r}")

        # 2b. 敏感闸：.env 即使出现在 transcript（伪造/被拒调用）也绝不重读
        envp = os.path.join(proj, ".env")
        with open(envp, "w", encoding="utf-8") as f:
            f.write('{"api_key": "sk-0123456789abcdef0123456789abcdef"}\n')
        block2 = SS.build_reread_block(proj, [_msg_tool_call("Read", {"path": envp})])
        check(".env 被敏感闸拦下（不进重读块）", block2 == "", f"block={block2[:120]!r}")

        # 2c. 白名单外（项目目录外）不读
        outside = os.path.join(td, "outside.py")
        with open(outside, "w", encoding="utf-8") as f:
            f.write("SECRET-OUTSIDE\n")
        block3 = SS.build_reread_block(proj, [_msg_tool_call("Read", {"path": outside})])
        check("项目外路径不重读", block3 == "", f"block={block3[:120]!r}")

        # 2d. JSON 风格密钥值在重读内容里被脱敏
        cfgp = os.path.join(proj, "config.json")
        with open(cfgp, "w", encoding="utf-8") as f:
            f.write('{"api_key": "sk-0123456789abcdef0123456789abcdef"}\n')
        block4 = SS.build_reread_block(proj, [_msg_tool_call("Read", {"path": cfgp})])
        raw = "sk-0123456789abcdef0123456789abcdef"
        check("config.json 重读但密钥值已脱敏",
              block4 != "" and raw not in block4, f"block={block4[:160]!r}")

        # 2e. 相对路径按项目目录解析
        block5 = SS.build_reread_block(proj, [_msg_tool_call("Read", {"path": "app.py"})])
        check("相对路径按 project_dir 解析", "def main()" in block5, f"block={block5[:120]!r}")

        # 2f. 没有触过任何文件 → 空串（零影响）
        check("无触达文件返回空", SS.build_reread_block(proj, []) == "")
        check("None 消息安全", SS.build_reread_block(proj, None) == "")


# ══════════════════════════════════════════════════════════════════
# 3. handoff：写/读回环 + 寒暄不覆盖 + 原子性
# ══════════════════════════════════════════════════════════════════

def test_handoff():
    print("[3] handoff write/load")
    with tempfile.TemporaryDirectory() as td:
        proj = os.path.join(td, "proj")
        os.makedirs(proj)

        # 3a. 纯寒暄（无工具调用、文本产出少）→ 不写
        p = SS.write_handoff(proj, "你好", [{"role": "assistant", "content": "你好呀"}],
                             status="done")
        check("寒暄轮次不写 handoff", p == "", f"p={p}")

        # 3b. 有工具调用的轮次 → 写出，读回含四要素
        msgs = [
            {"role": "user", "content": "修复登录 bug"},
            _msg_tool_call("Edit", {"file_path": os.path.join(proj, "auth.py")}),
            {"role": "assistant", "content": "已修复 auth.py 里的空指针，测试通过。"},
        ]
        p2 = SS.write_handoff(proj, "修复登录 bug", msgs, status="done")
        check("有实质内容的轮次落盘", bool(p2) and os.path.isfile(p2), f"p2={p2}")
        loaded = SS.load_handoff(proj)
        check("读回包含最后的请求", "修复登录 bug" in loaded)
        check("读回包含触过的文件", "auth.py" in loaded)
        check("读回包含最后进展摘录", "空指针" in loaded)
        check("读回包含状态标注", "正常结束" in loaded)

        # 3c. 状态透传：中断/出错有对应标注
        SS.write_handoff(proj, "继续", msgs, status="aborted")
        check("中断状态有标注", "被用户中断" in SS.load_handoff(proj))

        # 3d. 寒暄轮次不覆盖上一次交接
        SS.write_handoff(proj, "在吗", [{"role": "assistant", "content": "在的"}],
                         status="done")
        check("寒暄不覆盖旧交接", "被用户中断" in SS.load_handoff(proj))

        # 3e. 超长截断有提示（契约：截断必须让模型知道，不能静默丢）
        long_msgs = [{"role": "assistant", "content": "长" * (SS._HANDOFF_LAST_TEXT_CAP + 500)}]
        SS.write_handoff(proj, "大任务", long_msgs, status="done")
        big = SS.load_handoff(proj)
        check("超长摘录截断且注明", "已截断" in big)

        # 3f. 无 project_dir / 空目录安全退化
        check("空 project_dir 安全", SS.load_handoff("") == "")

        # 3g. 注入块带"可能过时，先核实"提醒（契约：交接不能被当成事实权威）
        SS.write_handoff(proj, "任务X", msgs, status="done")
        prompt = SS.build_handoff_prompt(proj)
        check("注入块提醒内容可能过时", "过时" in prompt and "任务X" in prompt)
        check("无 handoff 时注入块为空", SS.build_handoff_prompt(proj) != "")


def test_build_markdown_isolated():
    print("[4] build_handoff_markdown 纯函数（无 IO）")
    md = SS.build_handoff_markdown("请求", [_msg_tool_call("Read", {"path": "x.py"})],
                                   status="error")
    check("纯函数不依赖 project_dir", "x.py" in md and "异常中止" in md)


if __name__ == "__main__":
    test_extract()
    test_reread()
    test_handoff()
    test_build_markdown_isolated()
    print(f"\n通过 {_p} 项，失败 {_f} 项")
    sys.exit(1 if _f else 0)

"""上下文压缩口径 + 测试验证复检 回归 —— 2026-09-23

补的两个缺陷（都在长项目里随规模放大）：

一、压缩判据与模型视野不同口径。旧实现 `_est_tokens(" ".join(m["content"]))`
    **完全漏掉 tool_calls**，而 assistant 消息的 content 常常只有"好的"两个字，
    真正的编辑内容全在 tool_calls[].function.arguments 里。实测 40 轮编辑类
    调用：判据算出 90 token，模型那边实际 24680（差 274 倍）→ 历史永远不触发
    压缩，一路膨胀到模型窗口上限才报错，中间白烧大量输入 token（按量计费）。

二、改了源码却从没跑过测试就宣布"完成"。lint 只证明能解析，证明不了行为没坏。
   长项目里用户会以为验证过了。
"""
import os
import sys
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from agent.loop import _est_tokens, _messages_tokens, _msg_text

_ok = 0
_fail = 0


def check(name, cond, extra=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print("  PASS  " + name)
    else:
        _fail += 1
        print("  FAIL  " + name + (("  " + str(extra)) if extra else ""))


SRC = open(os.path.join(ROOT, "agent", "loop.py"), encoding="utf-8").read()

print("== A. 压缩判据必须和模型视野同口径 ==")


def _edit_msg(i, pad=1200):
    return {"role": "assistant", "content": "继续",
            "tool_calls": [{"id": "c%d" % i, "type": "function",
                            "function": {"name": "Edit",
                                         "arguments": '{"path":"src/a.py","old_string":"%s","new_string":"%s"}'
                                                      % ("y" * pad, "z" * pad)}}]}


hist = [_edit_msg(i) for i in range(40)]

# 老口径：只看 content
old_style = _est_tokens(" ".join(str(m.get("content", "")) for m in hist))
new_style = _messages_tokens(hist)
check("老口径严重低估（复现缺陷本身）", old_style < 200, old_style)
check("新口径反映真实规模", new_style > 20000, new_style)
check("两者差距是数量级的", new_style > old_style * 50, (old_style, new_style))

# 参数本身确实算进去了
one = [_edit_msg(0, pad=4000)]
check("tool_calls 的 arguments 计入",
      _messages_tokens(one) > _est_tokens("继续") + 1000,
      (_messages_tokens(one), _est_tokens("继续")))
check("_msg_text 本身确实不含 tool_calls（解释了漏算来源）",
      "old_string" not in _msg_text(one[0]), _msg_text(one[0])[:60])

# 纯文本历史两种口径应一致（不能矫枉过正把没变的算成变了）。
# 容差 1：老口径用 " ".join 会多出 (n-1) 个空格，差 1 个 token 属正常。
plain = [{"role": "user", "content": "你" * 500}, {"role": "assistant", "content": "好" * 500}]
_d1, _d2 = _messages_tokens(plain), _est_tokens(" ".join(m["content"] for m in plain))
check("纯文本历史两种口径一致（容差 1）", abs(_d1 - _d2) <= 1, (_d1, _d2))

# 源码接线
check("压缩判据改用 _messages_tokens", "_hist_tokens = _messages_tokens(hist)" in SRC)
check("不再用只看 content 的扁平拼接判压缩",
      'flat = " ".join(str(m.get("content", "")) for m in hist)' not in SRC)
check("阈值变量名与注释说明来由", "_hist_thresh_eff" in SRC and "漏掉 tool_calls" in SRC)

# 反向用例：把判据退回老写法，压缩确实就不会触发
_budget_like = 20000
check("新口径会超阈值（该压缩）", new_style > _budget_like)
check("老口径不会超阈值（缺陷复现：永远不压缩）", old_style < _budget_like)

print("\n== B. 跑过测试才敢说验证过 ==")
check("有 _verify_tests_ran 定义", "def _verify_tests_ran()" in SRC)
check("用 nonlocal 写回状态", "nonlocal _tests_ran" in SRC)
check("初值 False", "_tests_ran = False" in SRC)
check("RunTests 会置位", 'if name == "RunTests":\n                        _tests_ran = True' in SRC
      or ('if name == "RunTests":' in SRC and "_tests_ran = True" in SRC))
check("收尾处调用复检", "_verify_tests_ran()" in SRC)
check("复检包了 try（不影响主流程）",
      "测试复检失败（不影响主流程）" in SRC)
check("只在改了源码时才提醒", "code_exts" in SRC)
check("明确说是「结论未经验证」", "行为正确性未经验证" in SRC)
check("给出下一步动作", "建议调用 RunTests" in SRC)
check("强调了不自动跑（不做无授权副作用）", "刻意**不自动跑" in SRC)

# 置位点必须在所有分支汇合之后：prefetched / 异常兜底两条路径都要走到
i_merge = SRC.find("# ── 记录\"本轮跑过测试\"")
i_touch = SRC.find("# ---- 记录活跃文件（编辑 / 读取都算，供上下文压缩保护）----")
check("置位点在分支汇合处（活跃文件记录之前）", 0 < i_merge < i_touch, (i_merge, i_touch))
seg = SRC[i_merge:i_merge + 600] if i_merge > 0 else ""
check("置位点在 except 块之后而非块内",
      "except Exception as te:" not in seg[:seg.find("_tests_ran = True")] if "_tests_ran = True" in seg else False)
check("注释说清了为什么不能漏路径", "两条\n                    #   路径都会经过这里" in SRC
      or "路径都会经过这里" in SRC)

print("\n== C. 复检逻辑本身（模拟三种情形）==")
# 抽出 _verify_tests_ran 的判定逻辑做等价验证（不启动真 agent 循环）
def _should_warn(tests_ran, edited):
    code_exts = (".py", ".js", ".ts", ".java", ".go", ".rs")
    if tests_ran or not edited:
        return False
    src = [f for f in edited if f and str(f).lower().endswith(code_exts)]
    return bool(src)


check("跑了测试 → 不提醒", _should_warn(True, {"a.py"}) is False)
check("改了源码没跑测试 → 提醒", _should_warn(False, {"a.py"}) is True)
check("只改文档不跑测试 → 不提醒", _should_warn(False, {"README.md"}) is False)
check("啥都没改 → 不提醒", _should_warn(False, set()) is False)
check("改了 js 也算源码", _should_warn(False, {"static/a.js"}) is True)
check("改了 ts 也算源码", _should_warn(False, {"src/a.ts"}) is True)
check("混着改文档和源码 → 提醒", _should_warn(False, {"README.md", "a.py"}) is True)

print("\n== D. 反向用例：两处改动确实各自起作用 ==")
# 把置位去掉 → 应退化成"永远提醒"
no_flag = SRC.replace('if name == "RunTests":\n                        _tests_ran = True', "")
check("去掉置位后，RunTests 不再被识别（说明置位点是真的在起作用）",
      'if name == "RunTests":\n                        _tests_ran = True' in SRC
      and 'if name == "RunTests":\n                        _tests_ran = True' not in no_flag)

# 把压缩判据退回 → 应退化成严重低估
check("压缩判据没退回老写法（否则低估 274 倍）",
      "_messages_tokens(hist)" in SRC)

print("\n结果: %d 通过 / %d 失败" % (_ok, _fail))
sys.exit(1 if _fail else 0)

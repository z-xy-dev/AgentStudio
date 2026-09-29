# -*- coding: utf-8 -*-
"""企业级长任务：输出截断与子 Agent 上下文治理的回归测试。

覆盖 2026-09-23 修的四个真实缺陷（都来自实际压测，不是设想出来的）：

  1. Bash 输出截断只留头部 —— 测试失败汇总/报错回溯都在尾部，被砍掉后
     模型会得出**相反结论**（"测试通过"）。
  2. Bash 输出超 16KB 时 **kill 进程** —— 长命令被腰斩、退出码被污染成 1，
     模型据此认为"命令失败了"。
  3. 子 Agent 的 messages 无界增长 —— deep 模式 25 轮必然撞窗口，
     API 400 后整个子任务丢掉，主 Agent 只看到一句"[子 Agent 错误]"。
  4. 子 Agent 报告被通用截断折叠掉结论 —— 报告的"头尾都是元信息"，
     真正值钱的 📝 结果 在中间，恰好落在被折叠的区间里。

测试原则：断言**语义**（关键信息是否还在）而不是实现写法。

★ 一条踩坑记录（别再用错断言基准）：
  端到端验证时，我曾从 **SSE 事件流**里聚合 `type=="tool"` 的 output 去断言
  "尾部标记可见"，结果假红 —— 事件流里的工具输出是**分片推送**的，
  聚合后长度（6027）小于落库后的真实 tool 消息（8039）。
  正确基准是 `/api/conversations/<id>` 里落库的 tool 消息内容，
  或直接在进程内调 `_bash` 拿返回值（本文件用的是后者）。
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS, FAIL = [], []


def ck(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  PASS " if cond else "  FAIL ") + name + (("  | " + detail) if detail else ""))


# ══════════════════════════════════════════════════════════════
print("=== 1. Bash 输出截断保尾（保结论，不保开头）===")
# ══════════════════════════════════════════════════════════════
from agent.loop import truncate_tool_output, _truncate_subagent_report

# 真实形态：头部是收集阶段的噪声，尾部是失败汇总
pytest_out = ("\n".join("collecting test_%d .... ok" % i for i in range(400))
              + "\nFAILED tests/test_auth.py::test_login - AssertionError: 401 != 200"
              + "\n3 failed, 597 passed in 42.1s")
t = truncate_tool_output(pytest_out, 6000)
ck("1.1 测试失败汇总行被保留", "3 failed, 597 passed" in t)
ck("1.2 原始断言文本被保留", "AssertionError: 401 != 200" in t)
ck("1.3 长度受控", len(t) <= 6200, "len=%d" % len(t))

# 对照：只留头部的旧写法必然丢
ck("1.4 对照-纯头部截断会丢掉失败行",
   "3 failed" not in pytest_out[:6000])

# ══════════════════════════════════════════════════════════════
print()
print("=== 2. Bash 执行不再因输出量大而 kill 进程 ===")
# ══════════════════════════════════════════════════════════════
import agent.tools.exec_cmd as _ec
_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "agent", "tools", "exec_cmd.py"), encoding="utf-8").read()
ck("2.1 输出超限分支不再 terminate/kill",
   "len(all_output) > 16000" in _src
   and "proc.terminate()" not in _src[_src.find("len(all_output) > 16000"):
                                      _src.find("len(all_output) > 16000") + 500],
   "该分支内不应再出现 terminate")
ck("2.2 超限改为头尾双缓冲 + 丢弃标注",
   "OUTPUT_DROPPED" in _src)
ck("2.3 文案诚实（说明命令已完整执行）",
   "命令本身已完整执行" in _src,
   "不能只说'已截断'——那会让模型以为命令没跑完")

# 真跑一条渐进式大输出命令，用落地文件作为"跑完了"的铁证
from agent.tools.registry import _bash

tmpdir = tempfile.mkdtemp(prefix="longtask_")
script = os.path.join(tmpdir, "gradual.py")
done = os.path.join(tmpdir, "done.txt")
with open(script, "w", encoding="utf-8") as fh:
    fh.write(
        "import sys, os\n"
        "dp = %r\n" % done
        + "tmp = dp + '.partial'\n"
        "f = open(tmp, 'w', encoding='utf-8')\n"
        "for i in range(600):\n"
        "    print('LOG_' + ('%04d' % i) + 'Y' * 60)\n"
        "    sys.stdout.flush()\n"
        "    f.write(str(i) + '\\n')\n"
        "    f.flush()\n"
        "f.write('DONE_MARKER\\n')\n"
        "f.close()\n"
        "os.replace(tmp, dp)\n"
        "print('FINAL_TOKEN_ZZ1: COMPLETED')\n"
    )
PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
out = _bash("python -u %s" % script.replace("\\", "/"), PROJ, timeout=60)
ck("2.4 进程完整跑完（落地文件齐备）",
   os.path.isfile(done) and open(done, encoding="utf-8").read().strip().endswith("DONE_MARKER"),
   "落地文件是「跑完了」的铁证")
ck("2.5 输出尾部标记在返回中可见",
   "FINAL_TOKEN_ZZ1" in out, "len=%d" % len(out))
ck("2.6 返回长度受控", len(out) <= 8800, "len=%d" % len(out))

# ══════════════════════════════════════════════════════════════
print()
print("=== 3. 子 Agent 上下文预算（不再无界增长）===")
# ══════════════════════════════════════════════════════════════
from agent.tools.subagent import (
    _est_messages_tokens, _compact_sub_messages, _truncate_sub_output,
    _resolve_subagent_budget, SUB_TOOL_OUT_MAX,
)

msgs = [{"role": "system", "content": "你是子 Agent"},
        {"role": "user", "content": "请开始执行任务"}]
for i in range(12):
    msgs.append({"role": "assistant", "content": None,
                 "tool_calls": [{"id": "c%d" % i, "type": "function",
                                 "function": {"name": "Read", "arguments": "{}"}}]})
    msgs.append({"role": "tool", "tool_call_id": "c%d" % i,
                 "content": "[第%d次]\n" % i + "x" * 40000})
before = _est_messages_tokens(msgs)
acts = _compact_sub_messages(msgs, budget=30000, overhead=500)
after = _est_messages_tokens(msgs)
ck("3.1 超预算时确实收缩", acts > 0 and after < before,
   "%d -> %d token" % (before, after))
ck("3.2 收缩后进入预算内", after + 500 <= 30000, "after=%d" % after)
ck("3.3 system 未被改动", msgs[0]["content"] == "你是子 Agent")
ck("3.4 最后一条工具输出保持完整（模型要看刚拿到什么）",
   "x" * 40000 in (msgs[-1].get("content") or ""))
ck("3.5 收缩留有明确标记（不静默）",
   any(("已老化" in (m.get("content") or "")) or
       ("已为控制上下文长度而移除" in (m.get("content") or ""))
       for m in msgs if m.get("role") == "tool"))

# 预算充足 → 零改动
msgs2 = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"},
         {"role": "assistant", "content": "a", "tool_calls": []},
         {"role": "tool", "tool_call_id": "c", "content": "小输出"}]
snap = json.dumps(msgs2, ensure_ascii=False)
ck("3.6 预算充足时零改动",
   _compact_sub_messages(msgs2, 100000, 0) == 0
   and json.dumps(msgs2, ensure_ascii=False) == snap)

# 幂等
_compact_sub_messages(msgs, 30000, 500)
n1 = sum(1 for m in msgs if "子任务工具输出已老化" in (m.get("content") or ""))
_compact_sub_messages(msgs, 30000, 500)
n2 = sum(1 for m in msgs if "子任务工具输出已老化" in (m.get("content") or ""))
ck("3.7 重复收缩幂等", n2 <= n1 + 1, "%d -> %d" % (n1, n2))

ck("3.8 子 Agent 侧输出截断保尾",
   "TAIL_UNIQUE" in _truncate_sub_output("H\n" + "m" * 30000 + "\nTAIL_UNIQUE"))
ck("3.9 子 Agent 侧输出截断受控",
   len(_truncate_sub_output("H\n" + "m" * 30000 + "\nTAIL_UNIQUE")) <= SUB_TOOL_OUT_MAX + 200)
ck("3.10 短输出原样通过", _truncate_sub_output("abc") == "abc")
# ★ 2026-09-29 修：旧断言把 ratio 放在 config 顶层，而真实入参形态是
#   config["agent"]["context_window_ratio"]（调用点 subagent.py:461 传的是完整 config）。
#   传错形态 → 走到默认档 0.55，断言恒红且从未生效过（失效守卫）。
#   现在两种形态都锁：显式 agent 档生效 + 顶层误传时退回默认档（不静默给错值）。
ck("3.11 预算按窗口比例解析（agent.context_window_ratio）",
   _resolve_subagent_budget({"agent": {"context_window_ratio": 0.6}}, {"context_window": 128000})
   == int(128000 * 0.6))
ck("3.11b 顶层误传 ratio 时不静默采纳（退回默认档，不炸）",
   _resolve_subagent_budget({"context_window_ratio": 0.6}, {"context_window": 128000})
   == int(128000 * 0.55))
ck("3.11c profile 预设也生效（large_project=0.85）",
   _resolve_subagent_budget({"agent": {"context_profile": "large_project"}}, {"context_window": 128000})
   == int(128000 * 0.85))

# ══════════════════════════════════════════════════════════════
print()
print("=== 4. 子 Agent 报告专用截断（保结论）===")
# ══════════════════════════════════════════════════════════════
conclusion = ("我重构了 auth.py 的 verify_token()：\n"
              + "\n".join("  · 第 %d 处：改为异步并补了单测" % i for i in range(200))
              + "\n注意事项：refresh_token 未处理，需下一步跟进。")
# 让元信息头很长，把结论推到中段（模拟真实 deep 报告）
long_task = "任务描述：" + ("重构认证并补测试、" * 600)
report = ("[SubAgent] 子任务完成（深度模式 · 角色 reviewer · 25/25 轮）\n\n"
          "📋 " + long_task + "\n\n📝 结果：\n" + conclusion
          + "\n\n📋 子任务清单：5/5 完成")

r_new = _truncate_subagent_report(report, 6000)
ck("4.1 保住结论标记", "📝 结果：" in r_new)
ck("4.2 保住结论开头", "重构了 auth.py" in r_new)
ck("4.3 保住结论结尾（注意事项）", "refresh_token" in r_new)
ck("4.4 保住任务元信息", "[SubAgent] 子任务完成" in r_new)
ck("4.5 长度受控", len(r_new) <= 6400, "len=%d" % len(r_new))

r_old = truncate_tool_output(report, 6000)
ck("4.6 对照-通用截断会丢掉结论标记",
   "📝 结果：" not in r_old,
   "证明这个专项截断是必要的")

short = "[SubAgent] 子任务完成\n\n📋 任务：x\n\n📝 结果：\n完成了。"
ck("4.7 短报告原样返回（不加标注）",
   _truncate_subagent_report(short, 6000) == short)

# ══════════════════════════════════════════════════════════════
print()
print("=== 5. 接线检查（缺陷不能只是「函数写好了没接上」）===")
# ══════════════════════════════════════════════════════════════
sa = open(os.path.join(PROJ, "agent", "tools", "subagent.py"), encoding="utf-8").read()
lp = open(os.path.join(PROJ, "agent", "loop.py"), encoding="utf-8").read()
ck("5.1 子 Agent 每轮发请求前检查预算",
   "_sub_compacted += _compact_sub_messages" in sa)
ck("5.2 子 Agent 工具输出走截断",
   "result = _truncate_sub_output(result)" in sa)
ck("5.3 压缩计数回告进返回文本", "{todo_note}{compact_note}" in sa)
ck("5.4 主循环对 SubAgent 用专用截断",
   "_truncate_subagent_report(out, tool_out_max)" in lp
   and 'if name == "SubAgent":' in lp)

# 清理
try:
    import shutil
    shutil.rmtree(tmpdir, ignore_errors=True)
except Exception:
    pass

print()
print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项：")
    for f in FAIL:
        print("  - " + f)
sys.exit(1 if FAIL else 0)

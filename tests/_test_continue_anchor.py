# -*- coding: utf-8 -*-
"""回归：长回答截断续写的"断点锚"修复（2026-09-19 截图⑥"每次都没回答完就停"）。

三重根因（全部实证）：
  1. providers.cap_max_tokens 把 DeepSeek 封顶 8192（V3 老经验），用户配的
     16384 被悄悄砍半 → 单次输出 ≈6000 汉字，长报告每段必撞顶。
     2026-09-19 直连实测：max_tokens=65536 API 正常接受（V4.1-Flash）。
  2. 续写指令"把上面的回答完整写完"被模型理解成"重新完整写一遍"，
     每轮重写又撞顶，8 次续写原地打转（半截回答虽在上下文，指令模糊）。
  3. （2 的后果）用户观感：每次都没回答完就停。

修复：
  1. DeepSeek cap 8192 -> 65536（实测放行；输出按实际生成计费不多花钱）。
  2. 续写指令带断点锚（截断处最后 80 字），明确"从下一个字无缝接着写"。

本测试：mock provider 驱动 run_agent 验证续写行为 + 静态断言源码留痕。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import agent.loop as L  # noqa: E402
from agent import providers  # noqa: E402

_FAILS = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <<< " + str(extra)))
    if not cond:
        _FAILS.append(name)


print("== 1. cap_max_tokens：DeepSeek 上限实测更新 ==")
check("16384 完整透传（不再被砍半到 8192）",
      providers.cap_max_tokens(16384, "deepseek-chat", "deepseek") == 16384,
      providers.cap_max_tokens(16384, "deepseek-chat", "deepseek"))
check("超大请求封顶 65536（实测 API 接受值）",
      providers.cap_max_tokens(999999, "deepseek-chat", "deepseek") == 65536)
check("其他模型不受影响（glm 仍 8192）",
      providers.cap_max_tokens(16384, "glm-4", "glm") == 8192)
check("未知模型仍走默认 8192",
      providers.cap_max_tokens(16384, "mystery-model", "") == 8192)

print("== 2. run_agent 续写行为：指令带断点锚 ==")


class _FakeTrace:
    def __init__(self, *a, **k):
        self.model_id = "test"
        self.status = "running"
    def set_status(self, s): self.status = s
    def record_model_call(self, *a, **k): pass


_seen_continues = []


def _make_fake_chat(finish_sequence):
    seq = list(finish_sequence)

    def fake_chat(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
        fr = seq.pop(0) if seq else "stop"
        if fr == "length":
            yield {"type": "text", "text": "半截内容甲乙丙丁。" * 20}
            yield {"type": "done", "finish_reason": "length"}
        elif fr == "continue-check":
            # 第二次调用：捕获续写指令，然后正常收尾
            last_user = next((m.get("content", "") for m in reversed(messages)
                              if m.get("role") == "user"), "")
            _seen_continues.append(last_user)
            yield {"type": "text", "text": "……接着写的内容。"}
            yield {"type": "done", "finish_reason": "stop"}
        else:
            yield {"type": "text", "text": "最终完整回答。"}
            yield {"type": "done", "finish_reason": fr}
    return fake_chat


_orig_chat = L.providers.chat
_orig_trace = L.harness.TraceRecorder
_orig_cost = L.harness.call_cost_cny
L.providers.chat = _make_fake_chat(["length", "continue-check"])
L.harness.TraceRecorder = _FakeTrace
L.harness.call_cost_cny = lambda *a, **k: 0.0
try:
    config = {"main": {"id": "test", "provider": "openai-compatible", "model": "x"},
              "agent": {"max_turns": 3, "max_tokens": 100, "long_task_mode": True,
                        "auto_context": False, "max_context_tokens": 90000,
                        "auto_code_review": False, "permission_mode": "auto"}}
    events = []
    L.run_agent(new_user={"content": "写个长报告"}, history=[],
                project_dir="C:/tmp/_ca_test", config=config,
                emit=events.append, permission_callback=None, abort_check=None,
                conv_id="ca1", plan_callback=None, balance_watch=None)
finally:
    L.providers.chat = _orig_chat
    L.harness.TraceRecorder = _orig_trace
    L.harness.call_cost_cny = _orig_cost

check("续写指令被捕获（恰好 1 次）", len(_seen_continues) == 1, _seen_continues)
if _seen_continues:
    cmd = _seen_continues[0]
    check("指令含截断说明", "被截断" in cmd, cmd[:80])
    check("指令带断点锚（含半截回答尾部文字）", "甲乙丙丁" in cmd, cmd[:120])
    check("指令禁止重复/重新开头", ("不要重复" in cmd and "不要重新开头" in cmd), cmd[:80])
    check("旧模糊指令已移除", "把上面的回答完整写完" not in cmd)
check("续写通知仍发出", any("已自动续写" in e.get("text", "") for e in events if e.get("type") == "notice"))
check("任务正常收尾不崩", any(e.get("type") == "done" for e in events))

print("== 3. 源码留痕 ==")
loop_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "agent", "loop.py"), encoding="utf-8").read()
prov_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "agent", "providers.py"), encoding="utf-8").read()
check("断点锚取尾部 80 字", "assistant_content or \"\")[-80:]" in loop_src)
check("旧的无锚指令已移除", "（请继续，不要停，把上面的回答完整写完，不要重复已经写过的部分。）" not in loop_src)
check("cap 规则留痕（65536 + 实测注释）",
      '(("deepseek",), 65536)' in prov_src and "max_tokens=65536 正常接受" in prov_src)

print()
if _FAILS:
    print(f"FAILED: {len(_FAILS)} 项 -> {_FAILS}")
    sys.exit(1)
print("ALL-PASS 15/15")

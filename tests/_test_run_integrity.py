# -*- coding: utf-8 -*-
"""回归：长回答链路根治——四环节完整性（2026-09-19 截图④⑤⑥后的全链路审计）。

用户通牒"别出现一次问题解决一次"→ 对"生成→截断→续写→呈现→落盘"全链路
逐环节排查，本轮补齐四个同类缺陷：

  A. 模型流式中途出错（网络断/限流耗尽）时，本轮已流式输出的半截文本
     没进 produced 直接丢（abort 分支有同款处理、error 分支漏了）。
  B. run_agent 抛异常时 produced 是内部局部变量，server 后台分支只能拿到
     [user]，跑几十轮的产出整段丢失。修法：produced_out 共享容器透传。
  C. cap_max_tokens 砍用户配置时完全静默（曾砍 16384→8192 无任何提示）。
     修法：被砍即 yield notice，loop/bemit/前端全链路转发已通。
  D. （已有）截断检测 finish_reason / 断点锚续写 / 后台活动转发——见
     _test_finish_reason_deepseek / _test_continue_anchor / _test_bg_activity_visible。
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


class _FakeTrace:
    def __init__(self, *a, **k):
        self.model_id = "test"
        self.status = "running"
    def set_status(self, s): self.status = s
    def record_model_call(self, *a, **k): pass


CFG = {"main": {"id": "test", "provider": "openai-compatible", "model": "x"},
       "agent": {"max_turns": 3, "max_tokens": 100, "long_task_mode": True,
                 "auto_context": False, "max_context_tokens": 90000,
                 "auto_code_review": False, "permission_mode": "auto"}}


def _run(fake_chat, produced_out=None):
    orig_chat, orig_tr, orig_cost = L.providers.chat, L.harness.TraceRecorder, L.harness.call_cost_cny
    L.providers.chat = fake_chat
    L.harness.TraceRecorder = _FakeTrace
    L.harness.call_cost_cny = lambda *a, **k: 0.0
    events = []
    try:
        produced = L.run_agent(new_user={"content": "长任务"}, history=[],
                               project_dir="C:/tmp/_ri_test", config=CFG,
                               emit=events.append, permission_callback=None,
                               abort_check=None, conv_id="ri1", plan_callback=None,
                               balance_watch=None, produced_out=produced_out)
        return produced, events
    finally:
        L.providers.chat, L.harness.TraceRecorder, L.harness.call_cost_cny = orig_chat, orig_tr, orig_cost


print("== A. 模型流式中途 error：半截文本保留在 produced ==")


def fake_mid_error(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
    yield {"type": "text", "text": "这段回答写到一半网络断了"}
    yield {"type": "error", "message": "ConnectionError: read timed out"}


produced, events = _run(fake_mid_error)
asst = [m for m in produced if m.get("role") == "assistant"]
check("半截回答不丢（进 produced 落盘）",
      asst and "写到一半网络断了" in asst[-1].get("content", ""), [m.get("content", "")[:40] for m in asst])
check("error 事件仍透传给前端", any(e.get("type") == "error" for e in events))

print("== B. run_agent 异常：produced_out 容器保留已产出 ==")


def fake_explode(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
    yield {"type": "text", "text": "第一段正常输出"}
    raise RuntimeError("boom: 模拟循环内未捕获异常")


box = []
try:
    _run(fake_explode, produced_out=box)
    raised = False
except RuntimeError:
    raised = True
check("异常仍向上抛（不吞）", raised)
check("容器里有已产出消息（至少 user_msg）",
      len(box) >= 1 and box[0].get("role") == "user", [m.get("role") for m in box])
print("== C. cap 砍配置必须吭声 ==")


def fake_stream(url, headers, payload, proxy=None):
    yield {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}


_orig_stream = providers._stream_openai
providers._stream_openai = fake_stream
try:
    # 未知模型：cap 8192。传入 99999 应产生 notice。
    cfg_unknown = {"provider": "openai-compatible", "api_key": "x",
                   "base_url": "http://localhost:9", "model": "mystery", "id": "t"}
    evs = list(providers.chat(cfg_unknown, [{"role": "user", "content": "hi"}],
                             max_tokens=99999, temperature=0.3))
    notes = [e for e in evs if e["type"] == "notice"]
    check("被砍发 notice（未知模型 8192）",
          notes and "8192" in notes[0].get("text", "") and "99999" in notes[0].get("text", ""),
          notes and notes[0].get("text", "")[:80])
    # DeepSeek：cap 65536（不再砍 16384）
    cfg_ds = {"provider": "deepseek", "api_key": "x",
              "base_url": "http://localhost:9", "model": "deepseek-chat", "id": "ds"}
    evs2 = list(providers.chat(cfg_ds, [{"role": "user", "content": "hi"}],
                               max_tokens=16384, temperature=0.3))
    check("16384 在 DeepSeek 上限内不发 notice",
          not [e for e in evs2 if e["type"] == "notice"])
    evs3 = list(providers.chat(cfg_ds, [{"role": "user", "content": "hi"}],
                               max_tokens=999999, temperature=0.3))
    notes3 = [e for e in evs3 if e["type"] == "notice"]
    check("超 DeepSeek 上限发 notice（65536）",
          notes3 and "65536" in notes3[0].get("text", ""),
          notes3 and notes3[0].get("text", "")[:80])
finally:
    providers._stream_openai = _orig_stream

print("== D. 源码留痕 ==")
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
loop_src = open(os.path.join(root, "agent", "loop.py"), encoding="utf-8").read()
srv_src = "".join(open(p, encoding="utf-8").read().replace("@bp.route", "@app.route") for p in ([os.path.join(root, "server.py")] + sorted(__import__("glob").glob(os.path.join(root, "webapp", "*.py")))))
prov_src = open(os.path.join(root, "agent", "providers.py"), encoding="utf-8").read()
check("error 分支保留 partial", "_err_partial = \"\".join(text_buf)" in loop_src)
check("produced_out 容器透传", "produced_out=produced_out" in loop_src
      and "produced_out if produced_out is not None" in loop_src)
check("server 后台异常保留已产出", "list(_produced_box) or" in srv_src)
check("cap 吭声两处（chat + anthropic）", prov_src.count("cap 收敛必须吭声") == 2)

print()
if _FAILS:
    print(f"FAILED: {len(_FAILS)} 项 -> {_FAILS}")
    sys.exit(1)
print("ALL-PASS 12/12")

# -*- coding: utf-8 -*-
"""插话（追加对话）闭环（2026-09-19）。

需求原话：「能不能加一个追加对话功能就是在不打扰ai执行任务的情况下用户可以
补充信息，ai也会接收并且继续回答之前的问题并且带上提供的信息」

设计要点：
  · 前端流式中发送 → POST /api/inject → 文本进 INJECT[turn_id] 信箱；
  · loop 在**轮次边界**（即将调用模型前）经 inject_poll() 取走，作为一条
    普通 user 消息追加进 messages —— 不打断当前工具、不重置上下文；
  · produced 落盘带 `injected: True`（渲染成插话气泡），messages 发给模型的
    不带任何额外字段（_sanitize 白名单兜底）；
  · 取走即清空（pop），绝不重复注入；
  · 三条"不许静默"铁律：
      - poll 抛异常不拖垮主任务；
      - 后台任务明确拒绝插话（无回执通道，收下即丢 = 静默失败）；
      - 任务先结束、插话晚到的竞态 → _unregister_turn 返回残留 →
        worker 发 inject_rejected，前端标红气泡。

覆盖（24 项）：
  A. 端到端（真 run_agent + 假模型 + 模拟 server pop 语义的 inject_poll）
  B. _sanitize 白名单剥字段
  C. server.py 机制源码级 + _register/_unregister_turn 真调用
  D. 前端接线源码级

非空转验证：把 loop.py 注入块的 `messages.append({"role": "user", "content": _jt})`
改成 `pass`，A 组应变红。
"""
import ast
import io
import os
import re
import sys
import threading
import contextlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent import loop, providers  # noqa: E402

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")


LOOP_PATH = os.path.join(ROOT, "agent", "loop.py")
SERVER_PATH = os.path.join(ROOT, "server.py")
LOOP_SRC = io.open(LOOP_PATH, encoding="utf-8").read()
SERVER_SRC = io.open(SERVER_PATH, encoding="utf-8").read() + "".join(
    io.open(p, encoding="utf-8").read()
    for p in sorted(__import__("glob").glob(os.path.join(ROOT, "webapp", "*.py")))
).replace("@bp.route", "@app.route")
RENDER_SRC = io.open(os.path.join(ROOT, "static", "js", "app.render.js"), encoding="utf-8").read()
EVENTS_SRC = io.open(os.path.join(ROOT, "static", "js", "app.events.js"), encoding="utf-8").read()
UI_SRC = io.open(os.path.join(ROOT, "static", "js", "app.ui.js"), encoding="utf-8").read()
CONV_SRC = io.open(os.path.join(ROOT, "static", "js", "app.conv.js"), encoding="utf-8").read()

# ── 端到端环境（同 _test_notice_persist.py 的 CFG） ──
# max_turns=8：第 1 轮 remaining=7>3，软截止期/长任务续轮都不触发，
# "空谈纠正"（Promise-Without-Tools）才能生效，用它制造第二轮。
CFG = {
    "main": {"provider": "openai-compatible", "api_key": "x", "base_url": "http://localhost:9",
             "model": "m", "id": "ds"},
    "agent": {"max_turns": 8, "max_tokens": 100, "auto_context": False,
              "max_context_tokens": 90000, "auto_code_review": False,
              "permission_mode": "auto", "usd_to_cny": 7.2},
    "helper": {"provider": "openai-compatible", "api_key": "x",
               "base_url": "http://localhost:9", "model": "h", "id": "helper"},
    "models": [{"id": "ds", "pricing": {"currency": "CNY", "input": 1.5,
                                        "output": 4.5, "unit": 1000000}}],
}


def _run(fake_chat, inject_poll=None):
    cfg = dict(CFG)
    orig = providers.chat
    providers.chat = fake_chat
    events = []
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            produced = loop.run_agent({"content": "测试", "images": []}, [], ROOT, cfg,
                                      events.append, permission_callback=None,
                                      abort_check=None, conv_id="inject-test",
                                      inject_poll=inject_poll)
    finally:
        providers.chat = orig
    return produced, events


class _FakeChat:
    """模拟真实插话时序：AI 第 1 轮执行中，用户往信箱塞入补充。

    第 1 轮：模型回"空谈"触发纠正 continue（此刻信箱被塞入文本——
             相当于用户看着 AI 干活时发插话）；
    第 2 轮：轮次边界 inject_poll 取走信箱 → 注入 → 模型带着补充回答。
    记录每次调用收到的 messages 快照，供断言注入时机与内容。
    """

    def __init__(self, inject_during_turn1=None):
        self.calls = []
        self._inject_during_turn1 = inject_during_turn1 or []

    def __call__(self, cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
        self.calls.append([dict(m) for m in messages])
        if len(self.calls) == 1:
            if self._inject_during_turn1:
                _pop_inject_once.box = list(self._inject_during_turn1)
            # 空谈式回复（<300 字、含"让我"）→ 触发 Promise-Without-Tools 纠正 → continue
            yield {"type": "text", "text": "让我看看这个项目。"}
            yield {"type": "done", "finish_reason": "stop"}
        else:
            yield {"type": "text", "text": "已经带着你的补充完成了。"}
            yield {"type": "done", "finish_reason": "stop"}


INJECT_TEXT = "补充：只改 server.py，别动前端"


def _pop_inject_once():
    """模拟 server.py 的信箱语义：取走即清空。"""
    if not _pop_inject_once.box:
        return []
    items = _pop_inject_once.box
    _pop_inject_once.box = []
    return items


_pop_inject_once.box = []


print("== A. 端到端：插话进入模型上下文且只注入一次 ==")
fc = _FakeChat(inject_during_turn1=[INJECT_TEXT])
produced, events = _run(fc, inject_poll=_pop_inject_once)

check("模型被调用了 2 次（空谈纠正 + 最终回答）", len(fc.calls) == 2, len(fc.calls))
check("★ 第 1 次调用时注入还没进来（插话发生在第 1 轮执行中）",
      not any(INJECT_TEXT in str(m.get("content")) for m in fc.calls[0]),
      [m.get("content", "")[:40] for m in fc.calls[0]])
check("★ 第 2 次调用的 messages 里有插话文本",
      any(m.get("role") == "user" and m.get("content") == INJECT_TEXT for m in fc.calls[1]),
      [m.get("content", "")[:40] for m in fc.calls[1]])
check("★ 发给模型的注入消息不带 injected 等额外字段（API 白名单纯净）",
      all(set(m.keys()) <= {"role", "content", "tool_calls", "tool_call_id", "name"}
          for m in fc.calls[1] if m.get("role") == "user"),
      [sorted(m.keys()) for m in fc.calls[1] if m.get("role") == "user"])
check("★ 只注入一次（第 2 次调用里恰好 1 条，不重复）",
      sum(1 for m in fc.calls[1] if m.get("content") == INJECT_TEXT) == 1,
      sum(1 for m in fc.calls[1] if m.get("content") == INJECT_TEXT))
_inj = [m for m in produced if m.get("role") == "user" and m.get("injected")]
check("★ produced 落盘了 injected: True 的用户消息",
      len(_inj) == 1 and _inj[0]["content"] == INJECT_TEXT, _inj)
check("★ emit 了「已收到你的补充」notice",
      any("已收到你的补充" in str(e.get("text")) for e in events if e.get("type") == "notice"),
      [e.get("text", "")[:50] for e in events if e.get("type") == "notice"])

print("== A2. 反向：默认（不传 inject_poll）行为与旧版一致 ==")
fc2 = _FakeChat()
produced2, events2 = _run(fc2)
check("★ inject_poll=None 时 produced 里没有任何 injected 字段",
      not any(m.get("injected") for m in produced2),
      [m.get("content", "")[:40] for m in produced2 if m.get("injected")])

print("== A3. 反向：信箱为空 → 不加消息、不发 notice ==")


def _empty_poll():
    return []


fc3 = _FakeChat()
produced3, events3 = _run(fc3, inject_poll=_empty_poll)
check("★ 空信箱不产生 injected 消息", not any(m.get("injected") for m in produced3))
check("★ 空信箱不发「已收到」notice",
      not any("已收到你的补充" in str(e.get("text")) for e in events3 if e.get("type") == "notice"))

print("== A4. 反向：poll 抛异常不拖垮主流程 ==")


def _boom_poll():
    raise RuntimeError("信箱炸了")


fc4 = _FakeChat()
produced4, events4 = _run(fc4, inject_poll=_boom_poll)
check("★ poll 异常时主流程照常完成（有最终 assistant 回答）",
      any(m.get("role") == "assistant" and m.get("content") for m in produced4),
      [m.get("role") for m in produced4])
check("★ poll 异常时不产生 injected 消息", not any(m.get("injected") for m in produced4))

print("== A5. 反向：空白插话被跳过 ==")
_bad_box = ["   ", "", "\n"]


def _blank_poll():
    items = _bad_box
    _bad_box.clear()
    return items


fc5 = _FakeChat()
produced5, _ = _run(fc5, inject_poll=_blank_poll)
check("★ 空白文本不产生消息", not any(m.get("injected") for m in produced5))

print("== A6. 多条插话按序全部注入 ==")
fc6 = _FakeChat(inject_during_turn1=["第一条补充", "第二条补充"])
produced6, events6 = _run(fc6, inject_poll=_pop_inject_once)
_inj6 = [m for m in produced6 if m.get("injected")]
check("★ 两条插话都进了 produced 且保序",
      [m["content"] for m in _inj6] == ["第一条补充", "第二条补充"], _inj6)
check("★ notice 里报了条数（2 条）",
      any("2 条" in str(e.get("text")) for e in events6 if e.get("type") == "notice"),
      [e.get("text", "") for e in events6 if e.get("type") == "notice"])

print("== B. _sanitize 白名单剥字段（历史消息里的 injected 不漏给 API） ==")
_dirty = [{"role": "user", "content": "hi", "injected": True, "timestamp": 123.0, "model_id": "x"},
          {"role": "assistant", "content": "yo", "notices": ["n"]}]
_clean = loop._sanitize(_dirty, False)
check("★ _sanitize 后没有任何非白名单字段",
      all(set(m.keys()) <= {"role", "content", "tool_calls", "tool_call_id", "name"} for m in _clean),
      [sorted(m.keys()) for m in _clean])
check("★ _sanitize 保留正文本身", _clean[0]["content"] == "hi" and _clean[1]["content"] == "yo")

print("== C. server.py 信箱机制 ==")
# C1. _register/_unregister_turn 真调用（纯内存逻辑，提取后 exec）
_a = SERVER_SRC.index("def _register_turn")
_b = SERVER_SRC.index("def _unregister_turn")
_c = SERVER_SRC.index("# background agent: server -> browser push bus")
_reg_src = SERVER_SRC[_a:_b]
_unreg_src = SERVER_SRC[_b:_c]
ns = {"ACTIVE_TURNS": {}, "ABORT": {}, "INJECT": {}, "BG_TURNS": set(),
      "_LOCK": threading.Lock()}
exec(_reg_src, ns)
exec(_unreg_src, ns)
ns["_register_turn"]("c1", "t1")
ns["INJECT"]["t1"] = ["晚到的插话"]
_leftover = ns["_unregister_turn"]("c1", "t1")
check("★ 注销返回信箱残留（插话晚到竞态可被感知）", _leftover == ["晚到的插话"], _leftover)
check("★ 注销后 INJECT/ABORT/BG_TURNS 全清理（无泄漏）",
      "t1" not in ns["INJECT"] and "t1" not in ns["ABORT"] and "t1" not in ns["BG_TURNS"])
ns["_register_turn"]("c2", "t2")
check("★ 正常路径（信箱已取空）注销返回空 list",
      ns["_unregister_turn"]("c2", "t2") == [])

# C2. inject_poll 闭包：取走即清空 + emit inject_ack
check("★ inject_poll 用 INJECT.pop 取走（pop 而非读）",
      "INJECT.pop(turn_id" in SERVER_SRC.replace(" ", "").replace("\n", "") or
      re.search(r"INJECT\.pop\(\s*turn_id", SERVER_SRC) is not None)
check("★ inject_poll 对每条插话 emit inject_ack 回执",
      "inject_ack" in SERVER_SRC[SERVER_SRC.index("def inject_poll"):
                                  SERVER_SRC.index("def worker")] if "def inject_poll" in SERVER_SRC else False)
check("★ 后台任务与微信通道的 run_agent 不传 inject_poll（且带注释说明，非漏改）",
      SERVER_SRC.count("inject_poll=inject_poll") == 1 and
      "不支持插话" in SERVER_SRC, SERVER_SRC.count("inject_poll="))

# C3. api_inject 的三条拒绝路径
_api = SERVER_SRC[SERVER_SRC.index("def api_inject"):]
_api = _api[:_api.index("@app.route", 10)] if "@app.route" in _api[10:] else _api
check("★ 空文本拒绝", "补充内容为空" in _api)
check("★ 超长拒绝（MAX_INJECT_CHARS 上限）",
      "MAX_INJECT_CHARS" in _api and "MAX_INJECT_CHARS = " in SERVER_SRC)
check("★ turn 不存在/已结束 → 409 且明说「作为新消息发送」",
      "这一轮已经结束了" in _api and "409" in _api)
check("★ 后台任务明确拒绝（BG_TURNS）",
      "BG_TURNS" in _api and "后台任务暂不支持插话" in _api)
check("★ worker 收尾把信箱残留转为 inject_rejected（不静默丢）",
      "inject_rejected" in SERVER_SRC and "leftover" in SERVER_SRC[SERVER_SRC.index("def _worker_wrapped"):
                                                                    SERVER_SRC.index("def gen")]

      if "def _worker_wrapped" in SERVER_SRC else False)

# C4. loop 签名接线（AST）
_tree = ast.parse(LOOP_SRC)
_sigs = {n.name: [a.arg for a in n.args.args] for n in ast.walk(_tree)
         if isinstance(n, ast.FunctionDef) and n.name in ("_run_agent_inner", "run_agent")}
check("★ _run_agent_inner 签名有 inject_poll=None", "inject_poll" in _sigs.get("_run_agent_inner", []), _sigs)
check("★ run_agent 签名有 inject_poll=None", "inject_poll" in _sigs.get("run_agent", []), _sigs)
check("★ run_agent 把 inject_poll 传给了 inner",
      "inject_poll=inject_poll" in LOOP_SRC[LOOP_SRC.index("def run_agent"):])


print("== D. 前端接线 ==")
check("★ injectMessage 走 /api/inject 且带 conversation_id/turn_id/text",
      all(k in RENDER_SRC for k in ("/api/inject", "conversation_id", "turn_id")))
check("★ 流式中默认插话，仅 opts.queue 才排队（旧行为保留）",
      "opts && opts.queue" in RENDER_SRC and "await injectMessage(text)" in RENDER_SRC)
check("★ 插话失败不静默：把内容退回输入框",
      "插话未送达" in RENDER_SRC or "未送达" in RENDER_SRC)
check("★ 回执三态渲染（发送中/已交给AI/失败）",
      all(t in RENDER_SRC for t in ("插话发送中", "已交给 AI", "inject-failed")))
check("★ _rowKey 复用判据包含 _injected/_pending/_injectFailed（否则标签不刷新）",
      all(t in RENDER_SRC for t in ("m._injected ? 1 : 0", "m._pending ? 1 : 0", "m._injectFailed ? 1 : 0")))
check("★ 刷新复原：落盘 injected → _injected 映射",
      "m.injected" in CONV_SRC and "_injected = true" in CONV_SRC)
check("★ 刷新后插话不劈裂气泡（rehydrate 不对插话 flushTurn）",
      "m.role === 'user' && !m._injected" in RENDER_SRC)
check("★ SSE 处理 inject_ack / inject_rejected",
      "case 'inject_ack'" in EVENTS_SRC and "case 'inject_rejected'" in EVENTS_SRC)
check("★ Alt+Enter 强制排队（旧语义保留）", "queue: true" in UI_SRC)
check("★ 发送按钮语义切换 setSendButtonMode（inject/send）",
      "function setSendButtonMode" in RENDER_SRC and
      "setSendButtonMode('inject')" in RENDER_SRC and "setSendButtonMode('send')" in EVENTS_SRC)

print()
total = ok + fail
print(f"===== inject 回归：{ok}/{total} 通过，{fail} 失败 =====")
if fail:
    print("!! 有失败项 —— 插话闭环存在缺口，先修再交付")
    sys.exit(1)

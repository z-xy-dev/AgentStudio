# -*- coding: utf-8 -*-
"""notice 落盘闭环（2026-09-19）。

背景：用户指着界面说「**代码审查也是啥也不交代**」「我要的是你要把审查结果
也告诉我啊，不然我怎么知道什么情况呢」。

查证发现真缺陷（比"不交代"更严重）：
  后端用 SSE 把 notice 发给前端，前端塞进内存里的 `m._notices` 数组，
  而**那个数组从不落盘**。实测现网会话文件 187 条 assistant 消息，
  含 `_notices` 字段的 **0 条**。后果：
    · 自动代码审查报告 —— 刷新即消失，事后完全查不到审了什么
    · lint 自动修复结果 —— 同上
    · 限流 / 余额 / 成本提示 —— 同上
  用户当时没盯着看，就永远看不到了。

修法：`loop._run_agent_inner` 在入口把 `emit` 包一层，把所有 notice 正文
收进 `_turn_notices`，结束时由 `_stash_notices(produced)` 挂到最后一条
assistant 消息的 `notices` 字段上，随会话一起落盘；
前端 `loadConversation` 再把 `notices` 映射回渲染用的 `_notices`。

覆盖：
1. emit 包装：notice 被收集，其它事件类型不误收
2. _stash_notices：挂到"最后一条" assistant（不是第一条）
3. 去重：同一句重复发只留一份
4. ★ 反向：没有 notice 时**不写字段**（别给所有消息加噪音）
5. ★ 反向：非 notice 事件（text/tool/turn_usage）绝不进 notices
6. ★ 反向：前端映射只在 _notices 为空时才用 notices，别覆盖实时数据
7. 源码级接线：8 个内层 return 全部包上、run_agent 外层不包

非空转验证：把 `_stash_notices` 的 `m["notices"] = uniq` 注释掉，本文件变红。
"""
import ast
import io
import os
import sys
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


LOOP = os.path.join(ROOT, "agent", "loop.py")
SRC = io.open(LOOP, encoding="utf-8").read()
CONV_JS = io.open(os.path.join(ROOT, "static", "js", "app.conv.js"), encoding="utf-8").read()


def _extract(name, stop_marker):
    """从 loop.py 截取 `def <name> ...` 到 stop_marker 之间的源码。

    stop_marker 不写死成 "def %s" —— 闭包后面跟的可能不是函数而是普通语句。
    """
    marker = "def %s" % name
    a = SRC.index(marker)
    b = SRC.index(stop_marker, a + len(marker))
    return SRC[a:b]


# ── 用真 run_agent 做端到端（假模型），这是最可信的验证方式 ──
CFG = {
    "main": {"provider": "openai-compatible", "api_key": "x", "base_url": "http://localhost:9",
             "model": "m", "id": "ds"},
    "agent": {"max_turns": 2, "max_tokens": 100, "auto_context": False,
              "max_context_tokens": 90000, "auto_code_review": False,
              "permission_mode": "auto", "usd_to_cny": 7.2},
    "helper": {"provider": "openai-compatible", "api_key": "x",
               "base_url": "http://localhost:9", "model": "h", "id": "helper"},
    "models": [{"id": "ds", "pricing": {"currency": "CNY", "input": 1.5,
                                        "output": 4.5, "unit": 1000000}}],
}


def _run(fake_chat, agent_over=None):
    cfg = dict(CFG)
    if agent_over:
        cfg["agent"] = dict(CFG["agent"], **agent_over)
    orig = providers.chat
    providers.chat = fake_chat
    events = []
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            produced = loop.run_agent({"content": "测试", "images": []}, [], ROOT, cfg,
                                      events.append, permission_callback=None,
                                      abort_check=None, conv_id="notice-persist-test")
    finally:
        providers.chat = orig
    return produced, events


def _say(text, finish="stop"):
    def f(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
        yield {"type": "text", "text": text}
        yield {"type": "done", "finish_reason": finish}
    return f


print("== 1. 端到端：notice 真的落到了 assistant 消息上 ==")
produced, events = _run(_say("做完了"))
notice_evs = [e for e in events if e.get("type") == "notice"]
asst = [m for m in produced if m.get("role") == "assistant"]
last = asst[-1] if asst else {}
check("确实 emit 了 notice（长任务模式提示）", len(notice_evs) >= 1,
      [e.get("text", "")[:60] for e in notice_evs])
check("★ notice 已挂到 assistant 消息的 notices 字段",
      bool(last.get("notices")), last.get("notices"))
check("★ 落盘内容与 emit 的一致",
      bool(last.get("notices")) and last["notices"][0] == notice_evs[0]["text"],
      (last.get("notices"), notice_evs[0].get("text")) if notice_evs else None)
check("落盘字段名是 notices（不带下划线，避免被序列化层过滤）",
      "notices" in last and "_notices" not in last, sorted(last.keys()))

print("\n== 2. _stash_notices 挂到【最后一条】assistant，不是第一条 ==")
p2, _ = _run(_say("回答一"))
msgs = list(p2)
# 手工造出"两条 assistant"的情形，验证选的是最后一条
multi = [
    {"role": "user", "content": "u"},
    {"role": "assistant", "content": "a1"},
    {"role": "tool", "tool_call_id": "x", "content": "t"},
    {"role": "assistant", "content": "a2"},
]
ns = {"os": os, "_log": lambda *a, **k: None, "_turn_notices": ["提示A"]}
body = "\n".join(l[4:] if l.startswith("    ") else l
                 for l in _extract("_stash_notices", "    def _emit_done").splitlines())
exec(compile(body, LOOP, "exec"), ns)
ns["_stash_notices"](multi)
check("★ 挂到最后一条 assistant（a2）", multi[3].get("notices") == ["提示A"], multi[3])
check("★ 第一条 assistant（a1）不被动", "notices" not in multi[1], multi[1])

print("\n== 3. 去重：同一句重复发只留一份 ==")
ns2 = {"os": os, "_log": lambda *a, **k: None,
       "_turn_notices": ["重复句", "别的", "重复句", "重复句"]}
exec(compile(body, LOOP, "exec"), ns2)
dup = [{"role": "assistant", "content": "a"}]
ns2["_stash_notices"](dup)
check("★ 重复文案被去重（3 次 → 1 次）",
      dup[0].get("notices") == ["重复句", "别的"], dup[0].get("notices"))

print("\n== 4. ★ 反向：没有 notice 时不写字段（别加噪音）=")
ns3 = {"os": os, "_log": lambda *a, **k: None, "_turn_notices": []}
exec(compile(body, LOOP, "exec"), ns3)
clean = [{"role": "assistant", "content": "a"}]
ns3["_stash_notices"](clean)
check("★ 无 notice → 不加 notices 字段", "notices" not in clean[0], clean[0])
check("★ 返回值仍是原 list（供 return 直接透传）",
      ns3["_stash_notices"](clean) is clean)

print("\n== 5. ★ 反向：非 notice 事件绝不进 notices ==")
def _mixed(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
    # 混入多种事件类型，只有其中一条是 notice
    yield {"type": "text", "text": "正文不该进 notices"}
    yield {"type": "turn_usage", "model_id": "ds", "prompt_tokens": 1,
           "completion_tokens": 1, "cost_cny": 0.001}
    yield {"type": "notice", "text": "只有我该进"}
    yield {"type": "done", "finish_reason": "stop"}

p5, ev5 = _run(_mixed)
a5 = [m for m in p5 if m.get("role") == "assistant"]
nt = (a5[-1] if a5 else {}).get("notices") or []
# 注意：不能断言"只有一条" —— 长任务模式会**真实**产生一条 notice
# （max_turns 自动延长）。断言的对象是"哪条该在、哪条不该在"，
# 不是"总共几条"。
check("★ notice 事件那条确实在里面", "只有我该进" in nt, nt)
check("★ 正文没被当成 notice", all("正文" not in x for x in nt), nt)
check("★ turn_usage 没被当成 notice", all("cost" not in x for x in nt), nt)
check("★ 非 notice 事件不会凭空造出条目（条数 == 实际 emit 的 notice 数）",
      len(nt) == len([e for e in ev5 if e.get("type") == "notice"]), nt)

print("\n== 6. ★ 反向：前端映射只在 _notices 为空时才用 notices ==")
# 流式过程中已经收集了 _notices 的话，不能被旧的 notices 覆盖
check("★ app.conv.js 有 notices → _notices 的映射",
      "m._notices = m.notices.slice()" in CONV_JS)
check("★ 映射有【为空才用】的前置条件（不覆盖实时数据）",
      "!m._notices || !m._notices.length" in CONV_JS)
check("映射只对 assistant 生效",
      "m.role === 'assistant' && (!m._notices" in CONV_JS)

print("\n== 7. 源码级接线检查（AST，不靠正则）=")
tree = ast.parse(SRC)
inner = None
for node in ast.walk(tree):
    if isinstance(node, ast.FunctionDef) and node.name == "_run_agent_inner":
        inner = node
        break
check("_run_agent_inner 存在", inner is not None)

lines = SRC.splitlines()
bare = [i for i, l in enumerate(lines, 1)
        if l.strip() == "return produced" and inner and inner.lineno <= i <= inner.end_lineno]
# 只允许 _stash_notices 自己内部的那 2 个（if not _turn_notices 的早退 + 末尾）
check("★ 函数内裸 return produced 只剩 _stash_notices 内部那 2 个",
      len(bare) == 2, bare)
check("_stash_notices 定义 1 处",
      sum(1 for n in ast.walk(tree)
          if isinstance(n, ast.FunctionDef) and n.name == "_stash_notices") == 1)
wrapped = SRC.count("return _stash_notices(produced)")
check("★ 内层 return 已包上 _stash_notices（≥8 处，覆盖正常/中止/成本/轮次用尽各分支）",
      wrapped >= 8, wrapped)

# run_agent 外层 wrapper 不该包（produced 是它调 inner 拿到的，包了没事但语义混）
i_pub = SRC.index("def run_agent(")
pub_seg = SRC[i_pub:i_pub + 2000]
check("★ run_agent 外层没有重复包（避免语义混淆）",
      "return _stash_notices(produced)" not in pub_seg)

# 守卫：必须是"入口包 emit"，不是零散手动 append（后者会随新增 emit 点失效）
check("★ emit 在入口统一包装（不是逐个 emit 点手动收集）",
      "def emit(ev, _raw=_emit_raw, _sink=_turn_notices)" in SRC)

# 异常安全：包装器不该因收集失败影响主流程
emit_src = _extract("emit(ev, _raw=_emit_raw", "\n    # 本轮\"活跃\"文件")
check("★ emit 包装器有 try/except（收集失败不拖垮主流程）",
      "try:" in emit_src and "except Exception:" in emit_src)

print(f"\n结果: {ok} 通过 / {fail} 失败")
sys.exit(1 if fail else 0)

# -*- coding: utf-8 -*-
"""单次任务成本熔断 + 跨币种成本累计。

全部 stub 掉模型网络调用，不花真钱、不依赖外网。
"""
import os
import sys
import io
import json
import contextlib

# 以本文件所在目录为项目根（仓库可被 clone 到任意路径）
# 本文件在 tests/ 下，仓库根是它的上一级
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent import loop, providers, harness

ok = fail = 0

def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")

PRICING = {"models": [
    {"id": "usd_m", "pricing": {"input": 1.0, "output": 2.0, "currency": "USD", "unit": 1000000}},
    {"id": "cny_m", "pricing": {"input": 10.0, "output": 20.0, "currency": "CNY", "unit": 1000000}},
]}

print("== 1. 币种换算 ==")
CFG72 = {"agent": {"usd_to_cny": 7.2}}
check("USD 按汇率折算", abs(harness.to_cny(1.0, "USD", CFG72) - 7.2) < 1e-9,
      harness.to_cny(1.0, "USD", CFG72))
check("CNY 原样返回", harness.to_cny(3.5, "CNY", CFG72) == 3.5)
check("未知币种不瞎猜汇率", harness.to_cny(2.0, "EUR", CFG72) == 2.0)
check("未配汇率时用 7.2 兜底", abs(harness.to_cny(1.0, "USD", {}) - 7.2) < 1e-9)
check("自定义汇率生效",
      abs(harness.to_cny(2.0, "USD", {"agent": {"usd_to_cny": 7.0}}) - 14.0) < 1e-9)

print("\n== 2. 单次调用折人民币 ==")
c_usd = harness.call_cost_cny(PRICING, "usd_m", 1000000, 1000000)   # $1 + $2 = $3 -> 21.6
c_cny = harness.call_cost_cny(PRICING, "cny_m", 1000000, 1000000)   # 10 + 20 = 30
check("USD 模型折算正确", abs(c_usd - 21.6) < 1e-6, c_usd)
check("CNY 模型不换算", abs(c_cny - 30.0) < 1e-6, c_cny)
check("没配定价的模型按 0 计（不阻断任务）",
      harness.call_cost_cny(PRICING, "nope", 1000, 1000) == 0.0)

print("\n== 3. trace 总成本不再把美元和人民币直接相加 ==")
tr = harness.TraceRecorder("cost-test", PRICING, user_text="x", run_id="r1")
tr.record_model_call("usd_m", 1000000, 0, 0.1)   # $1 -> 7.2
tr.record_model_call("cny_m", 1000000, 0, 0.1)   # 10
check("跨币种总额 = 7.2 + 10", abs(tr.totals["cost"] - 17.2) < 1e-6, tr.totals["cost"])
check("总额币种记为 CNY", tr.totals["currency"] == "CNY", tr.totals["currency"])
check("单步仍保留各自原币种",
      tr.steps[0]["currency"] == "USD" and tr.steps[1]["currency"] == "CNY")

# ── 端到端熔断 ────────────────────────────────────────────────────
def make_fake(completion_tokens, with_tool=False):
    """每轮都报出固定量的 completion tokens。
    with_tool=True 时额外发一个 TodoWrite 工具调用（纯内存、无副作用），
    这样 agent 循环不会因为"模型只回文字"而在第 1 轮就正常结束。"""
    state = {"calls": 0}

    def fake(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
        state["calls"] += 1
        i = state["calls"]
        yield {"type": "text", "text": f"第 {i} 轮产出"}
        if with_tool:
            # 参数每轮不同，避免触发"重复调用熔断"提前结束循环
            yield {"type": "tool_calls", "calls": [{
                "id": f"call{i}", "type": "function",
                "function": {"name": "TodoWrite", "arguments": json.dumps(
                    {"todos": [{"id": f"t{i}", "content": f"步骤 {i}", "status": "pending"}]})},
            }]}
        yield {"type": "usage", "usage": {"prompt_tokens": 0,
                                          "completion_tokens": completion_tokens}}
        yield {"type": "done", "finish_reason": "stop"}
    return fake, state

def run_with(cap, completion_tokens, perm=None, action=None, max_turns=50, no_cb=False,
             with_tool=False, long_task=False):
    """perm: callable(name,args,reason,force)->bool，模拟用户对授权/询问的答复。
    no_cb=True 表示没有授权通道（后台 / 自动化任务）。
    long_task: 显式控制 agent.long_task_mode（基础闸门测试默认关，专门隔离测；
    新语义用例再单独打开，保证两组断言互不污染）。"""
    cfg = {
        "main": {"provider": "deepseek", "api_key": "x", "base_url": "http://localhost:9",
                 "model": "m", "id": "usd_m"},
        "agent": {"max_turns": max_turns, "max_tokens": 1024, "auto_context": False,
                  "max_context_tokens": 90000, "auto_code_review": False,
                  "long_task_mode": long_task,
                  "usd_to_cny": 7.2, "max_cost_per_run": cap},
        "helper": {"provider": "openai-compatible", "api_key": "x",
                   "base_url": "http://localhost:9", "model": "h", "id": "helper"},
        "models": PRICING["models"],
    }
    if action is not None:
        cfg["agent"]["cost_cap_action"] = action
    fake, state = make_fake(completion_tokens, with_tool=with_tool)
    providers.chat = fake
    events = []
    perm_calls = []
    cb = None
    if not no_cb:
        _decision = perm if perm is not None else (lambda *a, **k: True)

        def cb(name, args, reason="", force=False):  # noqa: F811
            perm_calls.append({"name": name, "args": args, "reason": reason, "force": force})
            return _decision(name, args, reason, force)
    # loop 的 _log 走 stderr；捕获它才能确证"主循环到底有没有进入第 2 轮"
    logbuf = io.StringIO()
    with contextlib.redirect_stderr(logbuf):
        produced = loop.run_agent(
            {"content": "测试", "images": []}, [],
            ROOT, cfg, events.append,
            cb, abort_check=None, conv_id="cost-guard-test",
        )
    return events, produced, state, logbuf.getvalue(), perm_calls

print("\n== 4. 到达上限：改为询问用户（默认 ask），拒绝则收尾停止 ==")
# usd_m：每 1M output = $2 = ¥14.4；2M -> ¥28.8，一轮就超 ¥5 上限
events, produced, state, logs, pcs = run_with(5.0, 2000000, perm=lambda *a: False)
notices = [e.get("text", "") for e in events if e["type"] == "notice"]
check("弹窗询问了用户（__cost_cap__）",
      any(p["name"] == "__cost_cap__" for p in pcs), pcs)
check("询问时不被白名单拦截（force=True）",
      all(p["force"] is True for p in pcs if p["name"] == "__cost_cap__"), pcs)
check("用户拒绝后停止并交代", any("成本已达上限" in t for t in notices), notices)
check("仍然正常收尾（有 done）", any(e["type"] == "done" for e in events),
      [e["type"] for e in events])
check("没有把错误抛给用户", "error" not in [e["type"] for e in events])
check("主循环没有进入第 2 轮", "=== 第 2 轮开始 ===" not in logs,
      [ln for ln in logs.splitlines() if "轮开始" in ln])

print("\n== 4b. 用户批准继续：不停止、上限翻倍、接着跑 ==")
# 每轮 ¥1.44（100k output）：第 4 轮触顶(¥5.76)→批准→上限 ¥10；第 7 轮再触顶→¥20
events, produced, state, logs, pcs = run_with(5.0, 100000, perm=lambda *a: True,
                                              max_turns=8, with_tool=True)
notices = [e.get("text", "") for e in events if e["type"] == "notice"]
asks = [p for p in pcs if p["name"] == "__cost_cap__"]
check("至少询问过一次", len(asks) >= 1, len(asks))
check("询问里给出继续后的新上限",
      all("继续后上限" in (p["args"] or {}) for p in asks if p["args"]), asks)
check("批准后提示上限已提高", any("已批准继续" in t for t in notices), notices)
check("批准后没有停止任务", not any("成本已达上限" in t for t in notices), notices)
check("确实继续跑下去了（进入第 5 轮之后）", "=== 第 5 轮开始 ===" in logs,
      [ln for ln in logs.splitlines() if "轮开始" in ln])
check("再次触顶时上限已翻倍（第 2 次询问时当前上限=¥10）",
      len(asks) >= 2 and asks[1]["args"].get("当前上限") == "¥10.00", asks)

print("\n== 4c. cost_cap_action=stop：显式硬停压过长任务模式，不询问 ==")
# 收紧语义（2026-09-17）：stop 是用户显式配置，long_task_mode 即使开着也不能覆盖成续跑
events, produced, state, logs, pcs = run_with(5.0, 2000000, perm=lambda *a: True,
                                              action="stop", long_task=True)
notices = [e.get("text", "") for e in events if e["type"] == "notice"]
check("没有询问用户", len([p for p in pcs if p["name"] == "__cost_cap__"]) == 0, pcs)
check("直接停止", any("成本已达上限" in t for t in notices), notices)
check("主循环没有进入第 2 轮", "=== 第 2 轮开始 ===" not in logs, logs)

print("\n== 4d. 长任务模式 + 无授权通道（后台/自动化任务）：硬停，不许自动续跑 ==")
# 收紧语义（2026-09-17）：问不了用户、通知没人看的后台任务，绝不自动翻倍续跑
events, produced, state, logs, pcs = run_with(5.0, 2000000, no_cb=True, long_task=True)
notices = [e.get("text", "") for e in events if e["type"] == "notice"]
check("直接停止（无法询问且非无人值守）", any("成本已达上限" in t for t in notices), notices)
check("没有发'不会中断'的续跑通知", not any("不会中断任务" in t for t in notices), notices)
check("主循环没有进入第 2 轮", "=== 第 2 轮开始 ===" not in logs, logs)

print("\n== 4e. 长任务模式 + 有审批通道（用户在场）：不询问，自动续跑 ==")
# 每轮 ¥1.44：第 4 轮触顶 → 自动续跑（不问），上限翻倍
events, produced, state, logs, pcs = run_with(5.0, 100000, perm=lambda *a: True,
                                              max_turns=8, with_tool=True, long_task=True)
notices = [e.get("text", "") for e in events if e["type"] == "notice"]
check("没有弹窗询问（长任务模式不打扰）",
      len([p for p in pcs if p["name"] == "__cost_cap__"]) == 0, pcs)
check("发了'不会中断'的通知", any("不会中断任务" in t for t in notices), notices)
check("确实继续跑下去了（进入第 5 轮之后）", "=== 第 5 轮开始 ===" in logs,
      [ln for ln in logs.splitlines() if "轮开始" in ln])

print("\n== 5. 软阈值：到 80% 只提示，不改写任务、不截断 ==")
# 300k output -> $0.6 -> ¥4.32，落在 80%(¥4) 与 100%(¥5) 之间；只跑 1 轮
events, produced, state, logs, pcs = run_with(5.0, 300000, max_turns=1)
notices = [e.get("text", "") for e in events if e["type"] == "notice"]
check("发出了接近上限的提醒", any("接近成本上限" in t for t in notices), notices)
check("提醒里说明到上限会询问", any("会询问" in t for t in notices), notices)
check("没有触发停止", not any("成本已达上限" in t for t in notices), notices)
check("任务正常结束", any(e["type"] == "done" for e in events), [e["type"] for e in events])

print("\n== 6. 不设上限时行为不变（0 = 关闭）==")
events, produced, state, logs, pcs = run_with(0, 2000000)
notices = [e.get("text", "") for e in events if e["type"] == "notice"]
check("不做任何成本提示", not any("成本上限" in t for t in notices), notices)
check("没有询问用户", len([p for p in pcs if p["name"] == "__cost_cap__"]) == 0, pcs)
check("正常结束", any(e["type"] == "done" for e in events), [e["type"] for e in events])

print(f"\n结果: {ok} 通过 / {fail} 失败")
sys.exit(1 if fail else 0)

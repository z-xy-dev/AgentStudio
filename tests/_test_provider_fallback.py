# -*- coding: utf-8 -*-
"""验证 provider 层模型降级：只有"尚未产出内容"时才切换，且记账模型同步更新。"""
import os
import sys

# 本文件在 tests/ 下；把仓库根加入 sys.path，使 import agent.* 与位置无关
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import agent.providers as P

ok = fail = 0

def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")

CALLS = []
MODE = {"primary": "ok"}

def make_once(tag):
    def once(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
        CALLS.append((tag, cfg.get("id")))
        mode = MODE.get(cfg.get("id"), "ok")
        if mode == "fail_before":
            yield {"type": "error", "message": f"HTTP 500: {cfg.get('id')} unavailable"}
            return
        if mode == "fail_after":
            yield {"type": "text", "text": "partial "}
            yield {"type": "error", "message": "stream broke mid-way"}
            return
        if mode == "empty":
            return
        yield {"type": "text", "text": f"text-from-{cfg.get('id')}"}
        yield {"type": "usage", "usage": {"prompt_tokens": 3, "completion_tokens": 4}}
        yield {"type": "done", "finish_reason": "stop"}
    return once

P._chat_once = make_once("openai")
P._chat_anthropic_once = make_once("anthropic")

def run(cfg):
    return list(P.chat(cfg, [{"role": "user", "content": "hi"}]))

def types(evs):
    return [e["type"] for e in evs]

PRIMARY = {"id": "p1", "provider": "openai-compatible", "base_url": "http://x/v1", "model": "m1"}
BACKUP = {"id": "b1", "provider": "openai-compatible", "base_url": "http://y/v1", "model": "m2"}

print("== 1. 主模型失败（未产出）→ 自动降级 ==")
CALLS.clear()
MODE["p1"] = "fail_before"; MODE["b1"] = "ok"
evs = run({**PRIMARY, "_fallback_cfgs": [BACKUP]})
t = types(evs)
check("先报出 model_switched", "model_switched" in t, t)
check("并给出 notice 提示", "notice" in t, t)
check("最终由备用模型产出文本", any(e.get("text") == "text-from-b1" for e in evs), evs)
check("有 done", "done" in t, t)
check("没有 error 抛给用户", "error" not in t, t)
sw = [e for e in evs if e["type"] == "model_switched"][0]
check("model_switched 带备用模型 id", sw.get("id") == "b1" and sw.get("model") == "m2", sw)
check("两个模型都被调用过", [c[1] for c in CALLS] == ["p1", "b1"], CALLS)

print("\n== 2. 已产出内容后失败 → 绝不切换（避免重复输出）==")
CALLS.clear()
MODE["p1"] = "fail_after"; MODE["b1"] = "ok"
evs = run({**PRIMARY, "_fallback_cfgs": [BACKUP]})
t = types(evs)
check("直接把 error 抛给用户", "error" in t, t)
check("没有 model_switched", "model_switched" not in t, t)
check("没有调用备用模型", [c[1] for c in CALLS] == ["p1"], CALLS)
check("保留已产出的部分文本", any(e.get("text") == "partial " for e in evs), evs)

print("\n== 3. 主模型正常 → 不降级、无多余提示 ==")
CALLS.clear()
MODE["p1"] = "ok"
evs = run({**PRIMARY, "_fallback_cfgs": [BACKUP]})
t = types(evs)
check("只调用主模型", [c[1] for c in CALLS] == ["p1"], CALLS)
check("无 notice / model_switched", "notice" not in t and "model_switched" not in t, t)
check("正常产出", any(e.get("text") == "text-from-p1" for e in evs), evs)

print("\n== 4. 全部失败 → 报最后一个错误 ==")
CALLS.clear()
MODE["p1"] = "fail_before"; MODE["b1"] = "fail_before"
evs = run({**PRIMARY, "_fallback_cfgs": [BACKUP]})
t = types(evs)
check("两个都试过", [c[1] for c in CALLS] == ["p1", "b1"], CALLS)
errs = [e["message"] for e in evs if e["type"] == "error"]
check("只报一次 error", len(errs) == 1, errs)
check("错误来自最后一个候选", "b1" in (errs[0] if errs else ""), errs)

print("\n== 5. 空流（没产出也没 error）→ 视为失败并降级 ==")
CALLS.clear()
MODE["p1"] = "empty"; MODE["b1"] = "ok"
evs = run({**PRIMARY, "_fallback_cfgs": [BACKUP]})
t = types(evs)
check("降级到备用", "model_switched" in t, t)
check("备用产出成功", any(e.get("text") == "text-from-b1" for e in evs), evs)

print("\n== 6. 主模型是 anthropic，备用是 openai → 分派正确 ==")
CALLS.clear()
MODE["p1"] = "fail_before"; MODE["b1"] = "ok"
acl = {"id": "p1", "provider": "anthropic", "base_url": "https://api.anthropic.com", "model": "claude-x"}
evs = run({**acl, "_fallback_cfgs": [BACKUP]})
check("主走 anthropic 实现",
      ("anthropic", "p1") in CALLS, CALLS)
check("备用走 openai 实现",
      ("openai", "b1") in CALLS, CALLS)

print("\n== 7. 无备选配置时行为不变 ==")
CALLS.clear()
MODE["p1"] = "fail_before"
evs = run(PRIMARY)
check("直接报错", "error" in types(evs), types(evs))
check("只调用一次", len(CALLS) == 1, CALLS)

print("\n== 8. 备选过滤：缺 base_url / model 的会被剔除 ==")
check("过滤 __ 无效候选",
      P._pick_fallbacks({"_fallback_cfgs": [{"model": "x"}, {"base_url": "y"}, BACKUP]}) == [BACKUP])

print("\n== 9. 主模型报错 + 备用模型空流 → 报备用的问题，不串台 ==")
CALLS.clear()
MODE["p1"] = "fail_before"; MODE["b1"] = "empty"
evs = run({**PRIMARY, "_fallback_cfgs": [BACKUP]})
t = types(evs)
errs = [e["message"] for e in evs if e["type"] == "error"]
check("只报一次 error", len(errs) == 1, errs)
check("两个模型都试过", [c[1] for c in CALLS] == ["p1", "b1"], CALLS)
check("报的是空流而非主模型的 HTTP 500",
      bool(errs) and "未返回任何内容" in errs[0] and "HTTP 500" not in errs[0], errs)

print(f"\n结果: {ok} 通过 / {fail} 失败")

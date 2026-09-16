# -*- coding: utf-8 -*-
"""「优化提示词」修复回归。

核心回归：中文原文 + 正常英文译文（比中文长 2~3 倍字符数）以前会被
`len(optimized) > len(text) * 2` 误判成"没优化"而原样退回 → 点了没反应。
全部 stub 掉模型调用，不联网、不花钱。
"""
import os
import sys

# 以本文件所在目录为项目根（仓库可被 clone 到任意路径）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server
from agent import providers

ok = fail = 0

def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")

print("== 1. 长度护栏按语言放宽（中文允许更长）==")
zh = "帮我看看这个项目有什么问题"          # 13 字，全中文
check("中文短句：允许 4 倍 / 至少 +60",
      server._opt_len_limit(zh) == max(len(zh) * 4, len(zh) + 60), server._opt_len_limit(zh))
en = "a" * 100
check("拉丁文：2.5 倍 / 至少 +40",
      server._opt_len_limit(en) == max(int(100 * 2.5), 100 + 40), server._opt_len_limit(en))
check("空串 -> 0", server._opt_len_limit("") == 0)
# 回归点：旧规则 len(text)*2 = 26 会把 30 字符的英文译文误杀
trans = "Review this project for issues."
check("回归：正常英文译文长度通过护栏（旧规则会误杀）",
      len(trans) > len(zh) * 2 and len(trans) <= server._opt_len_limit(zh),
      (len(trans), server._opt_len_limit(zh)))
check("超长跑飞结果仍会被拦", server._opt_len_limit(zh) < len("x" * 500))

print("\n== 2. 解析「当前生效」主模型（而不是顶层静态槽位）==")
cfg, sel = server._resolve_active_main()
mid = server.config.get("active_model_id")
slot = next((m for m in server.config.get("models", []) if m.get("id") == mid), None)
check("解析到 active_model_id 对应槽位",
      slot is not None and cfg.get("id") == mid and cfg.get("model") == slot.get("model"),
      (mid, cfg.get("id"), cfg.get("model")))
check("只含白名单字段 + 降级候选",
      set(cfg.keys()) <= (set(server._MAIN_CFG_KEYS) | {"_fallback_cfgs"}), list(cfg.keys()))
check("带上 provider 降级候选列表", isinstance(cfg.get("_fallback_cfgs"), list))

other = next((m for m in server.config.get("models", []) if m.get("id") != mid), None)
if other:
    cfg2, _ = server._resolve_active_main(other["id"])
    check("显式 model_id 可覆盖激活项", cfg2.get("id") == other["id"], cfg2.get("id"))

print("\n== 3. 端点端到端：中文提示词应被替换为英文译文 ==")
_orig_chat = providers.chat

def _stub_returning(txt):
    def fake(cfg, messages, tools=None, max_tokens=8192, temperature=0.7):
        if txt:
            yield {"type": "text", "text": txt}
        yield {"type": "usage", "usage": {"prompt_tokens": 10, "completion_tokens": 8}}
        yield {"type": "done", "finish_reason": "stop"}
    return fake

client = server.app.test_client()

providers.chat = _stub_returning("Review this project for issues.")
r = client.post("/api/optimize-prompt", json={"text": zh})
data = r.get_json() or {}
check("HTTP 200", r.status_code == 200, r.status_code)
check("回归：返回的是英文译文而非原文",
      data.get("optimized") == "Review this project for issues.", data)
check("original 字段保留原文", data.get("original") == zh, data.get("original"))

providers.chat = _stub_returning("")
r = client.post("/api/optimize-prompt", json={"text": zh})
data = r.get_json() or {}
check("模型无输出 -> 保留原文", data.get("optimized") == zh, data)

providers.chat = _stub_returning("y" * 800)
r = client.post("/api/optimize-prompt", json={"text": zh})
data = r.get_json() or {}
check("模型跑飞（超长）-> 保留原文", data.get("optimized") == zh, data)

r = client.post("/api/optimize-prompt", json={"text": ""})
data = r.get_json() or {}
check("空输入 -> 空优化结果", data.get("optimized") == "", data)

r = client.post("/api/optimize-prompt", json={"text": "ab"})
data = r.get_json() or {}
check("过短输入 -> note=too_short", data.get("note") == "too_short", data)

providers.chat = _orig_chat

print(f"\n结果: {ok} 通过 / {fail} 失败")
sys.exit(1 if fail else 0)

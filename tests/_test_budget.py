# -*- coding: utf-8 -*-
"""临时验证：上下文预算 / 工具输出截断 / max_tokens 封顶 是否按预期工作。"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.providers import cap_max_tokens
from agent.loop import (
    truncate_tool_output,
    evict_old_tool_outputs,
    drop_old_tool_outputs,
    enforce_context_budget,
    _context_tokens,
    _est_tokens,
)

ok = []
bad = []

def chk(name, cond, extra=""):
    (ok if cond else bad).append(name + (" | " + extra if extra else ""))

# ---- 1. max_tokens 封顶 ----
# 注：deepseek 的上限 2026-09-19 由 8192 提到 65536（直连实测 V4.1-Flash 接受
# 32768/65536；老值 8192 是 V3 时代的经验，会让长报告每段必撞顶 → 8 次续写原地打转）。
# 所以这里断言的是"**不再**被砍到 8192"。
chk("cap: deepseek 封顶 65536（32768 原样放行）", cap_max_tokens(32768, "deepseek-chat", "deepseek") == 32768)
chk("cap: deepseek 超上限仍被砍", cap_max_tokens(10 ** 7, "deepseek-chat", "deepseek") < 10 ** 7)
chk("cap: mimo 放行 32768", cap_max_tokens(32768, "mimo-v2.5-pro", "openai-compatible") == 32768)
chk("cap: claude 封顶 32000", cap_max_tokens(65536, "claude-sonnet-4-5", "anthropic") == 32000)
chk("cap: 未知模型保守 8192", cap_max_tokens(32768, "some-model", "x") == 8192)
chk("cap: 小值不被抬高", cap_max_tokens(2048, "deepseek-chat", "deepseek") == 2048)

# ---- 2. 工具输出头尾截断 ----
long_out = "HEAD" * 100 + "MIDDLE" * 5000 + "TAIL" * 100
t = truncate_tool_output(long_out, 6000)
chk("truncate: 结果显著变短", len(t) < 6500, f"len={len(t)}")
chk("truncate: 保留头部", t.startswith("HEAD"))
chk("truncate: 保留尾部", t.rstrip().endswith("TAIL"))
chk("truncate: 有省略提示", "中间省略" in t)
chk("truncate: 短文本不动", truncate_tool_output("abc", 6000) == "abc")
chk("truncate: 空值安全", truncate_tool_output(None, 6000) is None)

# ---- 3. 工具输出老化 ----
msgs = [{"role": "system", "content": "S" * 400}]
for i in range(20):
    msgs.append({"role": "assistant", "content": "a" * 200})
    msgs.append({"role": "tool", "tool_call_id": "t%d" % i, "content": "X" * 8000})
before = _context_tokens(msgs)
saved = evict_old_tool_outputs(msgs, keep_recent=8, stub_chars=300)
after = _context_tokens(msgs)
chk("evict: 省下字符 > 0", saved > 0, f"saved_chars={saved}")
chk("evict: token 明显下降", after < before * 0.5, f"{before} -> {after}")
kept_full = sum(1 for m in msgs if m.get("role") == "tool" and str(m.get("content", "")).startswith("XXX"))
chk("evict: 最近 8 条完整保留", kept_full == 8, f"kept={kept_full}")
aged = sum(1 for m in msgs if m.get("role") == "tool" and str(m.get("content", "")).startswith("[输出已老化"))
chk("evict: 其余 12 条被老化", aged == 12, f"aged={aged}")
saved2 = evict_old_tool_outputs(msgs, keep_recent=8, stub_chars=300)
chk("evict: 重复调用幂等", saved2 == 0, f"saved2={saved2}")

# ---- 4. 第 2 级移除 ----
drop_old_tool_outputs(msgs, keep_recent=8)
after2 = _context_tokens(msgs)
chk("drop: 进一步下降", after2 < after, f"{after} -> {after2}")

# ---- 5. 端到端预算控制 ----
msgs2 = [{"role": "system", "content": "S" * 4000}]
for i in range(60):
    msgs2.append({"role": "assistant", "content": "a" * 300})
    msgs2.append({"role": "tool", "tool_call_id": "t%d" % i, "content": "Y" * 8000})
b2 = _context_tokens(msgs2)
cfg = {"max_context_tokens": 50000, "tool_output_keep_recent": 8, "tool_output_stub_chars": 300}
final, action = enforce_context_budget(msgs2, cfg, emit=None, prov_cfg=None, compress_fn=None)
chk("budget: 超预算时被压缩", final <= b2, f"{b2} -> {final}, action={action}")
chk("budget: 触发了动作", action in ("evict", "drop", "summarize", "overflow"), f"action={action}")
chk("budget: 压缩后接近/低于预算", final < 60000, f"final={final}")

# 未超预算时不应误伤
small = [{"role": "system", "content": "hi"}, {"role": "user", "content": "hello"}]
f3, a3 = enforce_context_budget(small, cfg, emit=None)
chk("budget: 未超预算不动", a3 == "" and f3 < 100, f"action={a3!r}")

# ---- 6. 固定开销（system prompt + 工具 schema）必须计入 ----
# 旧实现只算 messages，导致"新会话"看起来才用 30%，实际模型侧已吃掉一大截。
base = _context_tokens([{"role": "user", "content": "hi"}])
chk("overhead: 默认 0 时与纯 messages 等价",
    _context_tokens([{"role": "user", "content": "hi"}], 0) == base, f"{base}")
with_ov = _context_tokens([{"role": "user", "content": "hi"}], 9600)
chk("overhead: 计入后精确加和", with_ov == base + 9600, f"{base} -> {with_ov}")
chk("overhead: 负数被夹到 0",
    _context_tokens([{"role": "user", "content": "hi"}], -500) == base)
chk("overhead: 空值安全",
    _context_tokens([{"role": "user", "content": "hi"}], None) == base)
# 预算判定也用同一口径：只有 messages 没超、加上开销才超 → 必须触发压缩
big = [{"role": "system", "content": "S" * 1000}]
for i in range(10):
    big.append({"role": "assistant", "content": "a" * 200})
    big.append({"role": "tool", "tool_call_id": "t%d" % i, "content": "Z" * 8000})
cfg_ov = {"max_context_tokens": 30000, "tool_output_keep_recent": 8, "tool_output_stub_chars": 300}
f4, a4 = enforce_context_budget([dict(m) for m in big], cfg_ov, emit=None, overhead=0)
f5, a5 = enforce_context_budget([dict(m) for m in big], cfg_ov, emit=None, overhead=25000)
chk("overhead: 计入后才会触发压缩（旧口径漏判）",
    a4 == "" and a5 != "", f"no_ov={a4!r}({f4}) with_ov={a5!r}({f5})")
# ★ 2026-09-23 调整：本用例原先断言 a5 == "overflow"（压不下去、如实自报）。
#   但那条断言锁的其实是**旧的"放弃"行为** —— 旧代码 keep_recent 固定 8，
#   10 条工具输出里只有 2 条能被老化，压完仍超预算就报 overflow 收工。
#   现在保留条数会随压缩成效**逐档下调**（8→4→2→1），同一输入真的能压进预算，
#   于是 a5 变成 "evict"。这是修好了，不是回归 —— 所以这里改成断言新语义：
#   "要么真的压进预算，要么如实报 overflow"，二者必居其一且必须自洽。
chk("overhead: 压得下去就真压下去，否则如实报 overflow（不许假装成功）",
    (f5 <= 30000 and a5 not in ("overflow", "")) or (f5 > 30000 and a5 == "overflow"),
    f"f5={f5}, a5={a5!r}")
# 「真的压不动」必须仍能如实报 overflow：构造一条**无法被压缩**的超大消息
# （没有 tool 角色，老化/移除都碰不到它），overhead 又不超预算（不触发死锁短路）。
_uncompressible = [{"role": "user", "content": "X" * 400000}]
f5b, a5b = enforce_context_budget([dict(m) for m in _uncompressible], cfg_ov,
                                  emit=None, overhead=1000)
chk("overhead: 真压不动时如实报 overflow（不假装成功）",
    a5b == "overflow", f"f5b={f5b}, a5b={a5b!r}")
# 把固定开销调小到可压下来的档位，验证能真正回到预算内
f6, a6 = enforce_context_budget([dict(m) for m in big], cfg_ov, emit=None, overhead=2000)
chk("overhead: 可压时回到预算内", f6 <= 30000, f"f6={f6}, action={a6!r}")
# get_session_overhead 必须容错（脏 project_dir / config 不能抛）
from agent.loop import get_session_overhead
chk("overhead: 脏参数不抛异常", isinstance(get_session_overhead(None, None), int))

# ---- 7. 死锁短路：固定开销本身就超预算时不许空转 ----
# 实测 interview-assistant：overhead 63703 > 预算 36000。此时三级压缩压不动
# overhead，白跑一遍还可能真发一次 LLM 摘要调用（烧钱+拖慢），结果必然 overflow。
# 必须直接短路并给出专门的动作名，让 UI 能说清"是开销超了，不是历史太长"。
_calls = []
def _fake_compress(old, cfg, budget, emit, abort):
    _calls.append(1)
    return "SUMMARY"
cfg_lock = {"max_context_tokens": 30000, "tool_output_keep_recent": 8, "tool_output_stub_chars": 300}
notes = []
f7, a7 = enforce_context_budget([dict(m) for m in big], cfg_lock,
                                emit=lambda e: notes.append(e),
                                prov_cfg={"model": "x"}, compress_fn=_fake_compress,
                                overhead=63703)
chk("死锁: 开销超预算时给出专门动作名",
    a7 == "overhead_exceeds_budget", f"a7={a7!r}")
chk("死锁: 不再调用 LLM 摘要（不空转烧钱）", _calls == [], f"compress 被调用了 {len(_calls)} 次")
chk("死锁: 如实返回超限后的 token 数", f7 > 30000, f"f7={f7}")
chk("死锁: 有一条可读的告警发给用户", any("超过上下文预算" in (n.get("text") or "") for n in notes),
    f"notes={notes}")
chk("死锁: 告警里点明该调哪个配置", any("max_context_tokens" in (n.get("text") or "") for n in notes),
    f"notes={notes}")
# 反向用例：开销没超预算时不许误触发短路（别拦过头）
_calls2 = []
f8, a8 = enforce_context_budget([dict(m) for m in big], cfg_lock, emit=None,
                                prov_cfg={"model": "x"},
                                compress_fn=lambda *a: (_calls2.append(1), "S")[1],
                                overhead=2000)
chk("死锁: 开销正常时走原三级压缩（不误拦）",
    a8 != "overhead_exceeds_budget", f"a8={a8!r}")
# 边界：开销恰好等于预算 → 不算超（用 > 而非 >=），仍走常规流程
f9, a9 = enforce_context_budget([dict(m) for m in big], cfg_lock, emit=None, overhead=30000)
chk("死锁: 开销恰好等于预算时不短路（边界不误伤）",
    a9 != "overhead_exceeds_budget", f"a9={a9!r}")

# ---- 8. 模型窗口查询（预算不能超过模型能吃下的量）----
from agent.providers import get_model_context_window
_cfg_win = {
    "active_model_id": "small",
    "agent": {"max_context_tokens": 200000},
    "models": [
        {"id": "small", "context_window": 131072},
        {"id": "big", "context_window": 1000000},
        {"id": "nosuchfield"},
    ],
}
chk("窗口: 小窗口档取到 131072", get_model_context_window("small", _cfg_win) == 131072)
chk("窗口: 大窗口档取到 1000000", get_model_context_window("big", _cfg_win) == 1000000)
chk("窗口: 缺字段时回 0（不瞎猜）", get_model_context_window("nosuchfield", _cfg_win) == 0)
chk("窗口: 不传 mid 时用 active_model_id",
    get_model_context_window(None, _cfg_win) == 131072)
chk("窗口: 未知槽位回 0", get_model_context_window("nope", _cfg_win) == 0)
chk("窗口: 脏 config 不抛", get_model_context_window("x", None) == 0)
chk("窗口: 脏 models 不抛",
    get_model_context_window("x", {"models": [None, "bad", 3]}) == 0)
# 生效上限 = min(预算, 窗口)
_b = _cfg_win["agent"]["max_context_tokens"]
chk("窗口: 生效上限按小窗口夹",
    min(_b, get_model_context_window("small", _cfg_win)) == 131072)
chk("窗口: 大窗口档不被夹（别拦过头）",
    min(_b, get_model_context_window("big", _cfg_win)) == _b)

print("PASS %d / FAIL %d" % (len(ok), len(bad)))
for x in ok:
    print("  ok   -", x)
for x in bad:
    print("  FAIL -", x)

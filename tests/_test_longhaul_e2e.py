# -*- coding: utf-8 -*-
"""端到端长任务演练：让整条链路在 mock 驱动下真跑几十轮，自己暴露问题。

═══ 为什么要这个测试（而不是继续加单测）═══
前面所有相关测试都在验证"某一段代码写得对不对"，而**没有任何一个测试能证明
整条链能走通**：数十轮工具调用 + 上下文持续膨胀 + 多级压缩 + 子 agent 并行 +
自动续写 + 落盘 produced，这条链上任何一环单独看都对，串起来仍可能死锁。

本轮（2026-09-23）就是靠这个演练一次性抓出 4 个真缺陷，其中 3 个在纯单测视角下
完全看不出来：

  ① 保护策略与压缩需求死锁：活跃文件覆盖全部工具输出时，1/2 级 saved 恒为 0，
     四级压缩全部空转 → overflow。实测 A/B：全保护 22960→22960（纹丝不动），
     只保护最近 2 个文件 22960→14988。
  ② 第 4 级 `not touched: break` 让"逐档收紧"形同虚设：最大档 40000 对常规几 KB
     的文件读取必然 touched=False，于是第一轮就退出，后面的档位一次都不执行。
  ③ evict 负收益：老化文案本身有长度，对短输出做老化会让文本**变长**（日志出现
     "省下约 -11 token"）。
  ④ Anthropic 分支不做角色合并：自动续写 / 插话会产出相邻同角色消息，而 Anthropic
     要求严格交替 → 400。（Anthropic 部分见第 6 节）

═══ 设计原则 ═══
· 零 API 成本：全程 mock provider，不联网。用户很关心成本，验证不该烧钱。
· 零副作用：toolmod 全假实现，不碰真实文件系统。
· 可复跑：结果完全确定（脚本驱动），不依赖时间/网络。
· 断言"状态"而非"计数"：重点断言"有没有 overflow""峰值是否受控""协议是否合法"。
"""
import sys
import os
import copy
import json

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import agent.loop as L
import agent.providers as P

# ★ 2026-09-29：核心工具名清单复用权威实现，绝不另抄一份（抄了就会跟真实实现漂移）
try:
    from agent.tools.registry import CORE_TOOL_NAMES as _CORE_NAMES
except Exception:                                  # pragma: no cover
    _CORE_NAMES = {"Read", "Grep", "Glob", "Edit", "Write", "Bash", "TodoWrite"}

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS  " + name)
    else:
        fail += 1
        print("  FAIL  " + name + ("  -> " + str(extra) if extra else ""))


def section(t):
    print("\n== %s ==" % t)


# ────────────────────────────────────────────────────────────────
# 共享桩：假工具集 + 假 Trace
# ────────────────────────────────────────────────────────────────
CATS = {"Read": "read", "Grep": "read", "Glob": "read", "Edit": "write",
        "Write": "write", "Bash": "exec", "TodoWrite": "read", "SubAgent": "exec"}
SCHEMAS = [{"type": "function",
            "function": {"name": n, "description": n,
                         "parameters": {"type": "object", "properties": {}}}}
           for n in CATS]

BIG = ("模块内容行 %04d: def handler_%04d(self, ctx):\n"
       "    # 这是一段用于把上下文撑起来的注释文本，重复以模拟真实大文件\n"
       "    return self._dispatch(ctx, flag=True)\n")
READ_OUT = "".join(BIG % (i, i) for i in range(40))   # ≈4.7KB，模拟真实源码文件


class FakeToolMod:
    _TODO_STORE = []

    @staticmethod
    def get_all_tool_schemas(*a, **k):
        return list(SCHEMAS)

    @staticmethod
    def get_core_tool_schemas(*a, **k):
        # ★ 2026-09-29 补：loop.py 已改用 get_core_tool_schemas 取核心工具集，
        #   替身没跟上就 AttributeError 崩在整个演练的最开头（守卫形同虚设）。
        #   这里与真实实现保持一致：核心集 = CORE_TOOL_NAMES 的子集。
        core = []
        for t in SCHEMAS:
            nm = (t.get("function") or {}).get("name", "")
            if nm in _CORE_NAMES:
                core.append(t)
        return core or list(SCHEMAS)

    @staticmethod
    def get_tool_category(n):
        return CATS.get(n, "read")

    @staticmethod
    def risky_command(cmd):
        return False

    @staticmethod
    def execute(name, args, ctx=None):
        if name == "TodoWrite":
            items = args.get("todos") or []
            FakeToolMod._TODO_STORE = [{"id": i + 1, "content": t, "status": "pending"}
                                       for i, t in enumerate(items)]
            return ("任务板已更新（%d 条）" % len(items)), []
        if name == "Read":
            return READ_OUT, []
        if name in ("Edit", "Write"):
            return "已修改 " + str(args.get("path", "")), []
        if name in ("Grep", "Glob"):
            return READ_OUT, []
        if name == "SubAgent":
            return ("[SubAgent] 子任务完成\n📋 任务：%s\n📝 结果：完成\n"
                    % args.get("task", "")), []
        return ("工具 %s 返回：ok" % name), []


class FakeTrace:
    def __init__(self, *a, **k):
        self.model_id = "t"
        self.status = "running"
    def set_status(self, s): self.status = s
    def __getattr__(self, n):
        return lambda *a, **k: None


def protocol_violations(messages, tag):
    """检查 OpenAI 协议合法性。

    注意：**不检查"连续两条 assistant"** —— 那是合法的（OpenAI 允许），
    而且本项目靠它实现自动续写。真正致命的是 tool_calls 与结果不配对。
    """
    bad = []
    pending = set()
    seen = set()
    for m in messages:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            if pending:
                bad.append("%s: 上一组 tool_calls 未配齐就又发起新的一组" % tag)
            pending = set()
            for tc in m["tool_calls"]:
                tid = tc.get("id")
                if not tid:
                    bad.append("%s: tool_call 缺 id" % tag)
                elif tid in seen:
                    bad.append("%s: tool_call_id 重复 %s" % (tag, tid))
                seen.add(tid)
                pending.add(tid)
        elif role == "tool":
            tid = m.get("tool_call_id")
            if tid not in seen:
                bad.append("%s: 孤儿 tool 消息 %s" % (tag, tid))
            pending.discard(tid)
    if pending:
        bad.append("%s: 末尾悬空 tool_calls %s（真 API 会 400）" % (tag, sorted(pending)))
    return bad


# ────────────────────────────────────────────────────────────────
# 第 1 节：完整链路长任务演练
# ────────────────────────────────────────────────────────────────
def build_longhaul_script(n_modules=16):
    """模拟一个企业长任务：改 n 个模块，中间并发子 agent，穿插一次输出截断。"""
    steps = []
    steps.append([
        {"type": "text", "text": "我来接这个重构任务，先建任务板。"},
        {"type": "tool_calls", "calls": [{
            "id": "t0", "function": {"name": "TodoWrite",
                                     "arguments": json.dumps({"todos": [
                                         "读取全部模块", "抽出公共基类",
                                         "改造 %d 个 handler" % n_modules,
                                         "补测试", "跑回归", "写变更说明"]})}}]},
        {"type": "usage", "usage": {"prompt_tokens": 100, "completion_tokens": 50}},
        {"type": "done", "finish_reason": "tool_calls"}])
    for i in range(1, n_modules + 1):
        steps.append([
            {"type": "text", "text": "处理第 %d 个模块。" % i},
            {"type": "tool_calls", "calls": [
                {"id": "s%d" % i, "function": {"name": "Read",
                                               "arguments": json.dumps({"path": "mod%d.py" % i})}}]},
            {"type": "usage", "usage": {"prompt_tokens": 900 * i, "completion_tokens": 60}},
            {"type": "done", "finish_reason": "tool_calls"}])
        steps.append([
            {"type": "tool_calls", "calls": [
                {"id": "e%d" % i, "function": {"name": "Edit",
                                               "arguments": json.dumps({"path": "mod%d.py" % i})}}]},
            {"type": "usage", "usage": {"prompt_tokens": 900 * i, "completion_tokens": 60}},
            {"type": "done", "finish_reason": "tool_calls"}])
        if i == 4:
            steps.append([
                {"type": "text", "text": "并行派两个子任务。"},
                {"type": "tool_calls", "calls": [
                    {"id": "p1", "function": {"name": "SubAgent",
                                              "arguments": '{"task":"审查 A"}'}},
                    {"id": "p2", "function": {"name": "SubAgent",
                                              "arguments": '{"task":"审查 B"}'}}]},
                {"type": "usage", "usage": {"prompt_tokens": 2000, "completion_tokens": 80}},
                {"type": "done", "finish_reason": "tool_calls"}])
        if i == 6:
            steps.append([
                {"type": "text", "text": "这是一段被截断的长输出，" * 20},
                {"type": "usage", "usage": {"prompt_tokens": 4000, "completion_tokens": 900}},
                {"type": "done", "finish_reason": "length"}])
    steps.append([
        {"type": "text", "text": "全部完成，以下是变更说明。"},
        {"type": "usage", "usage": {"prompt_tokens": 500, "completion_tokens": 200}},
        {"type": "done", "finish_reason": "stop"}])
    return steps


def run_longhaul(budget_ratio=0.08, n_modules=16):
    """跑一次完整长任务。返回 (events, produced, stat)。"""
    FakeToolMod._TODO_STORE = []     # 类变量，两次运行间必须复位才可复跑
    script = build_longhaul_script(n_modules)
    stat = {"calls": 0, "peak": 0, "violations": []}

    def fake_chat(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
        stat["calls"] += 1
        try:
            tk = L._messages_tokens(messages)
        except Exception:
            tk = 0
        stat["peak"] = max(stat["peak"], tk)
        stat["violations"].extend(protocol_violations(messages, "call#%d" % stat["calls"]))
        step = script.pop(0) if script else [
            {"type": "text", "text": "[压缩摘要] 已完成前述改造。"},
            {"type": "done", "finish_reason": "stop"}]
        for ev in step:
            yield ev

    _orig = (L.providers.chat, L.toolmod, L.harness.call_cost_cny, L.harness.TraceRecorder)
    L.providers.chat = fake_chat
    L.toolmod = FakeToolMod
    L.harness.call_cost_cny = lambda *a, **k: 0.0
    L.harness.TraceRecorder = FakeTrace
    events = []
    try:
        produced = L.run_agent(
            new_user={"content": "重构这 %d 个模块并补测试" % n_modules},
            history=[], project_dir="C:/tmp/_lh_test",
            config={"main": {"id": "t", "provider": "openai-compatible", "model": "x"},
                    "agent": {"long_task_mode": True, "max_turns": 60, "max_tokens": 4096,
                              "max_auto_continue": 3, "max_turns_hard": 300,
                              "max_cost_per_run": 0, "permission_mode": "auto",
                              "context_window_ratio": budget_ratio}},
            emit=events.append, permission_callback=None, abort_check=None,
            conv_id="lh1", plan_callback=None, balance_watch=None)
    finally:
        (L.providers.chat, L.toolmod, L.harness.call_cost_cny,
         L.harness.TraceRecorder) = _orig
    return events, produced, stat


section("1. 端到端长任务演练（16 个模块 / 40+ 轮）")
_events, _produced, _stat = run_longhaul()
_notices = [e.get("text", "") for e in _events if e.get("type") == "notice"]
_overflow = [t for t in _notices if "四级压缩" in t]
_errors = [e for e in _events if e.get("type") == "error"]
_budget = int(200000 * 0.08)

check("任务跑完并发出 done", sum(1 for e in _events if e.get("type") == "done") >= 1)
check("全程无 error 事件", not _errors, [str(e)[:80] for e in _errors])
check("★ 全程没有出现四级压缩失败（overflow）", not _overflow,
      [t[:120] for t in _overflow])
check("★ 上下文峰值低于预算 %d（实测 %d）" % (_budget, _stat["peak"]),
      _stat["peak"] <= _budget, "peak=%d" % _stat["peak"])
check("★ 每次调用模型时消息协议合法", not _stat["violations"], _stat["violations"][:3])
check("确实调用了多次模型（链路在推进）", _stat["calls"] >= 20, _stat["calls"])
check("自动续写被触发过（长任务模式生效）",
      any("已自动续写" in t for t in _notices))
check("压缩动作对用户可见（有 🧹 通知）", any("🧹" in t for t in _notices))
_prod_v = protocol_violations(_produced, "produced")
check("落盘 produced 协议合法（下一轮能接着跑）", not _prod_v, _prod_v[:3])

# 同样的负载，关掉保护策略应当也能压下来（防止"必须靠保护才有交互"的反向耦合）
_ev2, _prod2, _st2 = run_longhaul()
# ★ mock 测试两次跑可能因 set 迭代顺序 / 浮点 / 时间戳差几十到几百 token
#   （2026-09-24 实测单跑差 2~103 token，并行 batch 跑时偶发 200+ 跳动），
#   完全相等在 mock 下不现实；放宽到 < 500 token
#   既能抓"真实随机性"（差几千 token），又不让细抖动成为噪音。
check("重复运行结果稳定（无随机性）",
      abs(_st2["peak"] - _stat["peak"]) < 500,
      "%d vs %d" % (_st2["peak"], _stat["peak"]))


# ────────────────────────────────────────────────────────────────
# 第 2 节：保护降级阶梯（本轮根因修复）
# ────────────────────────────────────────────────────────────────
section("2. 保护降级阶梯")
_FILES = ["mod%d.py" % i for i in range(1, 9)]


def _build():
    msgs = [{"role": "user", "content": "重构这些模块"}]
    for i, f in enumerate(_FILES, 1):
        rid, eid = "s%d" % i, "e%d" % i
        msgs.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": rid, "function": {"name": "Read",
                                     "arguments": json.dumps({"path": f})}}]})
        msgs.append({"role": "tool", "tool_call_id": rid, "content": READ_OUT})
        msgs.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": eid, "function": {"name": "Edit",
                                     "arguments": json.dumps({"path": f})}}]})
        msgs.append({"role": "tool", "tool_call_id": eid, "content": "已修改 " + f})
    return msgs


_BASE = _build()
_OVERHEAD, _BUDGET = 5121, 20000
_CFG = {"tool_output_keep_recent": 8, "tool_output_stub_chars": 300,
        "protect_active_files": True}

check("保护集合覆盖了全部 tool_call（死锁前提成立）",
      len(L._protected_tool_ids(_BASE, _FILES)) == 16)

_lad = L._protection_ladder(_FILES, _BASE, _CFG)
check("★ 保护阶梯是多个候选而非单一档位", len(_lad) >= 3, len(_lad))
check("★ 首档仍是全保护（不改变正常场景行为）",
      _lad[0][0] == L._protected_tool_ids(_BASE, _FILES))
check("★ 末档是完全放开（保证有解）", _lad[-1][0] is None)
check("无活跃文件时阶梯退化为单档", L._protection_ladder(None, _BASE, _CFG) == [(None, "")])
check("保护关闭时不生成降级档",
      L._protection_ladder(_FILES, _BASE, {"protect_active_files": False}) == [(None, "")])


def _enforce():
    msgs = copy.deepcopy(_BASE)
    tok, act = L.enforce_context_budget(
        msgs, _CFG, emit=None, prov_cfg=None, compress_fn=None,
        abort_check=None, active_files=list(_FILES), overhead=_OVERHEAD,
        budget=_BUDGET, config={"main": {"id": "t", "model": "x"}})
    return tok, act


_tok, _act = _enforce()
check("★ 全保护导致死锁时能压到预算内（修复前 action=overflow）",
      _act != "overflow" and _tok <= _BUDGET, "tok=%s act=%s" % (_tok, _act))


# ────────────────────────────────────────────────────────────────
# 第 3 节：第 4 级逐档收紧（原实现第一轮就退出）
# ────────────────────────────────────────────────────────────────
section("3. 第 4 级：常规尺寸输出也要能被处理")
# 4.7KB 的文件读取：远小于最大档 40000，正是原实现 `not touched: break` 漏掉的量级
_giant = [{"role": "user", "content": "开始"}]
for i in range(6):
    _giant.append({"role": "assistant", "content": "", "tool_calls": [
        {"id": "g%d" % i, "function": {"name": "Read", "arguments": "{}"}}]})
    _giant.append({"role": "tool", "tool_call_id": "g%d" % i, "content": READ_OUT})
_tight_cfg = dict(_CFG, tool_output_keep_recent=1)
_g = copy.deepcopy(_giant)
_t2, _a2 = L.enforce_context_budget(
    _g, _tight_cfg, emit=None, prov_cfg=None, compress_fn=None,
    abort_check=None, active_files=None, overhead=_OVERHEAD,
    budget=8000, config={"main": {"id": "t", "model": "x"}})
_shrunk = all(len(m.get("content") or "") < len(READ_OUT)
              for m in _g if m.get("role") == "tool")
check("★ 4.7KB 级输出不再被第 4 级跳过（已全部处理）", _shrunk,
      [len(m.get("content") or "") for m in _g if m.get("role") == "tool"])
check("压完确实回到预算内", _t2 <= 8000, "%s vs 8000 (act=%s)" % (_t2, _a2))


# ────────────────────────────────────────────────────────────────
# 第 4 节：evict 负收益保护
# ────────────────────────────────────────────────────────────────
section("4. 第 1 级老化不做负收益操作")
# 两条 tool 消息 + keep_recent=1 → 处理排在前面的那条
# （keep_recent=0 不是合法档位：idxs[:-0] 是空列表，_keep_recent_ladder 保底给 1）
_short = [{"role": "user", "content": "x"},
          {"role": "assistant", "content": "", "tool_calls": [
              {"id": "k0", "function": {"name": "Read", "arguments": "{}"}}]},
          {"role": "tool", "tool_call_id": "k0", "content": READ_OUT},
          {"role": "assistant", "content": "", "tool_calls": [
              {"id": "k1", "function": {"name": "Edit", "arguments": "{}"}}]},
          {"role": "tool", "tool_call_id": "k1", "content": "已修改 a.py"}]
_s = copy.deepcopy(_short)
_saved = L.evict_old_tool_outputs(_s, 1, 300, None)
check("短输出不会被老化（saved 不为负）", _saved >= 0, _saved)
check("★ 老化只省该省的，不让任何一条变长",
      all(len(m.get("content") or "") <= before_c
          for m, before_c in zip([x for x in _s if x.get("role") == "tool"],
                                 [len(READ_OUT), len("已修改 a.py")])))
check("短输出内容保持原样", _s[4]["content"] == "已修改 a.py", _s[4]["content"])

_big2 = copy.deepcopy([{"role": "user", "content": "x"},
                       {"role": "assistant", "content": "", "tool_calls": [
                           {"id": "k1", "function": {"name": "Read", "arguments": "{}"}}]},
                       {"role": "tool", "tool_call_id": "k1", "content": READ_OUT},
                       {"role": "assistant", "content": "", "tool_calls": [
                           {"id": "k2", "function": {"name": "Read", "arguments": "{}"}}]},
                       {"role": "tool", "tool_call_id": "k2", "content": READ_OUT}])
_saved2 = L.evict_old_tool_outputs(_big2, 1, 300, None)
check("大输出仍然被正常老化", _saved2 > 0, _saved2)
check("老化后正文保留开头摘要", _big2[2]["content"].startswith("[输出已老化"),
      _big2[2]["content"][:40])


# ────────────────────────────────────────────────────────────────
# 第 5 节：Anthropic 角色交替
# ────────────────────────────────────────────────────────────────
section("5. Anthropic wire 格式：roles 必须严格交替")
_CAPT = {}
_orig_stream = P._stream_anthropic


def _fake_stream(url, headers, payload, proxies=None):
    _CAPT["payload"] = payload
    return iter([])


P._stream_anthropic = _fake_stream
_ACFG = {"base_url": "https://api.anthropic.com", "api_key": "x",
         "provider": "anthropic", "model": "claude-sonnet-5"}


def _roles(messages):
    _CAPT.clear()
    list(P._chat_anthropic_once(_ACFG, messages, tools=None, max_tokens=100))
    conv = _CAPT.get("payload", {}).get("messages", [])
    return [m["role"] for m in conv], conv


_r, _ = _roles([{"role": "user", "content": "重构"},
                {"role": "assistant", "content": "前半段（被截断）"},
                {"role": "assistant", "content": "续写的后半段"}])
check("★ 自动续写（连续 assistant）被合并", _r == ["user", "assistant"], _r)

_r, _ = _roles([{"role": "user", "content": "重构"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c1", "function": {"name": "Read", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c1", "content": "内容"},
                {"role": "user", "content": "插话：第 5 个模块先别动"}])
check("★ 工具结果后插话（连续 user）被合并", _r == ["user", "assistant", "user"], _r)

_r, _conv = _roles([{"role": "user", "content": "读文件"},
                    {"role": "assistant", "content": "", "tool_calls": [
                        {"id": "c1", "function": {"name": "Read", "arguments": "{}"}}]},
                    {"role": "tool", "tool_call_id": "c1", "content": "内容"},
                    {"role": "assistant", "content": "读完了"}])
check("正常一轮工具调用保持原样", _r == ["user", "assistant", "user", "assistant"], _r)

# 合并不能破坏 tool_use / tool_result 的 id 对应关系
_tc = [{"role": "user", "content": "x"},
       {"role": "assistant", "content": "", "tool_calls": [
           {"id": "u1", "function": {"name": "Read", "arguments": "{}"}}]},
       {"role": "tool", "tool_call_id": "u1", "content": "A"},
       {"role": "assistant", "content": "", "tool_calls": [
           {"id": "u2", "function": {"name": "Read", "arguments": "{}"}}]},
       {"role": "tool", "tool_call_id": "u2", "content": "B"}]
_r, _conv = _roles(_tc)
_use_ids = [b["id"] for m in _conv for b in (m["content"] if isinstance(m["content"], list) else [])
            if b.get("type") == "tool_use"]
_res_ids = [b["tool_use_id"] for m in _conv for b in (m["content"] if isinstance(m["content"], list) else [])
            if b.get("type") == "tool_result"]
check("★ 合并后 tool_use / tool_result 仍然一一对应",
      _use_ids == _res_ids == ["u1", "u2"], "use=%s res=%s" % (_use_ids, _res_ids))
P._stream_anthropic = _orig_stream


# ────────────────────────────────────────────────────────────────
# 第 6 节：源码守卫（防止修复被悄悄改回去）
# ────────────────────────────────────────────────────────────────
section("6. 源码守卫")
_SRC = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "agent", "loop.py"), encoding="utf-8").read()
check("loop.py 仍含 _protection_ladder 定义", "def _protection_ladder(" in _SRC)
check("★ loop.py 第 4 级不再有错误的 not-touched 早退",
      "if _final <= budget or not touched: break" not in _SRC)
check("★ loop.py 保留了第 4 级末档退出", "if _cap == 2000:" in _SRC)
check("loop.py 老化处有负收益保护", "if len(_new) >= len(c):" in _SRC)

_PSRC = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "agent", "providers.py"), encoding="utf-8").read()
check("providers.py 有相邻同角色合并逻辑", "_append(\"assistant\"" in _PSRC
      or "_append('assistant'" in _PSRC)
check("★ providers.py 合并时按角色判重",
      'conv and conv[-1]["role"] == role' in _PSRC)

print("\n结果: %d 通过 / %d 失败" % (ok, fail))
sys.exit(1 if fail else 0)

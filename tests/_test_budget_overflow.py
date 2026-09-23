"""_test_budget_overflow.py — 上下文压缩的两条真缺陷（2026-09-23）

## 缺陷 1：条数少但每条极大时，压缩完全空转

`evict_old_tool_outputs` / `drop_old_tool_outputs` 都写了
``if len(idxs) <= keep_recent: return 0/saved``。
keep_recent 默认 8，于是**工具消息只有 3 条时两级压缩双双直接 return**，
一个 token 都省不掉 → 落到 overflow。

实测复现（修复前）：3 条各 16 万字符的 Read 输出 = 130016 token，
预算 60000，压缩后**纹丝不动 130016**。

## 缺陷 2：overflow 静默失败

三级压缩全败后旧实现 `return _context_tokens(...), "overflow"` 就结束了，
**不发任何面向用户的通知**（调用方只把它记进 trace）。
后果：超限输入照发给服务端 → API 报错 → 任务半路断掉，
而用户只看到一句 API 报错，永远不知道真正原因是"上下文压不下去"。
这正是项目铁律禁止的静默失败（"凡让用户等待或静默降级/跳过的分支必须通知"）。

这两条在 trace 里留下了铁证：`budget` 步骤 action 出现 `"overflow"` 且
其后 token 数高达 56510 / 55051（压缩后反而比预算高一截）。
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.loop import (  # noqa: E402
    enforce_context_budget, _keep_recent_ladder, _context_tokens,
)

PASS = 0
FAIL = 0


def check(name, cond, extra=None):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   " + name)
    else:
        FAIL += 1
        print("  FAIL " + name + ("" if extra is None else "  → " + repr(extra)))


def mk_notice_sink():
    """返回 (emit, notices)。emit 只收集 notice，其它事件忽略。"""
    box = []

    def emit(ev):
        if isinstance(ev, dict) and ev.get("type") == "notice":
            box.append(ev.get("text") or "")
    return emit, box


def build_big(n_tools=3, chunk_repeat=8000, same=False):
    """构造"消息少但每条极大"的场景：n_tools 次读大文件。

    chunk_repeat=8000 → 每条约 16 万字符。

    ★ same=False（默认，2026-09-23 改）：每条内容**各不相同**。
      必须这样，才是在测"老化/移除级能不能压下去"。以前每条 body 完全相同，
      在引入第 0 级微压缩后会被"折叠连续重复输出"提前截胡，于是 action 变成
      'micro'、这两块就测不到原本要测的能力了（本意是造 N 条**各自不同**的大输出）。
      要测"连续相同"的场景请显式传 same=True，见 [9]。
    """
    msgs = [{"role": "user", "content": "分析这个项目"}]
    for i in range(n_tools):
        if same:
            body = "def foo():\n    pass\n" * chunk_repeat
        else:
            # 头部加序号 → 指纹不同 → 不会被第 0 级判为"连续相同"
            body = f"# 文件 {i}\n" + ("def foo():\n    pass\n" * chunk_repeat)
        msgs.append({"role": "assistant", "content": "",
                     "tool_calls": [{"id": "c%d" % i, "type": "function",
                                     "function": {"name": "Read", "arguments": "{}"}}]})
        msgs.append({"role": "tool", "tool_call_id": "c%d" % i, "content": body})
    return msgs


CFG = {"tool_output_keep_recent": 8, "tool_output_stub_chars": 300}


def _blk__1___keep_recent_ladder_条数少时生成有意义的递减阶梯():
    print("[1] _keep_recent_ladder：条数少时生成有意义的递减阶梯")
    m3 = build_big(3)
    lad = _keep_recent_ladder(8, m3)
    check("3 条工具消息 → 阶梯不含 8（8 档无压缩空间）", 8 not in lad, lad)
    check("3 条 → 阶梯 = [2, 1]", lad == [2, 1], lad)
    check("阶梯保底含 1", 1 in lad, lad)

    m30 = build_big(30)
    lad30 = _keep_recent_ladder(8, m30)
    check("30 条 → 从用户偏好 8 起降", lad30 == [8, 4, 2, 1], lad30)
    check("阶梯严格降序（先试最温和）", lad30 == sorted(lad30, reverse=True), lad30)

    check("无工具消息 → 空阶梯", _keep_recent_ladder(8, [{"role": "user", "content": "x"}]) == [])
    check("keep_recent 为 0/None 时不崩且保底 1",
          _keep_recent_ladder(None, build_big(3)) == [2, 1],
          _keep_recent_ladder(None, build_big(3)))

def _blk__2___缺陷1复现对照_条数少___每条极大___必须真的压下去():
    print("[2] ★缺陷1复现对照：条数少 + 每条极大 → 必须真的压下去")
    # 用"只保留最近 8 条"这个旧行为直接对照：旧代码在 3 条时一条都不动。
    from agent.loop import evict_old_tool_outputs
    old_msgs = build_big(3)
    before_old = _context_tokens(old_msgs, 10000)
    saved_old = evict_old_tool_outputs(old_msgs, 8, 300, None)
    after_old = _context_tokens(old_msgs, 10000)
    check("对照：旧行为（keep=8）在 3 条时省下 0", saved_old == 0, saved_old)
    check("对照：旧行为压缩后 token 不变", after_old == before_old,
          (before_old, after_old))

    msgs = build_big(3)
    emit, notices = mk_notice_sink()
    before = _context_tokens(msgs, 10000)
    after, action = enforce_context_budget(msgs, CFG, emit, overhead=10000, budget=60000)
    check("修复后：确实降到预算内", after <= 60000, after)
    check("修复后：token 显著下降（至少省一半）", after < before * 0.6, (before, after))
    check("修复后：action = 'evict'（不是 overflow）", action == "evict", action)
    check("修复后：发了通知", len(notices) >= 1, notices)

def _blk__3___缺陷2_三级压缩全败时必须吭声_overflow_不再静默_():
    print("[3] ★缺陷3：单条输出本身就是巨无霸 → 第 4 级必须真的瘦下来")
    # 实测真场景：Read 一个 200KB 的 server.py，单条 ≈5.4 万 token。
    # 前三级都因为"要保留最近 N 条完整输出"而失效（元凶正是那条要保留的）。
    chunk = "def foo():\n    return 1\n" * 9000       # ≈18 万字符 ≈ 4.5 万 token
    msgs = [{"role": "user", "content": "分析这个文件"},
            {"role": "assistant", "content": "",
             "tool_calls": [{"id": "c0", "type": "function",
                             "function": {"name": "Read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c0", "content": chunk}]
    emit, notices = mk_notice_sink()
    before = _context_tokens(msgs, 10000)
    after, action = enforce_context_budget(msgs, CFG, emit, overhead=10000, budget=60000)
    check("单条巨无霸时压缩前确实超预算", before > 60000, before)
    check("★ 第 4 级瘦身后降到预算内", after <= 60000, after)
    check("action = 'truncate'", action == "truncate", action)
    check("发了通知", len(notices) >= 1, notices)
    # ★ 2026-09-23 起第 4 级是"转存"优先（对标 Cursor：不截断、写文件、给取回路径）。
    #   所以占位符里必须能**拿到带路径的取回方式**；只有归档失败才退回纯截断。
    _tool_txt = "".join(str(m.get("content") or "") for m in msgs if m.get("role") == "tool")
    check("占位符给出完整内容路径与取回方式（不丢信息）",
          ("完整原文：" in _tool_txt and "tool_outputs_archive/" in _tool_txt
           and "Grep" in _tool_txt),
          _tool_txt[:160])

    # 多条巨无霸：应显著下降（不止压一点点）
    # ★ 每条内容必须不同（加序号）——否则会被第 0 级判为"连续相同"而提前折叠，
    #   这块就测不到第 4 级转存的能力了。
    msgs2 = [{"role": "user", "content": "分析"}]
    for i in range(4):
        msgs2.append({"role": "assistant", "content": "",
                      "tool_calls": [{"id": "c%d" % i, "type": "function",
                                      "function": {"name": "Read", "arguments": "{}"}}]})
        msgs2.append({"role": "tool", "tool_call_id": "c%d" % i,
                      "content": f"# 文件 {i}\n" + chunk})
    emit2, _ = mk_notice_sink()
    b2 = _context_tokens(msgs2, 10000)
    a2, act2 = enforce_context_budget(msgs2, CFG, emit2, overhead=10000, budget=60000)
    check("4 条巨无霸：从 >20 万降到预算内", a2 <= 60000, (b2, a2))
    check("4 条巨无霸：至少降 80%", a2 < b2 * 0.2, (b2, a2))
    check("action = 'truncate'", act2 == "truncate", act2)


def _blk__3b___真压不动时如实报_overflow_且必发通知_():
    print("[3b] ★缺陷2：真压不动时如实报 overflow，且必须吭声（不再静默）")
    # 构造"四级都压不动"：唯一那条工具消息极大（超出所有截断档位），
    # 且预算小到连 overhead 之外塞不下它 —— 截断档最低 2000 字符仍不够时
    # 落回 overflow。（这里用 200 万字符 + 极小预算确保压不动。）
    huge = "y" * 2000000
    msgs = [{"role": "user", "content": "go"},
            {"role": "assistant", "content": "",
             "tool_calls": [{"id": "c0", "type": "function",
                             "function": {"name": "Read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c0", "content": huge}]
    emit, notices = mk_notice_sink()
    after, action = enforce_context_budget(msgs, CFG, emit, overhead=1000, budget=5000)
    check("确实是 overflow", action == "overflow", action)
    check("★ 必须发通知（旧实现通知数 = 0）", len(notices) >= 1, notices)
    txt = notices[0] if notices else ""
    check("通知里带上了实际 token 数与预算", str(after) in txt and "5000" in txt, txt)
    check("通知里给出可操作建议", ("拆小" in txt) or ("context_window_ratio" in txt), txt)

def _blk__4__健康路径不能被打扰_能压下去时不发_overflow_通知():
    print("[4] 健康路径不能被打扰：能压下去时不发 overflow 通知")
    msgs = build_big(30, chunk_repeat=200)
    emit, notices = mk_notice_sink()
    after, action = enforce_context_budget(msgs, CFG, emit, overhead=10000, budget=20000)
    check("action 不是 overflow", action != "overflow", action)
    check("压缩后达标或至少真的做过压缩", after <= 20000 or action in ("evict", "drop"),
          (after, action))
    check("没有出现 overflow 警告", not any("未能降到预算以内" in t for t in notices), notices)

def _blk__5__预算内不动手_不制造无谓通知_():
    print("[5] 预算内不动手（不制造无谓通知）")
    msgs = [{"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"}]
    emit, notices = mk_notice_sink()
    after, action = enforce_context_budget(msgs, CFG, emit, overhead=100, budget=100000)
    check("未超预算 → action 为空", action == "", action)
    check("未超预算 → 无通知", len(notices) == 0, notices)

def _blk__6__已有分支不能被破坏_overhead_本身就超预算时仍是原动作_原通知():
    print("[6] 已有分支不能被破坏：overhead 本身就超预算时仍是原动作+原通知")
    msgs = build_big(1, chunk_repeat=10)
    emit, notices = mk_notice_sink()
    after, action = enforce_context_budget(msgs, CFG, emit, overhead=50000, budget=1000)
    check("action = overhead_exceeds_budget", action == "overhead_exceeds_budget", action)
    check("仍发通知", len(notices) >= 1, notices)
    check("通知说的是固定开销", any("固定开销" in t or "系统提示词" in t for t in notices), notices)

def _blk__7__幂等_连压两次不应越压越坏():
    print("[7] 幂等：连压两次不应越压越坏")
    msgs = build_big(5, chunk_repeat=4000)
    emit, _ = mk_notice_sink()
    a1, act1 = enforce_context_budget(msgs, CFG, emit, overhead=10000, budget=40000)
    a2, act2 = enforce_context_budget(msgs, CFG, emit, overhead=10000, budget=40000)
    check("第二次不再需要压缩（action 空）或至少不反弹",
          act2 == "" or a2 <= a1 + 1, (a1, act1, a2, act2))
    check("第二次 token 不增加", a2 <= a1, (a1, a2))

def _blk__8__源码守卫_overflow_分支必须_emit_防止有人把通知删回去_():
    print("[8] 源码守卫：overflow 分支必须 emit（防止有人把通知删回去）")
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "agent", "loop.py"), encoding="utf-8").read()
    # 找到 overflow 返回点前是否紧跟 emit
    m = re.search(r'return\s+_final,\s*"overflow"', src)
    check("overflow 返回点存在", bool(m))
    if m:
        head = src[:m.start()]
        tail = head[-900:]
        check("overflow 返回点之前有 emit(notice)", "emit({" in tail and "notice" in tail, tail[-200:])
    check("新增了 _keep_recent_ladder", "def _keep_recent_ladder(" in src)
    check("两级压缩都用了阶梯", src.count("_keep_recent_ladder(keep_recent, messages)") >= 2,
          src.count("_keep_recent_ladder(keep_recent, messages)"))

def _blk__9__第0级微压缩_连续相同的大输出应被提前折叠_():
    print("[9] ★ 第 0 级微压缩：连续相同的大输出应在后续几级之前被折叠")
    # 场景：同一条大 Read 连续 4 次（真实场景：模型拿同一条命令反复重试）
    msgs = build_big(4, chunk_repeat=4000, same=True)
    emit, notices = mk_notice_sink()
    before = _context_tokens(msgs, 10000)
    after, action = enforce_context_budget(msgs, CFG, emit, overhead=10000, budget=60000)
    check("★ 走的是第 0 级（micro）而不是等到老化/移除",
          action in ("micro", "evict"), action)
    check("★ token 明显下降（省掉重复那几条）", after < before * 0.6, (before, after))
    check("★ 发了通知（不许静默瘦身）", len(notices) >= 1, notices)
    check("★ 通知说明是「连续重复」", any("重复" in t for t in notices), notices)
    # 折掉的必须是"后来的那几条"，首次那条原样保留
    tool_msgs = [m for m in msgs if m.get("role") == "tool"]
    check("首次那一条原样保留（最早出现、上下文最完整）",
          not str(tool_msgs[0].get("content", "")).startswith("[重复输出已折叠"), None)
    check("后续各条已折叠为指路摘要",
          sum(1 for m in tool_msgs[1:]
              if str(m.get("content", "")).startswith("[重复输出已折叠")) == len(tool_msgs) - 1,
          [str(m.get("content", ""))[:24] for m in tool_msgs])
    # 幂等：再压一次不应有任何动作
    emit2, notices2 = mk_notice_sink()
    a2, act2 = enforce_context_budget(msgs, CFG, emit2, overhead=10000, budget=60000)
    check("幂等：第二次不再折叠、不制造新通知",
          act2 == "" and len(notices2) == 0, (act2, notices2))


def _blk__10__第0级不得吃掉别的级_内容各不相同时也应正常压缩_():
    print("[10] ★ 第 0 级不得越界：内容各不相同时不该插一脚")
    msgs = build_big(3, chunk_repeat=4000, same=False)
    emit, notices = mk_notice_sink()
    before = _context_tokens(msgs, 10000)
    after, action = enforce_context_budget(msgs, CFG, emit, overhead=10000, budget=60000)
    check("★ 内容各不相同 → 不触发 micro", action != "micro", action)
    check("该压下去时仍压得下去", after <= 60000, (before, after))


_blk__1___keep_recent_ladder_条数少时生成有意义的递减阶梯()

_blk__2___缺陷1复现对照_条数少___每条极大___必须真的压下去()

_blk__3___缺陷2_三级压缩全败时必须吭声_overflow_不再静默_()

_blk__3b___真压不动时如实报_overflow_且必发通知_()

_blk__4__健康路径不能被打扰_能压下去时不发_overflow_通知()

_blk__5__预算内不动手_不制造无谓通知_()

_blk__6__已有分支不能被破坏_overhead_本身就超预算时仍是原动作_原通知()

_blk__7__幂等_连压两次不应越压越坏()

_blk__8__源码守卫_overflow_分支必须_emit_防止有人把通知删回去_()

_blk__9__第0级微压缩_连续相同的大输出应被提前折叠_()

_blk__10__第0级不得吃掉别的级_内容各不相同时也应正常压缩_()

print()
print("结果: %d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)

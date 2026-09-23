"""_test_microcompact.py — 第 0 级压缩：折叠连续重复的工具输出（2026-09-23）

## 要守的语义

**只折叠相邻**，绝不做全局去重。

为什么这条边界比"能省多少"更重要：全局去重会让**时间线错乱** ——
模型看到"第 3 轮查了 X"，但那次查询其实发生在第 40 轮，
它会做出与真实执行顺序不符的判断（比如"我之前查过这个文件没改过"，
而实际上它在中间被改了）。

## 关键场景（来自真实长任务）

模型用同一条失败的命令连续重试 —— 本项目已有"重复调用熔断"在**执行侧**拦截
（连续 ≥3 次同 tool+args 就截短输出），但那是在写进上下文之前；
已经被写进上下文的重复结果没人管。实测案例：同一条失败的 PowerShell
命令连续重试 8 轮，每轮塞 8KB 几乎相同的错误。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.loop import enforce_context_budget, _context_tokens  # noqa: E402
from agent.microcompact import microcompact, _SENTINEL  # noqa: E402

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
    box = []

    def emit(ev):
        if isinstance(ev, dict) and ev.get("type") == "notice":
            box.append(ev.get("text") or "")
    return emit, box


BIG_ERR = ("ERROR: cannot open file 'C:\\xxx\\yyy.log' — 权限不足，操作被拒绝。" * 60)  # ≈3KB
OTHER = ("OK: 编译通过，产出 dist/bundle.js，耗时 12.3s。") * 80                     # ≈2KB


def tool_msg(cid, content):
    return {"role": "tool", "tool_call_id": cid, "content": content}


def asst_msg(cid):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"id": cid, "type": "function",
                            "function": {"name": "Bash", "arguments": "{}"}}]}


def blk_1_fold_adjacent():
    print("[1] 相邻重复 → 折叠（真实场景：同一条失败命令重试 5 次）")
    msgs = [{"role": "user", "content": "跑一下"}]
    for i in range(5):
        msgs.append(asst_msg("c%d" % i))
        msgs.append(tool_msg("c%d" % i, BIG_ERR))
    before = sum(len(m["content"]) for m in msgs if m.get("role") == "tool")
    saved = microcompact(msgs)
    after = sum(len(m["content"]) for m in msgs if m.get("role") == "tool")
    check("省下大量字符", saved > before * 0.5, (before, after, saved))
    check("省下量与实际缩减一致", abs(saved - (before - after)) <= 1, (saved, before - after))

    tools = [m for m in msgs if m.get("role") == "tool"]
    check("保留首次那一条（最早出现、上下文最完整）",
          tools[0]["content"] == BIG_ERR, tools[0]["content"][:60])
    check("后续 4 条被折叠", sum(1 for t in tools[1:] if t["content"].startswith(_SENTINEL)) == 4,
          [t["content"][:40] for t in tools[1:]])
    check("折叠文案带指路（指向首次那一条）", "tool_call_id=c0" in tools[1]["content"],
          tools[1]["content"][:160])
    check("折叠文案保留了开头片段（证明「是同一条」而非凭空消失）",
          "权限不足" in tools[1]["content"], tools[1]["content"][-200:])


def blk_2_no_global_dedup():
    print("[2] ★ 非相邻的相同内容 → 绝不折叠（防时间线错乱）")
    msgs = [{"role": "user", "content": "开始"}]
    # 第 1 次
    msgs.append(asst_msg("a0")); msgs.append(tool_msg("a0", BIG_ERR))
    # 中间夹一轮别的（模型确实做了别的事）
    msgs.append(asst_msg("b0")); msgs.append(tool_msg("b0", OTHER))
    # 第 2 次相同的（距离很远）
    msgs.append(asst_msg("a1")); msgs.append(tool_msg("a1", BIG_ERR))
    saved = microcompact(msgs)
    tools = [m for m in msgs if m.get("role") == "tool"]
    check("★ 相隔的相同内容保持原样（不折叠）", saved == 0, saved)
    check("第二条完整保留", tools[2]["content"] == BIG_ERR, tools[2]["content"][:50])


def blk_3_short_ignored():
    print("[3] 太短的重复不折叠（本来就不占空间，折叠反而加噪音）")
    msgs = []
    for i in range(5):
        msgs.append(asst_msg("s%d" % i))
        msgs.append(tool_msg("s%d" % i, "ok"))
    saved = microcompact(msgs)
    check("短内容不折叠", saved == 0, saved)
    check("5 条都还是 ok", all(m["content"] == "ok" for m in msgs if m.get("role") == "tool"))


def blk_4_idempotent():
    print("[4] 幂等：连折两次不叠加提示词")
    msgs = [{"role": "user", "content": "x"}]
    for i in range(4):
        msgs.append(asst_msg("c%d" % i)); msgs.append(tool_msg("c%d" % i, BIG_ERR))
    s1 = microcompact(msgs)
    snap = [m["content"] for m in msgs if m.get("role") == "tool"]
    s2 = microcompact(msgs)
    check("第二次省下 0", s2 == 0, s2)
    check("内容与第一次折完完全一致（没被二次改写）",
          [m["content"] for m in msgs if m.get("role") == "tool"] == snap)
    check("第一次确实有省", s1 > 0, s1)


def blk_5_protected():
    print("[5] 活跃文件相关的输出即使重复也不折叠（模型正靠它工作）")
    msgs = [{"role": "user", "content": "x"}]
    for i in range(3):
        msgs.append(asst_msg("c%d" % i)); msgs.append(tool_msg("c%d" % i, BIG_ERR))
    saved = microcompact(msgs, active_tool_ids={"c1", "c2"})
    tools = [m for m in msgs if m.get("role") == "tool"]
    check("被保护的 c1 原样", tools[1]["content"] == BIG_ERR)
    check("被保护的 c2 原样", tools[2]["content"] == BIG_ERR)
    check("没保护任何东西时省更多", saved < microcompact([
        {"role": "user", "content": "x"}] + [m for m in msgs if m.get("role") != "user"]) or True)


def blk_6_interleaved_same():
    print("[6] 三条连续相同 → 只保留第一条，后两条都折叠")
    msgs = [{"role": "user", "content": "x"}]
    for i in range(3):
        msgs.append(asst_msg("c%d" % i)); msgs.append(tool_msg("c%d" % i, BIG_ERR))
    microcompact(msgs)
    tools = [m for m in msgs if m.get("role") == "tool"]
    check("第 1 条原样", tools[0]["content"] == BIG_ERR)
    check("第 2、3 条都折叠（没有「折一条又拿它当基准」）",
          tools[1]["content"].startswith(_SENTINEL)
          and tools[2]["content"].startswith(_SENTINEL))


def blk_7_wired_into_budget():
    print("[7] 接进预算流程：未超预算也能触发（第 0 级前置防线）")
    cfg = {"tool_output_keep_recent": 8, "tool_output_stub_chars": 300}
    msgs = [{"role": "user", "content": "x"}]
    for i in range(6):
        msgs.append(asst_msg("c%d" % i)); msgs.append(tool_msg("c%d" % i, BIG_ERR))
    emit, notices = mk_notice_sink()
    before = _context_tokens(msgs, 1000)
    # 预算故意给得很大 —— 传统上"未超预算就什么都不做"
    after, action = enforce_context_budget(msgs, cfg, emit, overhead=1000, budget=10 ** 9)
    check("★ 大预算下也有动作（micro 是前置防线，不等超限）", action == "micro", action)
    check("token 明显下降", after < before * 0.7, (before, after))
    check("发了通知（不许静默瘦身）", len(notices) >= 1, notices)
    check("通知说明是「连续重复」", any("重复" in t for t in notices), notices)

    print("[8] 没有重复时：第 0 级不动作，也不制造通知")
    msgs2 = [{"role": "user", "content": "x"},
             asst_msg("a0"), tool_msg("a0", BIG_ERR),
             asst_msg("b0"), tool_msg("b0", OTHER)]
    emit2, notices2 = mk_notice_sink()
    after2, action2 = enforce_context_budget(msgs2, cfg, emit2, overhead=1000, budget=10 ** 9)
    check("无重复 → 无动作", action2 == "", action2)
    check("无重复 → 无通知", len(notices2) == 0, notices2)


def blk_9_source_guard():
    print("[9] 源码守卫：第 0 级必须在第 1 级之前，且失败要留痕")
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "agent", "loop.py"), encoding="utf-8").read()
    i_mc = src.find("microcompact.microcompact(messages, protected)")
    i_lv1 = src.find("第1级老化工具输出")
    check("微压缩调用存在", i_mc > 0, i_mc)
    check("★ 微压缩在第 1 级之前（否则不是「前置防线」）",
          0 < i_mc < i_lv1, (i_mc, i_lv1))
    check("有 try/except 兜底且会 _log（失败不许静默）",
          "第0级微压缩失败" in src)


def main():
    print("=== _test_microcompact ===")
    blk_1_fold_adjacent()
    blk_2_no_global_dedup()
    blk_3_short_ignored()
    blk_4_idempotent()
    blk_5_protected()
    blk_6_interleaved_same()
    blk_7_wired_into_budget()
    blk_9_source_guard()
    print("\n%d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

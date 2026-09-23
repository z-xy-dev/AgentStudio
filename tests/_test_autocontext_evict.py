# -*- coding: utf-8 -*-
"""自动检索注入的可老化性测试（2026-09-23）。

背景（实测真缺陷）：
  agent/loop.py 把 auto_context 的检索结果（top_k=8 × 600 字符 ≈ 1300 token）
  **拼接进 user 消息的 content**。而 evict_old_tool_outputs / drop_old_tool_outputs
  只处理 role=="tool"，永远碰不到它 —— 这 1300 token 会跟着整个会话一路重发到结束。
  一轮 20 次模型调用就是 2.6 万 token 白烧。

本测试锁定三件事：
  1. 首轮（注入就在最后一条 user 消息里）：必须完整保留 —— 那正是它有用的时候。
  2. 后续轮次（已有更新的 user 消息）：必须被换成占位符，且长度大幅下降。
  3. 幂等：重复调用不会再变、也不会报错；标记被清掉后不再重复处理。

运行：python tests/_test_autocontext_evict.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.loop import evict_old_tool_outputs, _AUTO_CTX_STUB

PASS = []
FAIL = []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  PASS  " if cond else "  FAIL  ") + name + (("   " + extra) if extra else ""))


MARK = "═══ 自动检索的相关代码 ═══"


def _mk_injection(n=8, per=600):
    """造一段与 loop.py 注入等长的假检索结果。"""
    body = "\n".join(
        f"--- [{MARK}] file{i}.py:L{i} (score 3.{i}) ---\n" + ("x" * per)
        for i in range(n)
    )
    return "\n" + body


def _mk_messages(last_user_is_injected=True, n_tools=0):
    inj = _mk_injection()
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "开始吧" + inj, "auto_ctx": True},
        {"role": "assistant", "content": "好的"},
    ]
    for i in range(n_tools):
        msgs.append({"role": "tool", "content": f"tool-out-{i} " + ("y" * 800)})
    if not last_user_is_injected:
        # 又来了一个新的用户消息 → 之前那条注入已经不是"最后一轮"了
        msgs.append({"role": "user", "content": "继续"})
    return msgs


print("=== 1. 首轮：注入在最后一条 user 消息里 → 必须完整保留 ===")
msgs = _mk_messages(last_user_is_injected=True, n_tools=0)
before = len(msgs[1]["content"])
saved = evict_old_tool_outputs(msgs, keep_recent=8)
after = len(msgs[1]["content"])
check("首轮注入长度不变", before == after, f"{before} -> {after}")
check("首轮不误报节省", saved == 0, f"saved={saved}")
check("首轮标记仍保留", msgs[1].get("auto_ctx") is True)

print()
print("=== 2. 后续轮次：已有更新的 user 消息 → 必须老化 ===")
msgs = _mk_messages(last_user_is_injected=False, n_tools=0)
before = len(msgs[1]["content"])
saved = evict_old_tool_outputs(msgs, keep_recent=8)
after = len(msgs[1]["content"])
check("后续轮次被砍短", after < before * 0.2, f"{before} -> {after} chars")
check("砍短幅度计入 saved", saved >= before - after - 5, f"saved={saved}")
check("老化的那条含占位提示", _AUTO_CTX_STUB.strip()[:12] in msgs[1]["content"])
check("老化后标记被清掉", "auto_ctx" not in msgs[1])
check("保留了注入前的正文", msgs[1]["content"].startswith("开始吧"))
check("最后一条 user（新的）未被触碰", msgs[-1]["content"] == "继续")

print()
print("=== 3. 幂等：重复调用不再变化 ===")
snap = msgs[1]["content"]
saved2 = evict_old_tool_outputs(msgs, keep_recent=8)
check("二次调用长度不变", msgs[1]["content"] == snap)
check("二次调用 saved=0", saved2 == 0, f"saved={saved2}")

print()
print("=== 4. 与 tool 老化共存（真实长会话形状）===")
msgs = _mk_messages(last_user_is_injected=False, n_tools=20)
inj_before = len(msgs[1]["content"])
saved = evict_old_tool_outputs(msgs, keep_recent=8)
inj_after = len(msgs[1]["content"])
check("注入被老化", inj_after < inj_before * 0.2)
tool_at = {i: len(m["content"]) for i, m in enumerate(msgs) if m.get("role") == "tool"}
early = [v for k, v in tool_at.items() if list(tool_at).index(k) < len(tool_at) - 8]
check("早期 tool 输出也被老化", all(v < 400 for v in early), f"n={len(early)}")
check("saved 为正数", saved > 0, f"saved={saved}")

print()
print("=== 5. 无标记的普通 user 消息不受影响 ===")
msgs = [{"role": "user", "content": "普通消息，没有注入"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "再来一条"}]
saved = evict_old_tool_outputs(msgs, keep_recent=8)
check("普通消息长度不变", len(msgs[0]["content"]) == len("普通消息，没有注入"))
check("普通消息 saved=0", saved == 0)

print()
print("=" * 50)
print(f"PASS {len(PASS)}   FAIL {len(FAIL)}")
if FAIL:
    for f in FAIL:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")

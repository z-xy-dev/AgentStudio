"""端到端：第 0 级微压缩必须在**真实的 run_agent 循环**里生效并落盘通知。

═══ 为什么光有单元测试不够（2026-09-23 第十五轮）═══

`_test_microcompact.py` 证明的是"microcompact 这个函数本身对"，
`_test_budget_overflow.py` 的 [9] 证明的是"enforce_context_budget 会调它"。
两者都是**组件级**证据。但项目铁律是"凡涉及跨组件链路，必须端到端真跑一遍"——
上一轮正因为只跑单测，功能以"看起来完成了"的状态上线、在真实长任务里悄悄失效
（`Grep` 永远无匹配），排查极贵。

所以这里用 **mock provider 强制模型重复同一条工具调用**（不依赖模型自觉），
把整条链路跑通：

    mock 模型产出重复 tool_call
      → 工具真执行、结果真进 messages
      → 下一轮 enforce_context_budget 命中第 0 级
      → 折叠 + emit notice
      → notice **落盘**（刷新后仍在，不是一次性 SSE）

★ 为什么必须 mock 而不能靠真实模型：实测真跑时，模型发现"路径不在项目内"后
  **只读 1 次就停了**（它很聪明，不会照做无脑重试 4 次）——靠模型自愿制造重复
  是不可靠的，测试会随机红。强制重复才能稳定复现。
"""

import os
import sys
import json
import shutil
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import agent.loop as L  # noqa: E402

_pass = 0
_fail = 0


def check(name, cond, extra=""):
    global _pass, _fail
    if cond:
        _pass += 1
        print(f"  ok   {name}")
    else:
        _fail += 1
        print(f"  FAIL {name}" + (f"  → {extra}" if extra != "" else ""))


class _FakeTrace:
    def __init__(self, *a, **k):
        self.model_id = "test"
        self.status = "running"

    def set_status(self, s):
        self.status = s

    def record_model_call(self, *a, **k):
        pass

    def record_tool_call(self, *a, **k):
        pass

    def record_budget_action(self, *a, **k):
        pass


# 一个"永远返回同一条工具调用"的假模型：连续 N 次产出完全相同的 Bash 调用。
# 这样的工具结果指纹必然相同 → 第 0 级应当折叠掉第 2..N 条。
# ★ 为什么用 Bash cat 一个大文件而不是 Read 一个不存在的路径：
#   Read 失败时输出只有几十字符，**低于 400 字符的指纹门槛**，永远折不掉
#   （实测：输出长度=67，第 0 级无事可做）。必须让每次输出又大又完全一致。
_REPEAT_N = 4
_FIXTURE_NAME = "_mc_e2e_big.txt"
# 8KB 固定内容（无时间戳/随机数 → 每次输出完全一致）
_FIXTURE_BODY = ("error: cannot open shared object file: No such file or directory\n"
                 "  at module loader (internal/modules/cjs/loader.js:1010)\n") * 100


def _make_repeating_chat(state):
    def fake_chat(cfg, messages, tools=None, max_tokens=8192, temperature=0.7, **kwargs):
        state["turn"] += 1
        if state["turn"] > _REPEAT_N:
            yield {"type": "text", "text": "好了，我停下了。"}
            yield {"type": "done", "finish_reason": "stop"}
            return
        # 产出完全相同的 tool_call（args 也一样 → 结果也一样）
        # ★ 事件格式必须是 {"type":"tool_calls","calls":[{...}]}（见 providers.py），
        #   不是 "tool_call"+tool_calls —— 写错的话循环会认为"助手没产出工具调用"
        #   而直接结束（实测：第 1 轮就退出，只剩 1 次调用）。
        yield {"type": "tool_calls",
               "calls": [{"id": "c-same", "type": "function",
                          "function": {"name": "Bash",
                                       "arguments": json.dumps(
                                           {"command": f"cat {_FIXTURE_NAME}"})}}]}
        yield {"type": "done", "finish_reason": "tool_calls"}
    return fake_chat


def _run(agent_cfg, conv_id, project_dir):
    state = {"turn": 0, "folded_msgs": None}
    L.providers.chat = _make_repeating_chat(state)
    L.harness.TraceRecorder = _FakeTrace
    L.harness.call_cost_cny = lambda *a, **k: 0.0

    # ★ 抓取"被折叠后的消息列表"：microcompact 是**原地修改** messages 的，
    #   而 run_agent 只返回最终文本、不返回 messages。所以包一层记录实参引用，
    #   循环结束后读它即可看到折叠产物（比去猜会话落盘路径可靠得多）。
    _orig_mc = L.microcompact.microcompact

    def _spy(messages, active_tool_ids=None):
        state["folded_msgs"] = messages
        return _orig_mc(messages, active_tool_ids)

    L.microcompact.microcompact = _spy

    events = []

    def emit(e):
        events.append(e)

    config = {"main": {"id": "test", "provider": "openai-compatible", "model": "x"},
              "agent": agent_cfg}
    try:
        produced = L.run_agent(
            new_user={"content": "反复读同一个文件"},
            history=[],
            project_dir=project_dir,
            config=config,
            emit=emit,
            permission_callback=None,
            abort_check=None,
            conv_id=conv_id,
            plan_callback=None,
            balance_watch=None,
        )
    finally:
        L.microcompact.microcompact = _orig_mc
    return events, produced, state


_tmp = tempfile.mkdtemp(prefix="_tmp_mc_e2e_")
try:
    conv_id = "mce2e"
    # fixture：一个 8KB 的固定内容文件，供 Bash cat 反复读取（输出完全一致）
    with open(os.path.join(_tmp, _FIXTURE_NAME), "w", encoding="utf-8") as f:
        f.write(_FIXTURE_BODY)

    # ★ 预算必须比"固定开销"（system prompt + 24 个工具 schema ≈ 9925 token）大，
    #   否则会命中 overhead_exceeds_budget 短路、**整个压缩流程被跳过**，
    #   第 0 级自然也轮不到（第一版设 4000 就是这样假红的）。
    #   这里设 30000：足够容纳 overhead，又小到能被 4 条 8KB 重复输出顶爆。
    agent_cfg = {
        "max_context_tokens": 30000,
        "context_window_ratio": 1.0,
        "tool_output_keep_recent": 8,
        "tool_output_stub_chars": 300,
        "long_task_mode": False,
        "enable_auto_retrieval": False,
    }

    print("[1] 端到端：mock 模型重复 4 次相同工具调用 → 第 0 级应折叠")
    events, produced, state = _run(agent_cfg, conv_id, _tmp)

    check("mock 模型确实产出了工具调用（前提成立，否则测试没意义）",
          state["turn"] >= 2, state["turn"])

    notices = [e.get("text", "") for e in events if e.get("type") == "notice"]
    check("★ 出现了「连续重复」相关的通知（第 0 级在真实循环里生效）",
          any("重复" in t for t in notices), notices[:5])

    # ★ 注意：会话落盘是 **server.py 的职责**（路由里调 save_conversation），
    #   run_agent 只返回消息历史、自己不写会话文件。所以"通知落盘"这一层
    #   由 `_test_notice_persist.py`（23 项）负责，本测试**不越层断言**——
    #   第一版在这里找会话文件找不到，是测试搞错了职责边界，不是产品缺陷。

    # 折叠结果校验：run_agent 返回的消息历史里应出现哨兵
    print("[2] 折叠产物真的写进了**消息历史**（不是只发了通知）")
    msgs = state.get("folded_msgs") or []
    check("抓到被处理的消息列表（前提成立）", len(msgs) > 0, len(msgs))
    tool_txt = "".join(str(m.get("content") or "") for m in msgs
                       if isinstance(m, dict) and m.get("role") == "tool")
    check("★ 工具消息里出现折叠哨兵（确实折叠过）",
          "[重复输出已折叠" in tool_txt, tool_txt[:300])
    if "[重复输出已折叠" in tool_txt:
        check("★ 哨兵带指路（告诉模型原文在哪一条）",
              "tool_call_id=" in tool_txt, tool_txt[:400])
        check("★ 哨兵保留了开头片段（证明是同一条而非凭空消失）",
              "前 200 字符" in tool_txt, tool_txt[:400])
    # ★ 首次那一条必须原样保留（时间线锚点不能丢）
    tool_msgs = [m for m in msgs if isinstance(m, dict) and m.get("role") == "tool"]
    if tool_msgs:
        check("★ 首次那一条原样保留（最早出现、上下文最完整）",
              not str(tool_msgs[0].get("content", "")).startswith("[重复输出已折叠"),
              None)

finally:
    shutil.rmtree(_tmp, ignore_errors=True)
    # ★ 测试会在**真实项目** data/conversations/ 下落一个会话文件，必须清掉，
    #   否则每跑一次测试就多一个垃圾会话（污染用户界面）。
    _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _cf = os.path.join(_root, "data", "conversations", f"{conv_id}.json")
    if os.path.isfile(_cf):
        try:
            os.remove(_cf)
        except Exception as _e:
            print(f"  (清理会话文件失败，请手工删除 {_cf}: {_e})")


print()
print(f"{_pass} passed, {_fail} failed")
sys.exit(0 if _fail == 0 else 1)

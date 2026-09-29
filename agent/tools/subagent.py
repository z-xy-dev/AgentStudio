"""AgentStudio agent tools - subagent."""
import os
import re
import json
import subprocess
import glob as globlib
import time
import tempfile
import threading
import queue
import uuid
import sys
import difflib
from collections import OrderedDict

from .. import providers
from .. import substate
from ..ignore import load_ignore
from .helpers import (
    _tool_log,
    _smart_decode,
    _strip_ansi,
    _extract_preview_url,
)


# ══════════════════════════════════════════════════════════════════════
# 子 Agent 的上下文预算（2026-09-23）
#
# 主 Agent（loop.py）有一套完整的上下文治理：预算按模型窗口算、三级压缩、
# 活跃文件保护、工具输出按预算自适应上限。子 Agent 这条路径上**一个都没有**
# —— 它跑的是同一个模型、同样的文件，却拿着无界的 messages 去撞窗口。
#
# 这组函数把最必要的两级搬过来（老化 + 移除），**刻意不做 LLM 摘要**：
# 子 Agent 本身是主 Agent 用来省 token 的装置，让它自己再调一次模型做摘要
# 属于越权（用户看不到这笔开销，也没法配置用哪个模型压）。
# 子 Agent 的产物是**最后那段结论**，中间过程的老化不影响结论质量。
# ══════════════════════════════════════════════════════════════════════

# 子 Agent 的单条工具输出上限。比主 Agent 的默认值（6000）小：
# 子 Agent 的产出是"结论"，不需要在主上下文里保留大量原始输出样本。
SUB_TOOL_OUT_MAX = 5000
# 老化/移除时保留最近几条完整输出
SUB_KEEP_RECENT = 6
# 拿到预算后至少留这么多（免得配置成 0 时把子 Agent 弄哑）
SUB_MIN_BUDGET = 24000


def _est_tokens_rough(text):
    """粗估 token 数：CJK 约 1.6 字符/token，其余约 4 字符/token。

    刻意不复用 loop._est_tokens —— 那会引入 tools → loop 的循环导入。
    这里只需要"够用"的估算（判断要不要压缩），不需要精确计价。
    """
    s = str(text or "")
    if not s:
        return 0
    cjk = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
    other = len(s) - cjk
    return int(cjk / 1.6 + other / 4.0) + 1


def _est_messages_tokens(messages):
    total = 0
    for m in (messages or []):
        if not isinstance(m, dict):
            continue
        c = m.get("content")
        if isinstance(c, str):
            total += _est_tokens_rough(c)
        # ★ 推理模型：reasoning_content 每轮实际随请求重发，必须计入预算，
        #   否则推理模型场景下子 Agent 的压缩触发点会系统性偏晚（与主循环同口径）
        rc = m.get("reasoning_content")
        if rc:
            total += _est_tokens_rough(rc)
        for tc in (m.get("tool_calls") or []):
            fn = (tc or {}).get("function") or {}
            total += _est_tokens_rough(fn.get("arguments"))
        total += 8  # 每条消息的固定结构开销
    return total


def _resolve_subagent_budget(config, prov_cfg):
    """算出子 Agent 的上下文预算（token）。

    口径与主 Agent 一致：模型窗口 × context_window_ratio。
    ratio 读取顺序：agent.context_window_ratio（显式）> agent.context_profile（预设）
    > 默认 0.6（保守兜底）。
    拿不到窗口时退回一个保守的绝对值 —— 宁可早点压缩，
    也不要赌一个未知窗口然后撞墙。
    """
    try:
        ctx_window = 0
        cw = (prov_cfg or {}).get("context_window")
        if cw:
            ctx_window = int(cw)
        if ctx_window <= 0:
            # 按模型的 context_window 字段查（prov_cfg 可能只带了 key/endpoint）
            _mid = str((prov_cfg or {}).get("id") or (prov_cfg or {}).get("model") or "")
            for m in ((config or {}).get("models") or []):
                if _mid and (str(m.get("id")) == _mid or str(m.get("name")) == _mid):
                    ctx_window = int(m.get("context_window") or 0)
                    break
        if ctx_window <= 0:
            ctx_window = 128000  # 保守默认

        # 读 profile：与主 Agent 同一套预设（short_task=0.55 / large_project=0.85）
        agent_cfg = (config or {}).get("agent") or {}
        profile = agent_cfg.get("context_profile")
        explicit_ratio = agent_cfg.get("context_window_ratio")
        if explicit_ratio is not None and explicit_ratio != "":
            ratio = float(explicit_ratio)
        elif profile == "large_project":
            ratio = 0.85
        elif profile == "short_task":
            ratio = 0.55
        else:
            # 未配置或未知 profile → 与主 Agent 一致，默认 short_task（省 token）
            ratio = 0.55
        ratio = min(max(ratio, 0.3), 0.95)
        return max(int(ctx_window * ratio), SUB_MIN_BUDGET)
    except Exception:
        return 96000


def _truncate_sub_output(out, max_chars=SUB_TOOL_OUT_MAX):
    """子 Agent 侧的工具输出截断：保头 40% + 尾 60%，中间折叠。

    尾部权重更高 —— 报错、测试汇总、命令结局都在尾部。
    """
    if not out or len(out) <= max_chars:
        return out
    head = int(max_chars * 0.4)
    tail = max(max_chars - head, 1)
    omitted = len(out) - head - tail
    if omitted <= 0:
        return out
    return (out[:head]
            + f"\n\n…[中间省略 {omitted} 字符]…\n\n"
            + out[-tail:])


def _action_detail(name, args):
    """从子 Agent 的工具参数里抽一句人能看懂的"在干什么"（仅供 UI 展示）。

    ═══ 为什么必须补这个（2026-09-24 主人反馈"客户体验差到极致"）═══

    子 Agent 内部的子工具事件是刻意不下发主 UI 的（下面 tool_ctx 里
    emit=None）—— 一个子任务动辄几十次 Read/Grep，全量下发会把主界面刷爆。
    但代价是：子 Agent 跑一个 12 分钟的 `python _run_all_tests.py` 期间，
    前端除了"子 Agent 跑中"什么都看不到，用户分不清"在跑"还是"死了"。

    这里只发**一条**轻量信号（工具名 + 一句话摘要，不带输出内容）：
    足以让用户看见"正在执行 Bash: python _run_all_tests.py"，又不刷屏。

    展示层绝不能拖垮工具执行 —— 任何异常一律返回空串。
    """
    try:
        if not isinstance(args, dict):
            return ""
        if name == "Bash":
            return str(args.get("command") or "")[:160]
        if name in ("Read", "Write", "Edit", "MultiEdit", "DeleteFile", "CreateFile"):
            return str(args.get("path") or args.get("file_path") or "")
        if name == "Grep":
            return str(args.get("pattern") or "")
        if name == "Glob":
            return str(args.get("pattern") or "")
        if name == "SearchCodebase":
            return str(args.get("query") or "")
        if name == "WebSearch":
            return str(args.get("query") or "")[:100]
        if name == "SubAgent":
            return str(args.get("task") or args.get("prompt") or "")[:100]
    except Exception:
        return ""
    return ""


def _compact_sub_messages(messages, budget, overhead):
    """按预算收缩子 Agent 的消息列表，返回本轮实际做的压缩动作数。

    只做无害的两级：
      1. 老化较早的工具输出（保留开头 200 字符）
      2. 仍超预算则整条移除更早的工具输出
    第 1 条（system）与最后 1 条永不触碰（system 是任务定义，末尾是最新进展）。

    ═══ 为什么保护窗口必须**逐步缩小**（2026-09-23 实测踩到）═══

    第一版写成固定保护"最近 6 条工具输出"。实测 12 条各 4 万字符的输出、
    预算 3 万 token：老化只作用于较早的 6 条，剩下 6 条完整输出本身就
    6 万 token —— 已经超预算一倍，而它们全在保护窗口里动不得。
    于是函数老老实实做完两级动作、返回"压了 12 次"，估算值却**纹丝不动**
    （120278 → 60326，仍远超 30000）。这是最坏的一种失败：看起来做了事，
    实际没解决任何问题，而且调用方会以为已经安全了。

    正确做法：保护窗口是"偏好"不是"绝对" —— 压不动就缩小窗口再试，
    直到只剩最后 1 条。最后一条始终保留（否则模型看不到自己刚拿到什么）。
    """
    try:
        if not messages or len(messages) < 4:
            return 0
        est = _est_messages_tokens(messages) + max(int(overhead or 0), 0)
        if est <= budget:
            return 0
        actions = 0
        floor = len(messages) - 1  # 最后 1 条永不触碰
        tool_idx = [i for i, m in enumerate(messages)
                    if isinstance(m, dict) and m.get("role") == "tool"]
        if not tool_idx:
            return 0

        # 第 1 级：老化（保护窗口从 SUB_KEEP_RECENT 逐步缩到 1）
        for keep_n in range(SUB_KEEP_RECENT, 0, -1):
            keep_ids = set(tool_idx[-keep_n:])
            for i in tool_idx:
                if i >= floor or i in keep_ids:
                    continue
                m = messages[i]
                c = m.get("content")
                if not isinstance(c, str) or not c:
                    continue
                if c.startswith("[子任务工具输出已老化"):
                    continue
                head = c[:200]
                m["content"] = (
                    "[子任务工具输出已老化，仅保留开头；如确需完整内容请重新调用该工具]\n"
                    f"{head}\n…（已省略 {max(0, len(c) - 200)} 字符）"
                )
                actions += 1
            if _est_messages_tokens(messages) + max(int(overhead or 0), 0) <= budget:
                return actions

        # 第 2 级：整条移除（同样逐步缩小保护窗口）
        for keep_n in range(SUB_KEEP_RECENT, 0, -1):
            keep_ids = set(tool_idx[-keep_n:])
            for i in tool_idx:
                if i >= floor or i in keep_ids:
                    continue
                m = messages[i]
                if not isinstance(m.get("content"), str) or not m["content"]:
                    continue
                if m["content"] == "[该工具输出已为控制上下文长度而移除]":
                    continue
                m["content"] = "[该工具输出已为控制上下文长度而移除]"
                actions += 1
            if _est_messages_tokens(messages) + max(int(overhead or 0), 0) <= budget:
                return actions

        return actions
    except Exception:
        return 0


def _subagent(project_dir, task, focus_files=None, mode="standard", extra_context="",
              config=None, emit=None, abort_check=None, agent="",
              conv_id="", turn_id=""):
    """SubAgent tool: delegate a sub-task to an independent child agent.

    The sub-agent runs a mini agent loop with its own context and tool access.
    It returns a summary of what it accomplished when done.

    agent: 角色名（见 agentdefs）。指定后：
             · 叠加该角色的系统提示（做法/纪律/输出格式都不一样）
             · 按角色裁剪工具清单 —— 只读角色**拿不到** Write/Edit/Bash，
               这是执行层面的边界，不是提示词里的"请你不要"
             · 可按角色的 model 字段路由到别的模型
    """
    from .registry import (
        execute,
        get_all_tool_schemas,

    )
    from .. import context as _ctx
    from .. import providers as _prov
    from .. import agentdefs

    focus_files = focus_files or []

    if not task.strip():
        return "[SubAgent] 错误：任务描述不能为空"

    # Mode configs
    mode_configs = {
        "fast": {"max_turns": 5, "temperature": 0.3, "label": "快速"},
        "standard": {"max_turns": 12, "temperature": 0.7, "label": "标准"},
        "deep": {"max_turns": 25, "temperature": 0.7, "label": "深度"},
    }
    mc = mode_configs.get(mode, mode_configs["standard"])

    # ── 角色解析 ──
    # 指定的角色找不到时**不静默降级成通用**：那会让主 Agent 以为"这次是审查员
    # 做的"，实际是个匿名临时工。明确回告并让主 Agent 决定重试还是换角色。
    agent_def = None
    agent_note = ""
    if agent:
        agent_def, err = agentdefs.get_agent(project_dir, agent)
        if agent_def is None:
            return ("[SubAgent] ⚠️ 无法启动：%s\n"
                    "（本次**没有**执行任何子任务。请检查角色名，或省略 agent 参数用通用角色。）"
                    % (err or ("未知角色 %s" % agent)))

    # 子 Agent 用独立作用域的任务板：它调 TodoWrite 时写自己那份，
    # 不碰主 Agent 的列表（否则主列表被整个冲掉，见 task._store_for 的注释）。
    # 并行跑多个 SubAgent 时各自 scope 不同，也不会互相踩。
    scope = "sub_%s" % uuid.uuid4().hex[:10]

    # ★ 子 Agent 运行态落盘（substate，2026-09-23）：主 Agent 的 turn 级
    #   runstate 看不到子 Agent 内部进度（子工具事件不发主 UI）。这里启动时
    #   登记检查点、每轮边界轻量更新（substate 内部 3 秒节流），服务崩溃后
    #   主任务 resume 时能看到"这个子任务做到第几轮、最后在干什么、结论片段"，
    #   续跑时从断点接着做而不是从零重跑。没有 conv_id/turn_id（测试直调等
    #   场景）就跳过，行为与旧版完全一致。
    _persist = bool(conv_id and turn_id)
    if _persist:
        try:
            substate.start(conv_id, turn_id, scope, task, mode,
                           agent_def["name"] if agent_def else "", mc["max_turns"])
        except Exception:
            _persist = False  # 落盘失败绝不影响子任务本身
    try:
        from .task import _SUB_TODO_STORES
    except Exception:
        _SUB_TODO_STORES = {}

    if emit:
        file_info = f"，关注 {len(focus_files)} 个文件" if focus_files else ""
        role_info = f" · 角色 {agent_def['name']}" if agent_def else ""
        emit({"type": "notice", "text": f"🧩 子 Agent 启动（{mc['label']}模式{role_info}）{file_info}：{task[:60]}..."})
        emit({"type": "subagent_start", "task": task, "mode": mode,
              "agent": agent_def["name"] if agent_def else ""})

    # Build the system prompt for the sub-agent
    sys_prompt_base = _ctx.build_system_prompt(project_dir, config)
    sub_agent_role = agentdefs.build_agent_prompt(
        agent_def, task, project_dir=project_dir, extra_context=extra_context,
        mode_label=mc["label"], max_turns=mc["max_turns"])

    if focus_files:
        sub_agent_role += f"\n重点关注文件：\n"
        for f in focus_files:
            sub_agent_role += f"  - {f}\n"
        # Pre-load focus file contents
        sub_agent_role += "\n已预加载的文件内容：\n"
        for f in focus_files:
            fp = os.path.join(project_dir, f)
            if os.path.isfile(fp):
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace") as fobj:
                        content = fobj.read()
                    if len(content) > 3000:
                        content = content[:3000] + "\n... (truncated)"
                    sub_agent_role += f"\n--- {f} ---\n{content}\n--- end ---\n"
                except Exception:
                    pass

    sub_agent_role += (
        "\n完成任务后，请输出你的最终结果，包含：\n"
        "1. 做了什么（修改了哪些文件、实现了什么功能）\n"
        "2. 结果摘要（关键代码片段或测试结果）\n"
        "3. 注意事项（如果有的话）\n"
    )

    system_msg = {"role": "system", "content": sys_prompt_base + sub_agent_role}

    # Get tool schemas (built-in + MCP tools)
    tool_schemas_all = get_all_tool_schemas(project_dir, config)
    # ★ 按角色裁剪工具 —— 执行层面的能力边界。
    #   只读角色（explore / reviewer）拿到的清单里根本没有 Write/Edit/Bash，
    #   模型即使被任务描述诱导也无从调用。若裁剪后为空则**不启用**裁剪（fail-open）：
    #   一个写错工具名的角色定义不该让子 Agent 变成哑巴。
    tool_schemas = agentdefs.apply_tool_scope(tool_schemas_all, agent_def)
    if agent_def and not tool_schemas:
        tool_schemas = tool_schemas_all
        agent_note = "（⚠️ 角色 %s 的工具白名单与该环境不匹配，本次未裁剪）" % agent_def["name"]
    elif agent_def and len(tool_schemas) < len(tool_schemas_all):
        agent_note = "（工具范围：%d/%d）" % (len(tool_schemas), len(tool_schemas_all))

    # ★ 子 Agent 的工具名闸门（2026-09-23）。
    #   主循环早就有一道"模型幻觉出工具名"的闸门（loop.py 里向 toolmod.TOOLS
    #   要权威清单），但子 Agent 这条路径上**没有** —— 它直接把模型给的
    #   tc_name 丢给 execute()。在引入角色裁剪之前这只是个"报错很难看"的问题；
    #   有了裁剪之后它变成**安全漏洞**：explore 角色的清单里没有 Write，
    #   但只读清单只是"没发给模型"，模型仍可能凭训练记忆幻觉出 Write 并调用，
    #   而 execute() 是会真写文件的 —— 白名单就被绕过去了。
    #   这里用**下发的那份清单**作闸门是刻意的：裁剪后的清单就是本次的能力
    #   边界本身。清单为空（裁剪 fail-open 或环境异常拿不到）时不启用闸门，
    #   避免把子 Agent 变成哑巴。
    _allowed_names = set()
    for _s in tool_schemas or []:
        _n = (_s.get("function") or {}).get("name") or _s.get("name") or ""
        if _n:
            _allowed_names.add(_n)
    _gate_on = bool(_allowed_names)

    # 模型路由：角色可指定模型；找不到该模型时**回退到当前模型**并如实说明
    # （不静默回退 —— 用户会以为是按角色配置跑的）
    prov_cfg = (config or {}).get("main") or {}
    if agent_def and agent_def.get("model"):
        want = agent_def["model"]
        models = (config or {}).get("models") or []
        hit = None
        for m in models:
            if str(m.get("id")) == want or str(m.get("name")) == want:
                hit = m
                break
        if hit:
            prov_cfg = hit
        else:
            agent_note += "（⚠️ 角色指定的模型 %r 不存在，本次沿用当前模型）" % want
    else:
        # ★ 2026-09-27 应用层智能路由（方案B）：子 Agent 走便宜模型。
        #   优先级：agent.cheap_model > agent.subagent_cheap_model（兼容）> 主模型
        #   支持特殊值 "helper"：直接用 helper 槽位的模型（通常是免费/极低价）
        _agent_cfg = (config or {}).get("agent") or {}
        _cheap_want = ""
        for _key in ("cheap_model", "subagent_cheap_model"):
            _v = str(_agent_cfg.get(_key) or "")
            if _v:
                _cheap_want = _v
                break
        if _cheap_want == "helper":
            # 特殊值：直接用 helper 槽位
            _h = (config or {}).get("helper")
            if isinstance(_h, dict) and _h.get("api_key") and _h.get("base_url") and _h.get("model"):
                prov_cfg = _h
                agent_note += "（子 Agent 已路由到 helper 模型 %s）" % _h.get("model", "helper")
            else:
                agent_note += "（⚠️ cheap_model=helper 但 helper 未配置完整，子 Agent 沿用当前模型）"
        elif _cheap_want:
            _cheap_hit = None
            for m in ((config or {}).get("models") or []):
                if str(m.get("id")) == _cheap_want or str(m.get("name")) == _cheap_want:
                    _cheap_hit = m
                    break
            if _cheap_hit:
                prov_cfg = _cheap_hit
                agent_note += "（子 Agent 已路由到便宜模型 %s）" % _cheap_want
            else:
                agent_note += "（⚠️ 配置的便宜模型 %r 不存在，子 Agent 沿用当前模型）" % _cheap_want

    messages = [system_msg]
    user_msg = {"role": "user", "content": "请开始执行任务。完成后给出最终结果总结。"}
    messages.append(user_msg)

    # ══════════════════════════════════════════════════════════════
    # ★ 子 Agent 的上下文账本（2026-09-23）
    #
    # 为什么必须补这一块：子 Agent 的 messages 此前是**无界增长**的。
    # deep 模式 25 轮，每轮可能读整个文件、跑一次构建 —— 实测一个
    # "重构并跑测试"的子任务，单轮 Read 一个 3000 行文件就是 12 万字符。
    # 主 Agent 有三层压缩（老化 → 移除 → 摘要）兜着，子 Agent 一层都没有，
    # 唯一的下场是撞模型的窗口上限：API 直接 400，整个子任务丢掉，
    # 主 Agent 只能看到一句 "[子 Agent 错误]" —— 前面 20 轮白干。
    #
    # 这里刻意**不调 LLM 做摘要**（子 Agent 本身就是个开给主 Agent 用的
    # 省 token 装置，再让它调用一次模型摘要就越权了）。只做前两级：
    # 老化 + 移除。它们是无损可预期的，且对子 Agent 足够 ——
    # 子 Agent 的产物是**最后的结论**，中间过程的输出被老化不影响结论质量。
    # ══════════════════════════════════════════════════════════════
    _sub_budget = _resolve_subagent_budget(config, prov_cfg)
    _sub_overhead = _est_messages_tokens([system_msg]) + 200  # 200 ≈ 工具 schema
    _sub_compacted = 0  # 已压缩次数，用于回告（静默压缩=缺陷）

    # ══════════════════════════════════════════════════════════════
    # ★ 时间预算（2026-09-25 主人要求）
    #
    # 背景：一个子 Agent 跑 `python _run_all_tests.py` 整整 12 分 23 秒，
    #   期间主循环完全阻塞。可见性修好之后用户能看见"在跑什么"，
    #   但"跑多久"仍然没有上限 —— 一个卡住的子任务能让主任务无限期挂起。
    #
    # 为什么是"带部分结果返回"而不是直接掐断：
    #   直接抛异常/返回空 → 前面十几轮白干，主 Agent 只看到一句"[子 Agent 错误]"，
    #   用户也不知道做到哪一步。这里把已完成的部分如实交回去，
    #   由主 Agent 决定"继续执行"还是"告诉用户没跑完"。
    #
    # 默认 900s（15 分钟）：够跑完大多数测试套件，又能兜住真正失控的情况。
    #   配 0 = 不限时（保持旧行为）。
    # ══════════════════════════════════════════════════════════════
    _time_budget_s = 900
    try:
        _time_budget_s = int(((config or {}).get("agent", {}) or {}).get(
            "subagent_time_budget_s", 900) or 0)
    except Exception:
        _time_budget_s = 900
    _sub_deadline = (time.time() + _time_budget_s) if _time_budget_s > 0 else None
    _sub_timed_out = False

    # Mini agent loop
    turn = 0
    max_turns = mc["max_turns"]
    final_output = ""
    _last_action = ""   # 供超时回告：说明"停在哪一步"
    _sub_status = substate.STATUS_DONE  # 收尾状态：done/aborted/error

    try:
        while turn < max_turns:
            if abort_check and abort_check():
                final_output = "[子 Agent 被中断]"
                _sub_status = substate.STATUS_ABORTED
                break

            # ── 时间预算：跑满就带"做到哪了"返回，绝不无限期阻塞主循环 ──
            #   放在 turn 递增**之前**，这样报告里的轮数是真实完成的轮数。
            if _sub_deadline and time.time() >= _sub_deadline:
                _sub_timed_out = True
                _sub_status = substate.STATUS_ABORTED
                final_output = (
                    f"（⏱️ 子任务跑满时间预算 {_time_budget_s}s，到此为止 —— "
                    f"**不是失败，是没跑完**。已完成 {turn} 轮。\n"
                    f"最后在做：{_last_action or '（未知）'}\n"
                    f"请判断是否继续、换个做法，或如实告诉用户这部分没完成。）"
                )
                if emit:
                    emit({"type": "notice",
                          "text": f"⏱️ 小助手跑满时间预算（{_time_budget_s}s），"
                                  f"已带部分结果返回（未完成）"})
                break

            turn += 1
            if emit:
                emit({"type": "subagent_turn", "turn": turn, "max_turns": max_turns})

            # ── 轮次开始时检查预算（在发请求前，而不是撞墙后）──
            _sub_compacted += _compact_sub_messages(messages, _sub_budget, _sub_overhead)

            # Call LLM with tools
            response_parts = []
            tool_calls = []
            finish_reason = None
            # ★ 推理模型：子 Agent 同样要累积 reasoning_content 并随 assistant
            #   消息落盘（subagent_cheap_model 缺省继承主模型——主模型是
            #   DeepSeek-reasoner/GLM-Z1 时，第 2 轮不回传会直接 400）。
            #   模型不匹配时 providers._prep_openai_messages 会自动剥离，存了无害。
            #   签名无需关心：子 Agent 不传 thinking_effort，Anthropic thinking
            #   在此路径永不启用（且 max_tokens=2000 也放不下 budget）。
            _sub_reasoning_parts = []

            for ev in _prov.chat(
                prov_cfg, messages,
                tools=tool_schemas,
                max_tokens=2000,
                temperature=mc["temperature"],
            ):
                if ev.get("type") == "text":
                    response_parts.append(ev["text"])
                elif ev.get("type") == "thinking":
                    _sub_reasoning_parts.append(ev["text"])
                elif ev.get("type") == "tool_calls":
                    # ★ providers.chat 的事件键是 calls（与主循环一致），不是 tool_calls；
                    #   读错键导致 SubAgent 的子 agent 永远拿不到工具调用、只会空谈
                    tool_calls = ev.get("calls", [])
                elif ev.get("type") == "done":
                    finish_reason = ev.get("reason")

            assistant_content = "".join(response_parts).strip()

            if tool_calls:
                # Execute tool calls
                tool_results = []
                last_tool_names = []
                for tc in tool_calls:
                    # providers 的 calls 形状: {id, function:{name, arguments:JSON串}}
                    fn = tc.get("function") or {}
                    tc_id = tc.get("id", "") or f"call_{uuid.uuid4().hex[:8]}"
                    tc_name = fn.get("name", "")
                    last_tool_names.append(tc_name)
                    try:
                        tc_args = json.loads(fn.get("arguments") or "{}")
                    except Exception:
                        tc_args = {}

                    # Build context for tool execution
                    tool_ctx = {
                        "project_dir": project_dir,
                        "config": config,
                        "emit": None,  # Don't emit sub-agent tool events to main UI
                        "abort_check": abort_check,
                        "tool_id": tc_id,
                        "subagent": True,
                        "todo_scope": scope,  # 子 Agent 用自己的任务板
                    }

                    # ★ 闸门：不在本次下发清单里的工具名**一律不执行**。
                    #   必须在 execute() 之前判 —— 执行完再拒绝等于"已经写进去
                    #   了才说不行"，副作用无法收回。
                    #   mcp__ 前缀放行：MCP 工具是用户自己配的、可信的，且名字
                    #   不稳定，逐个列入角色定义不现实（与 apply_tool_scope 同规则）。
                    if _gate_on and tc_name not in _allowed_names \
                            and not str(tc_name).startswith("mcp__"):
                        result = (
                            "[工具被拒绝] 不存在的工具 %r —— 你本次可用的工具是：%s。\n"
                            "请改用其中的工具，或直接在结论里说明你无法完成这一步。"
                            % (tc_name, "、".join(sorted(_allowed_names)))
                        )
                        tool_results.append({
                            "role": "tool",
                            "tool_call_id": tc_id,
                            "content": result,
                        })
                        continue

                    # ★ 子 Agent "正在做什么"必须可见（2026-09-24 主人反馈）。
                    #   放在闸门**之后**（被拒绝的工具不算"在做的事"）、execute
                    #   **之前**（长命令要跑十几分钟，必须跑之前就先告诉用户）。
                    if emit:
                        emit({"type": "subagent_action", "turn": turn,
                              "name": tc_name,
                              "detail": _action_detail(tc_name, tc_args)})

                    result, _ = execute(tc_name, tc_args, tool_ctx)

                    # ★ 子 Agent 侧的输出截断（2026-09-23）。此前这里**没有**
                    #   任何截断：一次 `Bash: pytest` 或读一个大文件就能把几万
                    #   字符原样塞进子 Agent 的上下文，25 轮下来必然爆窗口。
                    #   与主循环同源问题、同种修法（保头保尾、尾部权重更高）。
                    result = _truncate_sub_output(result)

                    tool_results.append({
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": result,
                    })

                # Add assistant message with tool calls（归一化成 API 标准形状）
                _sub_reasoning = "".join(_sub_reasoning_parts)
                messages.append({
                    "role": "assistant",
                    "content": assistant_content or None,
                    "tool_calls": [
                        {"id": tc.get("id", "") or f"call_{uuid.uuid4().hex[:8]}",
                         "type": "function",
                         "function": tc.get("function") or {"name": "", "arguments": "{}"}}
                        for tc in tool_calls
                    ],
                    # 推理模型回传契约（见上方注释）；非推理模型发请求时被剥离
                    **({"reasoning_content": _sub_reasoning} if _sub_reasoning else {}),
                })
                # Add tool results
                messages.extend(tool_results)

                # 记录本轮动作，供超时回告"停在哪一步"
                if last_tool_names:
                    _last_action = ", ".join([n for n in last_tool_names if n])

                # ★ 每轮边界更新子任务检查点（substate 内部 3 秒节流，非每轮写盘）
                if _persist:
                    try:
                        _todos = [dict(t) for t in (_SUB_TODO_STORES.get(scope) or [])]
                    except Exception:
                        _todos = []
                    try:
                        substate.update(scope, conv_id, turn_id, turn=turn,
                                        last_action=", ".join(last_tool_names),
                                        conclusion=assistant_content,
                                        todos=_todos)
                    except Exception:
                        pass

            elif assistant_content:
                # Final answer from sub-agent
                final_output = assistant_content
                if _persist:
                    try:
                        substate.update(scope, conv_id, turn_id, turn=turn,
                                        conclusion=final_output, force=True)
                    except Exception:
                        pass
                break

            else:
                final_output = "（子 Agent 未产生输出）"
                break

        if turn >= max_turns and not final_output:
            final_output = f"[子 Agent 已达最大轮次 {max_turns}，任务可能未完成]"

    except Exception as e:
        final_output = f"[子 Agent 错误] {type(e).__name__}: {e}"
        _sub_status = substate.STATUS_ERROR

    # ★ 子任务收尾：显式 finish（done/aborted/error），防止被启动扫描误判成
    #   interrupted；崩溃场景收不到这里，检查点留 running → scan_interrupted 兜底。
    if _persist:
        try:
            substate.finish(scope, conv_id, turn_id, _sub_status)
        except Exception:
            pass

    # ★ 上下文压缩必须**回告**（2026-09-23）。压缩是静默改变的上下文状态：
    #   子 Agent 的做法/结论如果建立在"被老化的输出"上，主 Agent 必须知道，
    #   否则会把一份基于残缺上下文得出的结论当成完整结论用。
    #   同时这也解释了"为什么中间几轮的工具结果看不全" —— 静默压缩是本项目
    #   反复踩到的缺陷类型，这里从一开始就带上记号。
    compact_note = ""
    if _sub_compacted:
        compact_note = ("\nℹ️ 子任务上下文较长，已自动收缩 %d 次（较早的工具输出被折叠/移除）；"
                        "结论可用，但细节以重新调用工具为准。" % _sub_compacted)
        if emit:
            emit({"type": "notice",
                  "text": "ℹ️ 子 Agent 上下文过长，已收缩 %d 次（较早工具输出被折叠/移除）" % _sub_compacted})

    # 子 Agent 自己的任务清单：不进主面板（多个并行子 Agent 混在一起反而看不清），
    # 但必须回传给主 Agent —— 尤其"有子任务没做完"，这直接说明主任务没完成。
    todo_note = ""
    try:
        from .task import _SUB_TODO_STORES
        sub_todos = list(_SUB_TODO_STORES.get(scope) or [])
    except Exception:
        sub_todos = []
    if sub_todos:
        done = sum(1 for t in sub_todos if (t.get("status") == "completed"))
        todo_note = "\n\n📋 子任务清单：%d/%d 完成" % (done, len(sub_todos))
        for t in sub_todos:
            st = t.get("status") or "pending"
            mark = "✓" if st == "completed" else ("…" if st == "in_progress" else "○")
            todo_note += "\n  %s %s" % (mark, (t.get("content") or "")[:60])
        undone = [t for t in sub_todos if (t.get("status") != "completed")]
        if undone:
            todo_note += ("\n⚠️ 有 %d 个子任务未完成，主任务很可能没做完：%s"
                          % (len(undone), "、".join(str(t.get("id")) for t in undone[:5])))

    # 释放子 Agent 的任务板（上面无论有没有出岔子都要放，否则长会话里越积越多）
    try:
        from .task import drop_sub_store
        drop_sub_store(scope)
    except Exception:
        pass

    if emit:
        emit({"type": "subagent_end", "turns": turn, "status": "completed" if turn < max_turns else "max_turns"})

    role_head = f" · 角色 {agent_def['name']}" if agent_def else ""
    # ★ 超时必须让主 Agent 一眼看见"没跑完"，不能混在"完成"里 ——
    #   否则主 Agent 会把一份残缺结论当完整结论用（静默失败是最坏的一种）。
    if _sub_timed_out:
        head_status = f"⚠️ 子任务**未完成**（跑满时间预算 {_time_budget_s}s）"
    else:
        head_status = "子任务完成"
    return (
        f"[SubAgent] {head_status}（{mc['label']}模式{role_head} · {turn}/{max_turns} 轮）{agent_note}\n\n"
        f"📋 任务：{task[:80]}{'...' if len(task) > 80 else ''}\n\n"
        f"📝 结果：\n{final_output}{todo_note}{compact_note}"
    )

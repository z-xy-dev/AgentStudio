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
from ..ignore import load_ignore
from .helpers import (
    _tool_log,
    _smart_decode,
    _strip_ansi,
    _extract_preview_url,
)
def _subagent(project_dir, task, focus_files=None, mode="standard", extra_context="",
              config=None, emit=None, abort_check=None, agent=""):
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

    messages = [system_msg]
    user_msg = {"role": "user", "content": "请开始执行任务。完成后给出最终结果总结。"}
    messages.append(user_msg)

    # Mini agent loop
    turn = 0
    max_turns = mc["max_turns"]
    final_output = ""

    try:
        while turn < max_turns:
            if abort_check and abort_check():
                final_output = "[子 Agent 被中断]"
                break

            turn += 1
            if emit:
                emit({"type": "subagent_turn", "turn": turn, "max_turns": max_turns})

            # Call LLM with tools
            response_parts = []
            tool_calls = []
            finish_reason = None

            for ev in _prov.chat(
                prov_cfg, messages,
                tools=tool_schemas,
                max_tokens=2000,
                temperature=mc["temperature"],
            ):
                if ev.get("type") == "text":
                    response_parts.append(ev["text"])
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
                for tc in tool_calls:
                    # providers 的 calls 形状: {id, function:{name, arguments:JSON串}}
                    fn = tc.get("function") or {}
                    tc_id = tc.get("id", "") or f"call_{uuid.uuid4().hex[:8]}"
                    tc_name = fn.get("name", "")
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

                    result, _ = execute(tc_name, tc_args, tool_ctx)

                    tool_results.append({
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": result,
                    })

                # Add assistant message with tool calls（归一化成 API 标准形状）
                messages.append({
                    "role": "assistant",
                    "content": assistant_content or None,
                    "tool_calls": [
                        {"id": tc.get("id", "") or f"call_{uuid.uuid4().hex[:8]}",
                         "type": "function",
                         "function": tc.get("function") or {"name": "", "arguments": "{}"}}
                        for tc in tool_calls
                    ],
                })
                # Add tool results
                messages.extend(tool_results)

            elif assistant_content:
                # Final answer from sub-agent
                final_output = assistant_content
                break

            else:
                final_output = "（子 Agent 未产生输出）"
                break

        if turn >= max_turns and not final_output:
            final_output = f"[子 Agent 已达最大轮次 {max_turns}，任务可能未完成]"

    except Exception as e:
        final_output = f"[子 Agent 错误] {type(e).__name__}: {e}"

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
    # Return formatted result
    return (
        f"[SubAgent] 子任务完成（{mc['label']}模式{role_head} · {turn}/{max_turns} 轮）{agent_note}\n\n"
        f"📋 任务：{task[:80]}{'...' if len(task) > 80 else ''}\n\n"
        f"📝 结果：\n{final_output}{todo_note}"
    )

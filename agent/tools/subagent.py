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
              config=None, emit=None, abort_check=None):
    """SubAgent tool: delegate a sub-task to an independent child agent.

    The sub-agent runs a mini agent loop with its own context and tool access.
    It returns a summary of what it accomplished when done.
    """
    from .registry import (
        execute,
        get_all_tool_schemas,

    )
    from .. import context as _ctx
    from .. import providers as _prov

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

    if emit:
        file_info = f"，关注 {len(focus_files)} 个文件" if focus_files else ""
        emit({"type": "notice", "text": f"🧩 子 Agent 启动（{mc['label']}模式）{file_info}：{task[:60]}..."})
        emit({"type": "subagent_start", "task": task, "mode": mode})

    # Build the system prompt for the sub-agent
    sys_prompt_base = _ctx.build_system_prompt(project_dir, config)
    sub_agent_role = (
        f"\n\n══════════════════════════════════════════════\n"
        f"【子 Agent 模式】\n"
        f"══════════════════════════════════════════════\n\n"
        f"你是一个子 Agent，正在执行主 Agent 委派给你的子任务。\n"
        f"你的职责：专注完成以下任务，完成后给出简洁的结果总结。\n"
        f"工作模式：{mc['label']}（最多 {mc['max_turns']} 轮）\n\n"
        f"任务描述：\n{task}\n"
    )

    if extra_context:
        sub_agent_role += f"\n额外上下文：\n{extra_context}\n"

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
    tool_schemas = get_all_tool_schemas(project_dir, config)
    prov_cfg = (config or {}).get("main") or {}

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
                    }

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

    if emit:
        emit({"type": "subagent_end", "turns": turn, "status": "completed" if turn < max_turns else "max_turns"})

    # Return formatted result
    return (
        f"[SubAgent] 子任务完成（{mc['label']}模式 · {turn}/{max_turns} 轮）\n\n"
        f"📋 任务：{task[:80]}{'...' if len(task) > 80 else ''}\n\n"
        f"📝 结果：\n{final_output}"
    )

"""上下文压缩 / token 计数—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

共享状态与核心 helper 在 webapp.state；全局 config 经 S.config 访问，
保持"重新赋值全局可见"的语义（5 处 global config 重赋值点均照此迁移）。
"""
import copy
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid

from flask import Blueprint, Response, jsonify, request, send_from_directory

import agent.billing as billing
import agent.harness as harness
import agent.loop as agent_loop
import agent.observability as observability
import agent.providers as providers
import agent.runstate as runstate
import agent.session_state as session_state
import agent.substate as substate
import agent.usage_store as usage_store

from . import state as S
from .state import (
    ABORT, ACTIVE_TURNS, BG_TURNS, BASE_DIR, INJECT, MAX_INJECT_CHARS, NOTIFY_LOCK, NOTIFY_QUEUES,
    PENDING, PLAN_APPROVAL, READONLY_TOOLS, _CONV_ID_RE, _LOCK, _MAIN_CFG_KEYS, _MASK_PREFIX,
    _as_bool, _build_fallback_cfgs, _log, _mask_config, _norm_dir_key,
    _register_turn, _resolve_active_main, _resolve_in_project,
    _safe_project_dir, _safe_seg, _trash, _unmask_config, _unregister_turn,
    conv_path, list_conversations, load_config, load_conversation,
    new_conversation, notify_all, save_config, save_conversation,
)

bp = Blueprint("compact", __name__)

@bp.route("/api/compact/preview", methods=["POST"])
def api_compact_preview():
    """预览手动压缩：不调用模型、不写任何文件，只算出"会压掉什么"。

    为什么要有这一步（对照 Claude Code 的 `/compact Focus on X`）：
    压缩是**不可逆**的信息损失，用户按下按钮前必须能看见代价 —— 压掉多少条、
    transcript 多大、哪些消息会被保留。先给数字再给按钮，是这个项目的既有原则。
    """
    from agent import compaction as _cmp
    body = request.json or {}
    try:
        cid = body.get("conv_id") or ""
        p = conv_path(cid)
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    if not os.path.isfile(p):
        return jsonify({"error": "会话不存在"}), 404
    try:
        with open(p, "r", encoding="utf-8") as f:
            conv = json.load(f)
    except Exception as e:
        return jsonify({"error": f"读取会话失败: {e}"}), 500

    msgs = conv.get("messages") or []
    project_dir = _safe_project_dir(conv.get("project_dir")
                                   or S.config["server"]["default_project_dir"])

    # 压缩范围：保留最后多少条不压（与循环里的策略同源，避免"预览说压 20 条、
    # 实际压 40 条"这种口径不一致 —— 口径不一致比没有预览更坏）
    try:
        keep_tail = int(body.get("keep_tail") or 12)
    except Exception:
        keep_tail = 12
    keep_tail = max(0, min(keep_tail, len(msgs)))
    old = msgs[:len(msgs) - keep_tail] if keep_tail else list(msgs)

    transcript = ""
    try:
        transcript = _cmp.build_transcript(old)
    except Exception as e:
        return jsonify({"error": f"构建 transcript 失败: {e}"}), 500

    # 逐角色统计，让用户看清"被压掉的是工具结果还是对话本身"
    by_role = {}
    for m in old:
        r = m.get("role") or "?"
        by_role[r] = by_role.get(r, 0) + 1
    tool_args_total = 0
    for m in old:
        for tc in (m.get("tool_calls") or []):
            try:
                tool_args_total += len(str((tc.get("function") or {}).get("arguments") or ""))
            except Exception:
                pass

    custom = ""
    try:
        custom = _cmp.load_custom_compact_instructions(project_dir) or ""
    except Exception:
        custom = ""

    return jsonify({
        "conv_id": cid,
        "project_dir": project_dir,
        "total_messages": len(msgs),
        "will_compress": len(old),
        "will_keep_tail": keep_tail,
        "by_role": by_role,
        "transcript_chars": len(transcript),
        "tool_args_chars": tool_args_total,
        # 归档目录是"压完还能不能找回原文"的关键，必须提前告知
        "archive_dir": _cmp.archive_dir(project_dir),
        "custom_instructions": custom[:2000],
        "has_custom": bool(custom.strip()),
    })


@bp.route("/api/compact", methods=["POST"])
def api_compact():
    """手动压缩当前会话（可带 focus 指明必须保住的重点）。

    与自动压缩的差别只有两点，其余链路完全复用 loop._compress_history：
      · 触发时机由用户决定（自动压缩是预算逼近上限时被动触发）
      · 可以带 focus（"重点保留接口签名和测试命令"）
    刻意复用同一个函数而不是另写一份：压缩质量层（展开工具参数 / 6 类必留信息 /
    原文归档 / 项目自定义 compaction.md）必须两条路径完全一致，否则手动压出来的
    摘要会自动压不出来，用户看到两套行为。

    写盘是原子的（临时文件 + os.replace），压缩失败时不落盘 —— 半截会话比没压缩更坏。
    """
    from agent import compaction as _cmp

    body = request.json or {}
    try:
        cid = body.get("conv_id") or ""
        p = conv_path(cid)
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    if not os.path.isfile(p):
        return jsonify({"error": "会话不存在"}), 404

    try:
        with open(p, "r", encoding="utf-8") as f:
            conv = json.load(f)
    except Exception as e:
        return jsonify({"error": f"读取会话失败: {e}"}), 500

    msgs = conv.get("messages") or []
    if len(msgs) < 4:
        return jsonify({"error": "会话太短，无需压缩"}), 400

    project_dir = _safe_project_dir(conv.get("project_dir")
                                   or S.config["server"]["default_project_dir"])
    focus = str(body.get("focus") or "")[:1000]

    try:
        keep_tail = int(body.get("keep_tail") or 12)
    except Exception:
        keep_tail = 12
    keep_tail = max(2, min(keep_tail, len(msgs) - 1))
    old = msgs[:len(msgs) - keep_tail]
    tail = msgs[len(msgs) - keep_tail:]

    main_cfg, _sel = _resolve_active_main(None)
    if not main_cfg:
        return jsonify({"error": "没有可用的主模型，无法压缩"}), 400

    try:
        summary = agent_loop._compress_history(
            old, main_cfg, 4096, None, None,
            project_dir=project_dir, conv_id=cid, focus=focus,
        )
    except Exception as e:
        return jsonify({"error": f"压缩失败: {e}"}), 500

    if not summary or not summary.strip():
        # ★ 绝不能返回"成功了但摘要为空" —— 那会把历史换成一条空 system 消息，
        #   相当于静默删除整段上下文。这里明确失败，且**不写盘**。
        return jsonify({"error": "压缩未能产出摘要（模型无响应或返回为空）。已放弃，会话保持原样。"}), 500

    head = ("【上下文已被手动压缩】以下是此前对话的摘要。你**没有**原始对话记忆，"
            "摘要里没写到的细节就是不知道，不要凭印象编造。\n"
            "动手改任何文件之前，先把它读一遍再改 —— 摘要可能与磁盘上的现状不一致。\n")
    new_msgs = [{"role": "system", "content": head + summary}] + tail

    # 原子写盘：先写临时文件再 replace，避免中途崩溃留下半截 JSON
    conv["messages"] = new_msgs
    conv["updated_at"] = time.time()
    try:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(conv, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    except Exception as e:
        return jsonify({"error": f"写入会话失败，已放弃压缩: {e}"}), 500

    return jsonify({
        "ok": True,
        "conv_id": cid,
        "before_messages": len(msgs),
        "after_messages": len(new_msgs),
        "compressed_messages": len(old),
        "kept_tail": len(tail),
        "summary_chars": len(summary),
        "archive_dir": _cmp.archive_dir(project_dir),
        "focus": focus,
    })


@bp.route("/api/tokens/count", methods=["POST"])
def api_token_count():
    """Estimate token count for a conversation + new message."""
    body = request.json or {}
    messages = body.get("messages", [])
    total_chars = 0
    total_cjk = 0

    def _acc(text):
        nonlocal total_chars, total_cjk
        s = str(text or "")
        total_chars += len(s)
        # CJK 感知：中文 ~0.6 token/字（DeepSeek/Qwen 实测区间 0.5~0.7），
        # 旧版 chars//4 对中文对话会低估 4~8 倍，指示条完全失真
        for ch in s:
            if "\u4e00" <= ch <= "\u9fff":
                total_cjk += 1

    for m in messages:
        _acc(m.get("content", ""))
        for tc in (m.get("tool_calls") or []):
            _acc(tc.get("function", {}).get("arguments", ""))
    # Also count the new message
    _acc(body.get("new_message", ""))
    # 往高了估比往低了估安全（提前看到上下文要满）
    estimated_tokens = int(total_cjk * 0.7 + (total_chars - total_cjk) / 4) + 1
    # ★ 固定开销（system prompt + 工具 schema）必须计入：agent 循环每次请求都会
    #   重发它们（实测 ≈9.6K），漏算会让进度条在"新会话"就少一大截，也和后端
    #   enforce_context_budget 的口径对不上。与 loop.get_session_overhead 同源。
    try:
        from agent.loop import get_session_overhead
        proj = _safe_project_dir(body.get("project_dir")
                                 or S.config["server"]["default_project_dir"])
        overhead = get_session_overhead(proj, S.config)
        if overhead:
            estimated_tokens += int(overhead)
    except Exception:
        pass
    # 最近一次请求的真实 prompt_tokens（服务商返回，含 system+tools+缓存命中），
    # 比任何字符估算都准；前端传上来后取大者，避免低估。
    try:
        real = int(body.get("real_tokens") or 0)
        if real > estimated_tokens:
            estimated_tokens = real
    except Exception:
        pass
    # 上限与 agent 循环的上下文预算**同源**：都走 loop._resolve_context_budget
    # （窗口 × context_window_ratio）。旧代码读 agent.max_context_tokens 的绝对值，
    # 与改后的 loop 口径不一致 → 进度条会显示成"才 33%"，而实际预算已经有 60 万。
    try:
        from agent.loop import _resolve_context_budget
        _mid = body.get("model_id") or S.config.get("active_model_id")
        max_context = int(_resolve_context_budget(S.config.get("agent") or {}, S.config, _mid))
    except Exception:
        max_context = int((S.config.get("agent") or {}).get("max_context_tokens") or 200000)
    pct = round(estimated_tokens / max_context * 100, 1) if max_context > 0 else 0
    return jsonify({
        "estimated_tokens": estimated_tokens,
        "max_context": max_context,
        "percentage": pct,
    })

# （旧版简陋 /api/git/status 已移除，Git 工作台统一走上方 agent.gitpanel 的路由）

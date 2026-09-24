# -*- coding: utf-8 -*-
"""会话状态持久化：handoff 自动交接 + 压缩后重读。

对标 Claude Code 两个已验证机制（调研见 docs/industry-research-long-task-bottlenecks.md）：

1. **压缩后重读**：每次压缩完成后，自动把"压缩前最近读/编辑过的文件"的当前内容
   重新注入上下文。摘要负责"叙事"，文件重读负责"精确事实"——压缩从纯有损变成
   可控的两层补偿。
2. **Handoff 自动交接**（Document-and-Clear 模式的自动化）：每次会话运行结束
   （完成/中断/出错都算）自动把「最后的请求 / 最近读写的文件 / 最后进展」写成
   ``.agentstudio/handoff.md``，新会话启动时注入。素材来自消息流机械化提取，
   **不额外花一次 LLM 调用**。

安全设计（对齐项目铁律「所有能进上下文的读取路径都要过闸」）：
- 重读文件前必须过 ``fs_access.check_sensitive_path``（transcript 里的
  tool_calls 是模型声明的，被权限拒绝的调用也会留在 transcript 里——
  不能因为"它出现过"就当它通过过闸）；
- 再过 ``fs_access.is_path_allowed``（白名单外的路径不读）；
- 读出的内容必须过 ``fs_access.mask_secrets_in_text``（"名字不敏感、
  内容有密钥"的第二层防线）。
- 任何失败都不抛异常：本模块是旁路逻辑，崩了最多是"没有补偿"，不能影响主流程。
"""

import json
import os
import re

from . import fs_access

# handoff 落点：项目内 .agentstudio/ 目录（已被 ignore 规则覆盖，不污染 git）
HANDOFF_RELPATH = os.path.join(".agentstudio", "handoff.md")

# 注入侧上限：handoff 是"启动时的一次性上下文"，比记忆该更省
HANDOFF_INJECT_MAX_CHARS = 8000

# 压缩后重读的预算（字符口径，与项目其他注入的 _cap 系列一致）
REREAD_MAX_FILES = 5
REREAD_PER_FILE_CAP = 3500
REREAD_TOTAL_CAP = 12000

# 哪些工具的参数里可能出现目标文件路径
_TOUCH_TOOL_NAMES = {"Read", "Edit", "MultiEdit", "Write", "DeleteFile"}
_PATH_ARG_KEYS = ("path", "file_path", "target_path", "filepath")

# handoff 里"最后进展"摘录的上限
_HANDOFF_LAST_TEXT_CAP = 2500


def _iter_tool_calls(messages):
    """遍历消息流里的 (工具名, 参数dict)。参数 JSON 解析失败按项目铁律跳过。"""
    for m in (messages or []):
        if not isinstance(m, dict):
            continue
        for tc in (m.get("tool_calls") or []):
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") or {}
            name = str(fn.get("name") or "")
            raw = fn.get("arguments")
            try:
                args = json.loads(raw) if isinstance(raw, str) else (raw or {})
            except Exception:
                continue
            if not isinstance(args, dict):
                continue
            yield name, args


def extract_touched_files(messages, limit=8):
    """按时间顺序（旧→新）提取消息流中被 Read/Edit/Write 等触过的文件路径。

    去重规则：同一路径再次出现时挪到末尾（更"近"），最终返回最近 limit 个。
    只提取路径字符串，不做任何 IO。
    """
    seen = []
    for name, args in _iter_tool_calls(messages):
        if name not in _TOUCH_TOOL_NAMES:
            continue
        p = ""
        for k in _PATH_ARG_KEYS:
            v = args.get(k)
            if isinstance(v, str) and v.strip():
                p = v.strip()
                break
        if not p:
            continue
        if p in seen:
            seen.remove(p)
        seen.append(p)
    if limit and len(seen) > limit:
        seen = seen[-limit:]
    return seen


def _read_head(path, project_dir, cap):
    """过双闸后读文件头部。任何一步不过就返回 None（宁可漏读不可误读）。

    ★ project_dir 必须传真实项目目录：is_path_allowed 在 project_only
      模式下按"路径是否在项目目录内"判定，传空串会退化成拿进程 cwd 判，
      造成项目内文件被误拦。
    """
    try:
        blocked, _reason = fs_access.check_sensitive_path(path)
        if blocked:
            return None
        # ★ is_path_allowed 返回 (bool, reason) 元组 —— 直接 not 的话元组
        #   恒为真值，白名单判断会整个失效（单测 2c 抓到过这个 bug）。
        _allowed, _why = fs_access.is_path_allowed(path, project_dir or "")
        if not _allowed:
            return None
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(max(1, int(cap)))
    except Exception:
        return None


def _rel_display(path, project_dir):
    try:
        if project_dir and (path == project_dir or path.startswith(project_dir + os.sep)
                            or path.startswith(project_dir + "/")):
            return os.path.relpath(path, project_dir)
    except Exception:
        pass
    return path


def build_reread_block(project_dir, messages, max_files=REREAD_MAX_FILES,
                       per_file_cap=REREAD_PER_FILE_CAP, total_cap=REREAD_TOTAL_CAP):
    """构造"压缩后重读"注入块。没有可重读文件时返回空串。

    文件按"最近触过优先"排列，逐个读头部，吃满 total_cap 为止。
    内容过密钥脱敏后才进上下文。
    """
    try:
        paths = extract_touched_files(messages, limit=max(1, int(max_files)))
    except Exception:
        return ""
    if not paths:
        return ""
    parts = []
    total = 0
    for p in reversed(paths):  # 最近触过的排前面，预算不足时优先保住它
        if not os.path.isabs(p) and project_dir:
            p = os.path.join(project_dir, p)
        content = _read_head(p, project_dir, per_file_cap)
        if not content:
            continue
        text, _n = fs_access.mask_secrets_in_text(content, p)
        note = ""
        if len(content) >= per_file_cap:
            note = "\n（…已截断到前 %d 字符，完整内容请用 Read 读取）" % per_file_cap
        block = "### %s\n```\n%s%s\n```\n" % (_rel_display(p, project_dir), text, note)
        if total + len(block) > total_cap:
            break
        parts.append(block)
        total += len(block)
    if not parts:
        return ""
    head = ("【压缩后重读（防失忆补偿）】以下是本次压缩前你最近读/编辑过的文件"
            "**当前**内容，可能正是接下来要改的对象。摘要没有覆盖到的细节以这些"
            "文件内容为准：\n\n")
    return head + "\n".join(parts)


def build_handoff_markdown(user_text, messages, status="done", project_dir=""):
    """从一轮运行的产出消息机械化生成四段式 handoff 正文（不调 LLM、不落盘）。

    四段：
    1. 已完成 —— 按工具类型归类（编辑了哪些文件、跑了什么命令、测试结果）
    2. 已决策 —— 从 decisions.json 读最近 3 条
    3. 未解决 —— 优先从 _TODO_STORE 读最新快照；fallback 到消息流反推
    4. 下一步 —— 最后一条 assistant 消息摘录 + 未完成 todo
    """
    last_assistant = ""
    tool_call_count = 0
    edited_files = []      # Write/Edit/MultiEdit 触过的文件
    commands_run = []      # Bash 命令
    test_results = []      # RunTests 结果摘要
    errors = []            # 工具报错
    pending_todos = []     # 未完成的 todo 项（fallback 用）

    for m in (messages or []):
        if not isinstance(m, dict):
            continue
        if m.get("role") == "assistant":
            c = m.get("content")
            if isinstance(c, str) and c.strip():
                last_assistant = c.strip()
        if m.get("tool_calls"):
            tool_call_count += len(m["tool_calls"])

        # 从 tool_calls 提取操作
        for tc in (m.get("tool_calls") or []):
            fn = (tc.get("function") or {}) if isinstance(tc, dict) else {}
            name = str(fn.get("name") or "")
            raw = fn.get("arguments")
            try:
                args = json.loads(raw) if isinstance(raw, str) else (raw or {})
            except Exception:
                args = {}
            if name in ("Edit", "Write", "MultiEdit"):
                p = args.get("path") or args.get("file_path") or ""
                if p and p not in edited_files:
                    edited_files.append(p)
            elif name == "Bash":
                cmd = str(args.get("command") or "")[:120]
                if cmd:
                    commands_run.append(cmd)
            elif name == "RunTests":
                pattern = str(args.get("pattern") or "")
                test_results.append(f"pattern={pattern}" if pattern else "全量")
            elif name == "TodoWrite":
                for t in (args.get("todos") or []):
                    if isinstance(t, dict) and t.get("status") in ("pending", "in_progress"):
                        pending_todos.append(str(t.get("content") or t.get("id") or "")[:120])

        # 从 tool 结果提取报错
        if m.get("role") == "tool":
            c = m.get("content")
            if isinstance(c, str):
                cl = c.lower()
                if any(x in cl for x in ("error", "失败", "exception", "traceback", "❌")):
                    snippet = c[:200].replace("\n", " ").strip()
                    if snippet:
                        errors.append(snippet)

    files = extract_touched_files(messages, limit=8)
    status_label = {
        "done": "正常结束",
        "error": "异常中止",
        "aborted": "被用户中断",
        "cost_capped": "成本达上限暂停",
        "balance_low": "余额不足暂停",
    }.get(status, status or "正常结束")

    # ── 1. 已完成 ──
    done_parts = []
    if edited_files:
        done_parts.append("**编辑的文件：**\n" + "\n".join(f"- `{f}`" for f in edited_files[:10]))
    if commands_run:
        done_parts.append("**执行的命令：**\n" + "\n".join(f"- `{c}`" for c in commands_run[:8]))
    if test_results:
        done_parts.append("**测试：**\n" + "\n".join(f"- {t}" for t in test_results))
    if files:
        done_parts.append("**读写过的文件（旧→新）：**\n" + ", ".join(f"`{f}`" for f in files))
    if not done_parts:
        done_parts.append("-（本轮没有直接操作文件）")

    # ── 2. 已决策 ──
    decisions_lines = []
    try:
        dec_path = os.path.join(str(project_dir or ""), ".agentstudio", "decisions.json")
        if os.path.isfile(dec_path):
            with open(dec_path, "r", encoding="utf-8", errors="replace") as f:
                decs = json.load(f)
            for d in (decs.get("decisions") or [])[:3]:
                title = str(d.get("title") or "")[:100]
                decision = str(d.get("decision") or "")[:150]
                decisions_lines.append(f"- **{title}**：{decision}")
    except Exception:
        pass

    # ── 3. 未解决 ──
    # ★ 2026-09-24 审核修复：tool_calls 反推只能拿到 TodoWrite 那一调的值，
    #   TaskUpdate 改了状态后完全感知不到。新逻辑：**默认信任 _TODO_STORE 快照**，
    #   只有读不到 store 才退回 tool_calls 反推（健壮性兜底）。
    pending_todos_live = None
    try:
        from .tools import task as _task_mod_for_handoff
        _live_store = getattr(_task_mod_for_handoff, "_TODO_STORE", []) or []
        pending_todos_live = [
            str(t.get("content") or t.get("id") or "")[:120]
            for t in _live_store
            if isinstance(t, dict) and t.get("status") in ("pending", "in_progress")
        ]
    except Exception:
        pass
    if pending_todos_live is not None:
        pending_todos = pending_todos_live
    unresolved_parts = []
    if pending_todos:
        unresolved_parts.append("**未完成的任务：**\n" + "\n".join(f"- [ ] {t}" for t in pending_todos[:10]))
    if errors:
        unresolved_parts.append("**遇到的错误：**\n" + "\n".join(f"- {e}" for e in errors[:5]))
    if not unresolved_parts:
        unresolved_parts.append("-（无未解决项）")

    # ── 4. 下一步 ──
    tail = last_assistant
    if len(tail) > _HANDOFF_LAST_TEXT_CAP:
        tail = tail[:_HANDOFF_LAST_TEXT_CAP] + "\n（…原文过长已截断）"
    next_steps = tail or "（无文本产出）"

    return (
        "# 会话交接（自动生成，勿手工编辑格式）\n\n"
        "- 状态：%s\n"
        "- 用户请求：%s\n\n"
        "## 1. 已完成\n\n%s\n\n"
        "## 2. 已决策\n\n%s\n\n"
        "## 3. 未解决\n\n%s\n\n"
        "## 4. 下一步\n\n%s\n"
        % (status_label,
           (user_text or "（空）").strip()[:500],
           "\n".join(done_parts),
           "（见 .agentstudio/decisions.json）" if not decisions_lines else "\n".join(decisions_lines),
           "\n".join(unresolved_parts),
           next_steps)
    )


def handoff_path(project_dir):
    if not project_dir:
        return ""
    return os.path.join(project_dir, HANDOFF_RELPATH)


def write_handoff(project_dir, user_text, messages, status="done"):
    """把本轮运行结果写成 handoff.md。返回落盘路径；没有实质内容返回 ""。

    「实质内容」判据：至少 1 次工具调用，或有可观的文本产出。
    纯寒暄轮次不写，避免用废话覆盖上一次有价值的交接。
    """
    try:
        path = handoff_path(project_dir)
        if not path:
            return ""
        tool_call_count = sum(
            len(m.get("tool_calls") or [])
            for m in (messages or []) if isinstance(m, dict))
        text_total = sum(
            len(m.get("content") or "")
            for m in (messages or [])
            if isinstance(m, dict) and m.get("role") == "assistant"
            and isinstance(m.get("content"), str))
        if tool_call_count < 1 and text_total < 400:
            return ""
        md = build_handoff_markdown(user_text, messages, status=status, project_dir=project_dir)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(md)
        os.replace(tmp, path)  # 原子替换，中断也不会留下半个文件
        return path
    except Exception:
        return ""


def load_handoff(project_dir, max_chars=HANDOFF_INJECT_MAX_CHARS):
    """读取 handoff 正文。没有/超限截断/读失败一律安全退化。"""
    try:
        path = handoff_path(project_dir)
        if not path or not os.path.isfile(path):
            return ""
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        if len(content) > max_chars:
            content = (content[:max_chars]
                       + "\n（…handoff 过长已截断，全文见 .agentstudio/handoff.md）")
        # handoff 里可能引用/摘录配置文件内容，统一过一遍脱敏再进上下文
        content, _n = fs_access.mask_secrets_in_text(content, path)
        return content
    except Exception:
        return ""


def build_handoff_prompt(project_dir):
    """新会话启动时的注入块。没有 handoff 返回空串（零影响）。"""
    content = load_handoff(project_dir)
    if not content:
        return ""
    return (
        "══════════════════════════════════════════════\n"
        "【上次会话交接（handoff，自动生成）】\n"
        "══════════════════════════════════════════════\n\n"
        "这是上一个会话结束时的自动交接，帮你快速恢复工作状态。注意：\n"
        "1. 交接内容可能已过时 —— 动手前先核实相关文件的**当前**状态；\n"
        "2. 如果当前任务与交接内容无关，直接忽略本块即可；\n"
        "3. 用户没有提到继续上次工作的话，不要主动翻旧账，以当前请求为准。\n\n"
        + content + "\n"
    )

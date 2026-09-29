"""AgentStudio agent tools - git_ops."""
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
def _git_run(args, project_dir, timeout=10):
    """Run a git command and return (stdout, stderr, returncode)."""
    import subprocess
    try:
        r = subprocess.run(["git"] + args, capture_output=True,
                          cwd=project_dir, timeout=timeout)
        # Windows git may output GBK, so try utf-8 first then fallback
        out = _smart_decode(r.stdout)
        err = _smart_decode(r.stderr)
        return out.strip(), err.strip(), r.returncode
    except Exception as e:
        return "", str(e), -1

def _git_status(project_dir):
    """GitStatus tool: show branch, staged/unstaged/untracked files."""
    out, err, rc = _git_run(["rev-parse", "--abbrev-ref", "HEAD"], project_dir)
    if rc != 0:
        return f"[GitStatus] 不是 Git 仓库或 Git 不可用: {err}"
    branch = out
    out, _, _ = _git_run(["status", "--porcelain"], project_dir)
    if not out:
        return f"[GitStatus] 分支: {branch} | 工作区干净，无未提交变更"
    lines = out.split("\n")
    staged, unstaged, untracked = [], [], []
    for line in lines:
        if not line.strip():
            continue
        code = line[:2]
        file = line[3:].strip()
        if code == "??":
            untracked.append(file)
        elif code[0] in "MARC":
            staged.append(file)
        if code[-1] in "MARC" and code != "??":
            unstaged.append(file)
    result = f"[GitStatus] 分支: {branch}\n"
    if staged:
        result += f"已暂存 ({len(staged)}):\n"
        for f in staged[:20]:
            result += f"  + {f}\n"
    if unstaged:
        result += f"未暂存 ({len(unstaged)}):\n"
        for f in unstaged[:20]:
            result += f"  ~ {f}\n"
    if untracked:
        result += f"未跟踪 ({len(untracked)}):\n"
        for f in untracked[:20]:
            result += f"  ? {f}\n"
    return result

def _git_diff(project_dir, staged=False, file=""):
    """GitDiff tool: show unified diff."""
    args = ["diff"]
    if staged:
        args.append("--cached")
    if file:
        args.extend(["--", file])
    out, err, rc = _git_run(args, project_dir)
    if rc != 0:
        return f"[GitDiff] 错误: {err}"
    if not out:
        return f"[GitDiff] 无差异内容{'（已暂存）' if staged else ''}"
    # Truncate very long diffs
    if len(out) > 6000:
        out = out[:6000] + "\n... (diff truncated)"
    return f"[GitDiff]\n{out}"

def _git_log(project_dir, count=10):
    """GitLog tool: show recent commits."""
    out, err, rc = _git_run(["log", f"-{count}", "--oneline", "--format=%h | %an | %ad | %s", "--date=short"], project_dir)
    if rc != 0:
        return f"[GitLog] 错误: {err}"
    if not out:
        return "[GitLog] 无提交历史"
    return f"[GitLog] 最近 {count} 条提交:\n{out}"

def _git_commit(project_dir, message, config=None, emit=None):
    """GitCommit tool: commit staged changes with optional AI-generated message.

    If message is empty or 'auto', generate a Conventional Commits style message
    from the staged diff using the configured LLM.
    """
    msg = (message or "").strip()

    # Auto-generate commit message
    if not msg or msg.lower() == "auto":
        # Get staged diff
        diff_out, _, rc = _git_run(["diff", "--cached", "--stat"], project_dir)
        if rc != 0 or not diff_out.strip():
            # No staged changes, try to get any diff
            diff_out, _, _ = _git_run(["diff", "--stat"], project_dir)
            if not diff_out.strip():
                return "[GitCommit] ⚠️ 没有暂存的变更，无法生成提交消息。请先暂存要提交的文件。"

        # Get actual diff content (limited)
        diff_content, _, _ = _git_run(["diff", "--cached"], project_dir)
        if not diff_content.strip():
            diff_content, _, _ = _git_run(["diff"], project_dir)

        # Truncate diff to avoid excessive token usage
        if len(diff_content) > 4000:
            diff_content = diff_content[:4000] + "\n... (diff truncated)"

        # Generate commit message using LLM
        try:
            from .. import providers
            prov_cfg = (config or {}).get("main") or {}
            if prov_cfg and prov_cfg.get("api_key"):
                sys_prompt = (
                    "You are a commit message generator. Generate a concise commit message "
                    "following the Conventional Commits specification (type: description). "
                    "Types: feat, fix, refactor, docs, style, test, chore, perf, ci, build. "
                    "Rules: "
                    "(1) One line only, under 72 chars. "
                    "(2) Use present tense. "
                    "(3) No period at the end. "
                    "(4) Output ONLY the commit message, nothing else. "
                    "(5) Analyze the diff to determine the most accurate type and description."
                )
                user_msg = f"Generate a commit message for these changes:\n\nDiff stat:\n{diff_out}\n\nDiff:\n{diff_content}"
                messages = [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_msg},
                ]
                parts = []
                for ev in providers.chat(prov_cfg, messages, max_tokens=80, temperature=0.3):
                    if ev.get("type") == "text":
                        parts.append(ev["text"])
                generated = "".join(parts).strip()
                # Clean up: take first line, remove quotes
                if generated:
                    generated = generated.split("\n")[0].strip().strip('"').strip("'")
                    if len(generated) > 10:
                        msg = generated
                        if emit:
                            emit({"type": "notice", "text": f"💬 自动生成提交消息：{msg}"})
        except Exception:
            pass

        # Fallback if generation failed
        if not msg or msg.lower() == "auto":
            # Basic heuristic from diff stat
            files_changed = diff_out.count("\n") + 1 if diff_out.strip() else 0
            msg = f"chore: update {files_changed} files"

    if not msg.strip():
        return "[GitCommit] 错误：提交消息不能为空"

    out, err, rc = _git_run(["commit", "-m", msg], project_dir)
    if rc != 0:
        return f"[GitCommit] 提交失败: {err}"
    return f"[GitCommit] ✅ 提交成功: {msg}\n{out[:300]}"

def _code_review(project_dir, scope="diff", file="", depth="standard", config=None, emit=None):
    """CodeReview tool: perform AI-powered code review.

    Scopes:
      - diff: review unstaged + staged changes in the git repo
      - file: review a single specific file
      - all: review all project files (discouraged for large projects)

    Depths: quick / standard / deep
    """
    from .. import providers as _providers

    # ★ 2026-09-27 应用层智能路由（方案B）：CodeReview 走便宜模型。
    #   代码审查不需要旗舰级推理能力，便宜模型足够发现常见问题。
    #   优先级：agent.cheap_model > helper > 主模型
    _main_cfg = (config or {}).get("main") or {}
    _agent_cfg = (config or {}).get("agent") or {}
    prov_cfg = _main_cfg
    _cheap_label = ""
    _cheap_want = str(_agent_cfg.get("cheap_model") or "")
    if _cheap_want == "helper":
        _h = (config or {}).get("helper")
        if isinstance(_h, dict) and _h.get("api_key") and _h.get("base_url") and _h.get("model"):
            prov_cfg = _h
            _cheap_label = "helper(%s)" % _h.get("model", "?")
    elif _cheap_want:
        for m in ((config or {}).get("models") or []):
            if str(m.get("id")) == _cheap_want or str(m.get("name")) == _cheap_want:
                prov_cfg = m
                _cheap_label = _cheap_want
                break
    if not prov_cfg.get("api_key"):
        return "[CodeReview] ⚠️ 未配置有效的模型 API Key，无法进行 AI 代码审查"

    # Collect code to review
    code_to_review = ""
    files_count = 0

    if scope == "diff":
        # Get both staged and unstaged diffs
        diff_staged, _, _ = _git_run(["diff", "--cached"], project_dir)
        diff_unstaged, _, _ = _git_run(["diff"], project_dir)
        all_diff = ""
        if diff_staged.strip():
            all_diff += "=== 已暂存变更 (staged) ===\n" + diff_staged + "\n\n"
        if diff_unstaged.strip():
            all_diff += "=== 未暂存变更 (unstaged) ===\n" + diff_unstaged + "\n\n"
        if not all_diff.strip():
            return "[CodeReview] ⚠️ 没有检测到代码变更。请先修改代码后再审查，或使用 scope=file 审查指定文件。"
        code_to_review = all_diff
        # Count files changed
        files_count = all_diff.count("diff --git ")
        # ★ 值级脱敏：diff 里可能带着配置文件的密钥改动（-"+ "api_key": "sk-真值"）
        from .. import fs_access as _fsa
        code_to_review, _masked_n = _fsa.mask_secrets_in_text(code_to_review, "diff")
        if _masked_n:
            code_to_review = ("（已对 %d 处密钥字段做脱敏）\n" % _masked_n) + code_to_review
        if len(code_to_review) > 12000:
            code_to_review = code_to_review[:12000] + "\n\n... (diff 过长，已截断，优先审查前面的文件)"

    elif scope == "file":
        if not file:
            return "[CodeReview] 错误：scope=file 时必须提供 file 参数"
        fp = os.path.join(project_dir, file)
        # ★ 敏感文件闸 + 内容级脱敏（2026-09-23，实测真缺陷）：
        #   旧实现这里直接 `open(fp).read()`，**完全没有 fs_access 调用** ——
        #   是本项目唯一一条"独立读文件内容、绕过所有闸门"的路径。
        #   实测（猴补 providers.chat 截获实际 prompt）：
        #     CodeReview(scope='file', file='.env')           → 密钥进 prompt
        #     CodeReview(scope='file', file='credentials.py') → 密钥进 prompt
        #   审查内容是要发给模型的，所以它和 Read/Grep 是同一类"内容进上下文"的
        #   出口，必须用同一套判据收口。
        from .. import fs_access as _fsa
        _blk, _why = _fsa.check_sensitive_path(fp)
        if _blk:
            return (f"[CodeReview] 访问被拒绝：{_why}。\n"
                    f"该文件内容不允许进入 AI 上下文，因此无法送去审查；"
                    f"请不要反复重试或换 scope 绕过。")
        if not os.path.isfile(fp):
            return f"[CodeReview] 错误：文件不存在: {file}"
        try:
            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                code_to_review = f.read()
        except Exception as e:
            return f"[CodeReview] 读取失败: {e}"
        # 名字不敏感的配置文件（config.json 等）靠值级脱敏兜住
        code_to_review, _masked_n = _fsa.mask_secrets_in_text(code_to_review, fp)
        files_count = 1
        if _masked_n:
            code_to_review = ("（已对 %d 处密钥字段做脱敏）\n" % _masked_n) + code_to_review
        if len(code_to_review) > 10000:
            code_to_review = code_to_review[:10000] + "\n... (文件过长，已截断)"

    elif scope == "all":
        # Collect all source files (limited)
        from ..ignore import load_ignore
        is_ignored = load_ignore(project_dir)
        parts = []
        max_files = 30
        max_chars = 15000
        for root, dirs, fnames in os.walk(project_dir):
            rel_root = os.path.relpath(root, project_dir)
            if rel_root != "." and is_ignored(rel_root.replace("\\", "/")):
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if not is_ignored(
                os.path.relpath(os.path.join(root, d), project_dir).replace("\\", "/"))]
            for fn in sorted(fnames):
                if files_count >= max_files or len("".join(parts)) >= max_chars:
                    break
                fp = os.path.join(root, fn)
                rel = os.path.relpath(fp, project_dir).replace("\\", "/")
                if is_ignored(rel):
                    continue
                # 敏感文件闸：scope=all 遍历全项目，逐个判一遍
                from .. import fs_access as _fsa
                _blk, _ = _fsa.check_sensitive_path(fp)
                if _blk:
                    continue
                ext = os.path.splitext(fn)[1].lower()
                if ext not in {'.py', '.js', '.ts', '.tsx', '.jsx', '.java', '.go', '.rs', '.cpp', '.c', '.h', '.rb', '.php', '.vue', '.svelte'}:
                    continue
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read()
                    content, _mk = _fsa.mask_secrets_in_text(content, fp)
                    if len(content) > 1500:
                        content = content[:1500] + "\n... (truncated)"
                    parts.append(f"\n{'='*50}\n📄 {rel}\n{'='*50}\n{content}")
                    files_count += 1
                except Exception:
                    continue
            if files_count >= max_files or len("".join(parts)) >= max_chars:
                break
        if not parts:
            return "[CodeReview] ⚠️ 未找到可审查的源代码文件"
        code_to_review = "\n".join(parts)

    # Build review prompt based on depth
    depth_configs = {
        "quick": {
            "max_issues": 5,
            "categories": "bugs, security, critical performance",
            "detail_level": "brief",
            "max_tokens": 2048,
        },
        "standard": {
            "max_issues": 10,
            "categories": "bugs, security, performance, code style, maintainability",
            "detail_level": "moderate",
            "max_tokens": 3000,
        },
        "deep": {
            "max_issues": 20,
            "categories": "bugs, security vulnerabilities, performance bottlenecks, code smells, architectural issues, error handling, edge cases, test coverage, readability, maintainability, best practices",
            "detail_level": "detailed with code examples",
            "max_tokens": 4096,
        },
    }
    dc = depth_configs.get(depth, depth_configs["standard"])

    system_prompt = f"""You are an expert senior software engineer performing a code review.
Analyze the code for the following issues: {dc['categories']}.

Output format (STRICTLY follow this structure):

## 代码审查报告

### 概览
- 审查文件数: X
- 发现问题数: X
- 整体评分: X/10 (10=perfect)
- 总体评价: one sentence summary

### 问题列表
For each issue, use this format:

**[严重程度] 问题标题**
- 位置：文件:行号
- 类别：bug / security / performance / style / maintainability / other
- 描述：what is wrong and why
- 建议：how to fix it

Severity levels (use these exact labels):
- 🔴 严重 - critical bugs, security vulnerabilities, data loss risks
- 🟠 重要 - significant bugs, performance issues, bad practices
- 🟡 一般 - minor issues, style inconsistencies, readability improvements
- 🟢 建议 - nice-to-have improvements, best practices

### 改进建议总结
Top 3 most impactful improvements to make.

Rules:
1. Be specific and actionable. Reference actual code when possible.
2. Prioritize by severity: critical bugs first, then style last.
3. Don't make up issues — only report real problems.
4. Focus on {dc['max_issues']} most important issues maximum.
5. Detail level: {dc['detail_level']}.
6. Respond in Chinese.
"""

    user_prompt = f"""请审查以下代码：

审查范围：{scope}
审查深度：{depth}
涉及文件数：约 {files_count} 个

--- 待审查的代码 ---
{code_to_review}
--- 代码结束 ---

请按照规定格式输出审查报告。"""

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    if emit:
        # ★ 文案必须点名审查对象（2026-09-19 用户反馈"代码审查那里不明确"）：
        #   旧文案「约 1 个文件」不带文件名——自动审查是逐文件跑的，一次审 4 个
        #   文件就发 4 条一模一样的卡片，用户既不知道在审什么，也没法把
        #   "正在进行"和后面的"完成/未产出"对上号。
        if scope == "file" and file:
            emit({"type": "notice", "text": f"🔍 正在审查 {file}（{depth} 深度）…"})
        else:
            emit({"type": "notice", "text": f"🔍 正在进行代码审查（{depth}，{scope}），涉及约 {files_count} 个文件..."})

    try:
        parts = []
        err_parts = []
        for ev in _providers.chat(prov_cfg, messages, max_tokens=dc["max_tokens"], temperature=0.3):
            t = ev.get("type")
            if t == "text":
                parts.append(ev.get("text") or "")
            elif t == "error":
                # 审查模型可能通过 error 事件上报失败（如触发安全策略、超时、鉴权失败），
                # 之前被静默吞掉、只看到空正文。这里收集起来，给出明确原因。
                err_parts.append(str(ev.get("text") or ev.get("message") or ev))
        result = "".join(parts).strip()
        if err_parts and not result:
            err_txt = "; ".join(err_parts)[:500]
            # ★ 限流要单独识别：这是"等一会儿就好"的临时状态，不是审查本身坏了。
            #   混在通用错误串里，用户既不知道发生了什么，也不知道要不要处理。
            if "429" in err_txt or "Rate limited" in err_txt or "速率限制" in err_txt:
                return ("[CodeReview] 因服务商限流（HTTP 429）未能审查："
                        "请求频率超出当前模型档位的限制。"
                        "稍后重试即可；若频繁出现，可在设置里把自动审查改成更轻的档位，"
                        "或减少连续修改的文件数。")
            return "[CodeReview] 审查失败: " + err_txt
        if not result:
            # 正文为空通常是推理模型把 max_tokens 预算耗在思维链上、没剩空间给正文。
            # 给出可执行的原因，而不是模糊的"未生成结果"。
            return (f"[CodeReview] 审查失败：模型未返回正文内容"
                    f"（可能 max_tokens 被思维链占满，或返回被截断）。"
                    f"可改用 standard/deep 深度，或换非推理模型重试。")
        _label = file if (scope == "file" and file) else f"{scope}，约 {files_count} 个文件"
        return f"[CodeReview] 审查完成（{depth} 深度，{_label}）：\n\n{result}"
    except Exception as e:
        return f"[CodeReview] 审查失败: {type(e).__name__}: {e}"

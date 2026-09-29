"""AgentStudio agent tools - skill."""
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
def _skill(skill_id, project_dir):
    """Skill 工具：按需加载某个技能的 SKILL.md 正文（渐进式披露）。

    清单里模型只看得到技能的 id / name / description；正文要显式加载才可见，
    这样上下文不会被一堆用不上的技能说明占满。
    """
    from ..context import load_available_skills
    try:
        skills = load_available_skills(project_dir)
    except Exception as e:
        return "[Skill Error] %s: %s" % (type(e).__name__, e)

    sid = (skill_id or "").strip().lower()
    if not sid:
        if not skills:
            return "[Skill] 当前没有可用技能。"
        lines = ["[Skill] 可用技能（用 Skill(name=\"<id>\") 加载正文）："]
        for k, v in skills.items():
            lines.append("  - `%s` — %s: %s" % (k, v.get("name", k), v.get("description", "")))
        return "\n".join(lines)

    s = skills.get(sid)
    if not s:
        avail = "、".join("`%s`" % k for k in skills) or "（暂无技能）"
        return "[Skill] 没有名为 `%s` 的技能。可用技能：%s" % (sid, avail)

    return (
        "═══ Skill: %s ═══\n"
        "技能目录：%s\n"
        "（下文是本技能的完整操作说明，请严格按其中的步骤执行）\n\n"
        "%s\n"
        "═══ end of skill ═══" % (s.get("name", sid), s.get("path", ""), s.get("content", ""))
    )


def _bump_prompt(project_dir):
    """写工具 / 记忆 / 决策写入后，标记系统提示易变内容失效（供 Scheme A 冻结缓存重建）。"""
    try:
        from .. import context
        context.bump_prompt_generation(project_dir)
    except Exception:
        pass


def _memory(action, category, text, active_context, project_dir, **kw):
    """Memory tool: save/read project knowledge + 结构化决策记录（ADR 式）。

    action 分两组：
      save / read / update_active —— 项目知识（原有）
      decide / list_decisions      —— 决策记录（2026-09-22 新增）
    """
    from .. import memory as mem
    if action == "read":
        md = mem.load_memory_md(project_dir)
        if not md.strip():
            return "[Memory] 项目还没有记忆记录。用 action=save 来保存第一条经验。"
        return f"[Memory] 当前项目记忆：\n\n{md}"
    elif action == "save":
        if not text:
            return "[Memory] 保存记忆需要提供 text 参数。"
        valid_cats = ["tech_stack", "conventions", "error_lessons", "project_facts", "user_preferences"]
        cat = category if category in valid_cats else "project_facts"
        mem.add_lesson(project_dir, cat, text)
        _bump_prompt(project_dir)
        return f"[Memory] 已保存到 [{cat}]: {text[:100]}"
    elif action == "update_active":
        if not active_context:
            return "[Memory] 更新活跃上下文需要提供 active_context 参数。"
        data = mem.load_memory_json(project_dir)
        data["active_context"] = active_context
        mem.save_memory_json(project_dir, data)
        mem._sync_to_markdown(project_dir, data)
        _bump_prompt(project_dir)
        return f"[Memory] 活跃上下文已更新。"
    elif action == "decide":
        title = kw.get("title") or ""
        body = kw.get("decision") or text or ""
        if not title and not body:
            return "[Memory] 记录决策需要提供 title（一句话说明定了什么）和 decision（结论）。"
        entry = mem.add_decision(
            project_dir,
            title=title,
            decision=body,
            rationale=kw.get("rationale") or "",
            alternatives=kw.get("alternatives") or "",
            consequences=kw.get("consequences") or "",
            category=kw.get("decision_category") or category or "other",
            status=kw.get("status") or "accepted",
            related_files=kw.get("related_files") or [],
            supersedes=kw.get("supersedes") or "",
        )
        _bump_prompt(project_dir)
        if not entry:
            return "[Memory] 决策内容为空，未记录。"
        msg = (f"[Memory] 决策已记录 D{entry['id']} [{entry['category']}] "
               f"{entry['title']} → {entry['decision'][:120]}")
        missing = [k for k in ("rationale", "alternatives", "consequences")
                   if not entry.get(k)]
        if missing:
            # 缺的是「为什么」，而这恰恰是决策记录唯一不可替代的部分
            msg += ("\n⚠️ 这条决策缺少：" +
                    "、".join({"rationale": "理由", "alternatives": "考虑过的替代方案",
                               "consequences": "影响/代价"}[k] for k in missing) +
                    "。补上这几项，它才对后续会话有用（可用同 title 再调一次 decide 就地补齐）。")
        if entry.get("supersedes"):
            msg += f"\n（已把 D{entry['supersedes']} 标记为被取代）"
        return msg
    elif action == "list_decisions":
        rows = mem.list_decisions(
            project_dir,
            status=kw.get("status") or None,
            category=kw.get("decision_category") or None,
            limit=kw.get("limit") or None,
        )
        if not rows:
            return "[Memory] 还没有决策记录。用 action=decide 记录第一条。"
        icon = {"accepted": "✅", "superseded": "🔁", "rejected": "❌"}
        out = [f"[Memory] 共 {len(rows)} 条决策（最近在前）："]
        for d in rows:
            out.append("\n%s D%s [%s] %s" % (icon.get(d.get("status"), "•"),
                                             d.get("id"), d.get("category", "other"),
                                             d.get("title", "")))
            out.append("\n    决定：%s" % d.get("decision", ""))
            if d.get("rationale"):
                out.append("\n    理由：%s" % d["rationale"])
            if d.get("consequences"):
                out.append("\n    影响：%s" % d["consequences"])
            if d.get("related_files"):
                out.append("\n    涉及：%s" % "、".join(str(x) for x in d["related_files"]))
            if d.get("superseded_by"):
                out.append("\n    （已被 D%s 取代）" % d["superseded_by"])
            out.append("\n    记录于 %s\n" % d.get("last_updated", d.get("time", "?")))
        return "".join(out)
    return f"[Memory] 未知 action: {action}"

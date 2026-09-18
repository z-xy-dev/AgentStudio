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

def _memory(action, category, text, active_context, project_dir):
    """Memory tool: save/read project knowledge."""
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
        return f"[Memory] 已保存到 [{cat}]: {text[:100]}"
    elif action == "update_active":
        if not active_context:
            return "[Memory] 更新活跃上下文需要提供 active_context 参数。"
        data = mem.load_memory_json(project_dir)
        data["active_context"] = active_context
        mem.save_memory_json(project_dir, data)
        mem._sync_to_markdown(project_dir, data)
        return f"[Memory] 活跃上下文已更新。"
    return f"[Memory] 未知 action: {action}"

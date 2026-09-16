"""Project memory system — like CLAUDE.md / Cline Memory Bank.

Stores structured markdown that gets injected into the system prompt each session.
AI can read/write it via the Memory tool to accumulate project knowledge.
"""
import os
import json
import time
from datetime import datetime

MEMORY_DIR = ".agentstudio"
MEMORY_FILE = "memory.md"
MEMORY_JSON = "memory.json"


def _ensure_dir(project_dir):
    d = os.path.join(project_dir, MEMORY_DIR)
    if not os.path.isdir(d):
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass
    return d


def get_memory_path(project_dir):
    return os.path.join(project_dir, MEMORY_DIR, MEMORY_FILE)


def get_memory_json_path(project_dir):
    return os.path.join(project_dir, MEMORY_DIR, MEMORY_JSON)


def load_memory_md(project_dir):
    """Read the markdown memory file, return its content (or empty string)."""
    path = get_memory_path(project_dir)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except Exception:
        return ""


def load_memory_json(project_dir):
    """Read structured memory (for programmatic use)."""
    path = get_memory_json_path(project_dir)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return json.load(f)
    except Exception:
        return {
            "tech_stack": [],
            "conventions": [],
            "error_lessons": [],
            "project_facts": [],
            "user_preferences": [],
            "active_context": "",
            "updated_at": None,
        }


def save_memory_md(project_dir, content):
    """Write the full markdown memory file."""
    d = _ensure_dir(project_dir)
    path = os.path.join(d, MEMORY_FILE)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return True
    except Exception:
        return False


def save_memory_json(project_dir, data):
    d = _ensure_dir(project_dir)
    path = os.path.join(d, MEMORY_JSON)
    try:
        data["updated_at"] = datetime.now().isoformat()
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def add_lesson(project_dir, category, text):
    """Add a new lesson/fact to the structured memory. category: tech_stack/conventions/error_lessons/project_facts/user_preferences."""
    data = load_memory_json(project_dir)
    if category not in data:
        data[category] = []
    entry = {
        "text": text,
        "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    if category == "error_lessons":
        entry["count"] = 1
    data[category].append(entry)
    save_memory_json(project_dir, data)
    _sync_to_markdown(project_dir, data)
    return data


def increment_error_count(project_dir, error_text):
    """If this error was seen before, increment its count. Otherwise add it."""
    data = load_memory_json(project_dir)
    for lesson in data.get("error_lessons", []):
        if error_text.lower() in lesson.get("text", "").lower() or lesson.get("text", "").lower() in error_text.lower():
            lesson["count"] = lesson.get("count", 1) + 1
            lesson["last_seen"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            save_memory_json(project_dir, data)
            _sync_to_markdown(project_dir, data)
            return lesson
    new_entry = {
        "text": error_text,
        "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "count": 1,
    }
    data.setdefault("error_lessons", []).append(new_entry)
    save_memory_json(project_dir, data)
    _sync_to_markdown(project_dir, data)
    return new_entry


def _sync_to_markdown(project_dir, data):
    """Rebuild the markdown memory file from the structured JSON."""
    lines = ["# Project Memory", ""]
    ts = data.get("tech_stack", [])
    if ts:
        lines.append("## 技术栈")
        for item in ts:
            lines.append(f"- {item['text']} (记录于 {item.get('time', 'N/A')})")
        lines.append("")

    conv = data.get("conventions", [])
    if conv:
        lines.append("## 项目约定")
        for item in conv:
            lines.append(f"- {item['text']} (记录于 {item.get('time', 'N/A')})")
        lines.append("")

    errs = data.get("error_lessons", [])
    if errs:
        lines.append("## 错误经验（避免重复踩坑）")
        for item in errs:
            cnt = item.get("count", 1)
            last = item.get("last_seen", item.get("time", "N/A"))
            lines.append(f"- [{cnt}x] {item['text']} (最近: {last})")
        lines.append("")

    facts = data.get("project_facts", [])
    if facts:
        lines.append("## 项目事实")
        for item in facts:
            lines.append(f"- {item['text']} (记录于 {item.get('time', 'N/A')})")
        lines.append("")

    prefs = data.get("user_preferences", [])
    if prefs:
        lines.append("## 用户偏好")
        for item in prefs:
            lines.append(f"- {item['text']} (记录于 {item.get('time', 'N/A')})")
        lines.append("")

    ac = data.get("active_context", "")
    if ac:
        lines.append("## 当前活跃上下文")
        lines.append(ac)
        lines.append("")

    lines.append(f"---")
    lines.append(f"_最后更新: {data.get('updated_at', 'N/A')}_")

    save_memory_md(project_dir, "\n".join(lines))


def build_memory_prompt(project_dir):
    """Return a string to inject into the system prompt, or empty string if no memory exists."""
    md = load_memory_md(project_dir)
    if not md.strip():
        return ""
    return f"\n【项目记忆（自动积累，你可以在对话中用 Memory 工具更新）】\n{md}\n"

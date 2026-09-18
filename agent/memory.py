"""Project memory system — like CLAUDE.md / Cline Memory Bank.

Stores structured markdown that gets injected into the system prompt each session.
AI can read/write it via the Memory tool to accumulate project knowledge.
"""
import os
import json
import re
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


MAX_ERROR_LESSONS = 60          # 上限：超了先淘汰最旧的自动记录
MAX_ERROR_TEXT_CHARS = 2000     # 单条上限：记忆是"经验"，不是日志


def _norm_err(text):
    """把一段错误文本归一化成"骨架"，用于判断两条是不是同一类错误。

    去掉时间戳、数字、路径、十六进制地址、空白——这些每次都变，但错误本身没变。
    """
    s = (text or "").lower()
    s = re.sub(r"0x[0-9a-f]+", "", s)
    s = re.sub(r"[a-z]:\\[^\s\"']+", "", s)     # Windows 路径
    s = re.sub(r"/[^\s\"']+", "", s)             # POSIX 路径
    s = re.sub(r"\d+", "", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def increment_error_count(project_dir, error_text):
    """If this error was seen before, increment its count. Otherwise add it.

    去重按「归一化骨架」比对（见 _norm_err），而不是简单的子串包含：
    旧实现用的 `a in b or b in a` 对微调过的错误信息完全失效，导致同一类错误
    反复入库、记忆文件越滚越大，最后把系统提示词撑爆。
    """
    text = (error_text or "").strip()[:MAX_ERROR_TEXT_CHARS]
    if not text:
        return None

    data = load_memory_json(project_dir)
    lessons = data.setdefault("error_lessons", [])
    key = _norm_err(text)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    for lesson in lessons:
        if _norm_err(lesson.get("text", "")) == key:
            lesson["count"] = lesson.get("count", 1) + 1
            lesson["last_seen"] = now
            # 信息量更全的那条胜出：同类错误下次带着更完整的堆栈来时，就地更新
            if len(text) > len(lesson.get("text", "")):
                lesson["text"] = text
            save_memory_json(project_dir, data)
            _sync_to_markdown(project_dir, data)
            return lesson

    lessons.append({"text": text, "time": now, "count": 1})

    # 封顶：自动记录的经验不该无限增长（手工写的不受此限，见 add_lesson）
    if len(lessons) > MAX_ERROR_LESSONS:
        excess = len(lessons) - MAX_ERROR_LESSONS
        del lessons[:excess]

    save_memory_json(project_dir, data)
    _sync_to_markdown(project_dir, data)
    return lessons[-1]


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

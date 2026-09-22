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
DECISIONS_FILE = "decisions.json"

# 决策记录（ADR 式）的单条上限。决策是"为什么这么定"，不是日志：
# 超过这个长度说明它在记过程，该去写文档。
MAX_DECISION_CHARS = 2000
MAX_DECISIONS = 200          # 条数上限：超了淘汰最旧的**已废弃**条目，见 add_decision
DECISION_STATUSES = ("accepted", "superseded", "rejected")

# 决策类别：不写自由文本，只在这几类里选，避免模型造出无穷多种标签
DECISION_CATEGORIES = (
    "architecture",   # 架构选型（框架、分层、通信方式）
    "data",           # 数据模型 / 存储 / 迁移
    "deps",           # 依赖与版本策略
    "api",            # 对外接口约定
    "process",        # 工程流程 / 约定
    "security",       # 安全与权限
    "perf",           # 性能取舍
    "other",
)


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


def _load_decisions(project_dir):
    """读决策台账。文件不存在返回骨架（不落盘，避免只读操作产生副作用）。"""
    path = os.path.join(project_dir, MEMORY_DIR, DECISIONS_FILE)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("decisions"), list):
            return data
    except Exception:
        pass
    return {"decisions": []}


def _save_decisions(project_dir, data):
    d = _ensure_dir(project_dir)
    path = os.path.join(d, DECISIONS_FILE)
    data["updated_at"] = datetime.now().isoformat()
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)     # 原子写：半截文件比没有文件更坏
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def _next_decision_id(decisions):
    """ADR 编号：单调整数，永不复用（复用会让历史引用指错人）。"""
    mx = 0
    for d in decisions or []:
        try:
            mx = max(mx, int(str(d.get("id", "0"))))
        except Exception:
            continue
    return "%04d" % (mx + 1)


def _norm_decision_text(text):
    """归一化，用于判重：去掉空白与标点差异。"""
    s = (text or "").lower()
    s = re.sub(r"[\s，。、；：！？,.;:!?`'\"（）()\[\]【】]+", "", s)
    return s


def add_decision(project_dir, title, decision, rationale="", alternatives="",
                 consequences="", category="other", status="accepted",
                 related_files=None, supersedes=""):
    """记录一条决策（ADR 式）。

    为什么单独一套而不是塞进 error_lessons：错误经验回答"别再踩这个坑"，
    决策回答"当初为什么这么定"。长项目里后者才是新成员/新会话真正缺的——
    没有它，模型（或人）会不断把已经否决的方案重新提一遍。

    同一件事的决策重复写入时**就地更新**而不是追加：重复条目会让上下文
    膨胀，而且"哪条是当前有效版本"变得不可判断。
    """
    title = (title or "").strip()[:200]
    decision = (decision or "").strip()[:MAX_DECISION_CHARS]
    if not title and not decision:
        return None
    if not title:
        title = decision[:60]
    if category not in DECISION_CATEGORIES:
        category = "other"
    if status not in DECISION_STATUSES:
        status = "accepted"
    if isinstance(related_files, str):
        related_files = [related_files]

    data = _load_decisions(project_dir)
    decisions = data.setdefault("decisions", [])
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    # 判重按标题骨架：同一标题视为同一件事
    key = _norm_decision_text(title)
    for d in decisions:
        if _norm_decision_text(d.get("title", "")) == key:
            d.update({
                "decision": decision or d.get("decision", ""),
                "rationale": rationale or d.get("rationale", ""),
                "alternatives": alternatives or d.get("alternatives", ""),
                "consequences": consequences or d.get("consequences", ""),
                "category": category,
                "status": status,
                "last_updated": now,
            })
            if related_files:
                d["related_files"] = sorted(set(d.get("related_files") or []) | set(related_files))
            _save_decisions(project_dir, data)
            return d

    entry = {
        "id": _next_decision_id(decisions),
        "title": title,
        "decision": decision,
        "rationale": (rationale or "").strip()[:MAX_DECISION_CHARS],
        "alternatives": (alternatives or "").strip()[:MAX_DECISION_CHARS],
        "consequences": (consequences or "").strip()[:MAX_DECISION_CHARS],
        "category": category,
        "status": status,
        "related_files": list(related_files or []),
        "supersedes": supersedes or "",
        "time": now,
        "last_updated": now,
    }
    decisions.append(entry)

    # 封顶：优先淘汰最旧的**已废弃**条目（历史价值最低），都不够再淘汰最旧的
    if len(decisions) > MAX_DECISIONS:
        excess = len(decisions) - MAX_DECISIONS
        dropped = 0
        for d in list(decisions):
            if dropped >= excess:
                break
            if d.get("status") in ("superseded", "rejected"):
                decisions.remove(d)
                dropped += 1
        if dropped < excess:
            del decisions[:excess - dropped]

    # 被取代的旧决策标黄，形成链条
    if supersedes:
        for d in decisions:
            if str(d.get("id")) == str(supersedes):
                d["status"] = "superseded"
                d["superseded_by"] = entry["id"]
                break

    _save_decisions(project_dir, data)
    return entry


def list_decisions(project_dir, status=None, category=None, limit=None):
    """读取决策台账，按编号倒序（最近的在前面）。"""
    data = _load_decisions(project_dir)
    out = list(data.get("decisions") or [])
    if status:
        out = [d for d in out if d.get("status") == status]
    if category:
        out = [d for d in out if d.get("category") == category]
    out.sort(key=lambda d: str(d.get("id", "")), reverse=True)
    if limit:
        out = out[:int(limit)]
    return out


def decisions_path(project_dir):
    return os.path.join(project_dir, MEMORY_DIR, DECISIONS_FILE)


def build_decisions_prompt(project_dir, max_items=8, max_chars=2200):
    """把决策台账压成可注入系统提示的一段文本。

    只带「已生效」的（accepted）—— 被取代/否决的留在文件里供查阅，
    但塞进上下文只会让模型以为它们还有效。超预算时先砍后果、再砍理由，
    最后才截断，保证「决定了什么」永远看得见。
    """
    live = [d for d in list_decisions(project_dir, status="accepted")]
    if not live:
        return ""
    live.sort(key=lambda d: str(d.get("id", "")))
    lines = []
    used = 0
    for d in live[-max_items:]:
        head = "D%s [%s] %s → %s" % (d.get("id"), d.get("category", "other"),
                                    d.get("title", ""), d.get("decision", ""))
        extra = ""
        if d.get("rationale"):
            extra += "\n    理由：%s" % d["rationale"]
        if d.get("consequences"):
            extra += "\n    影响：%s" % d["consequences"]
        if d.get("related_files"):
            extra += "\n    涉及：%s" % "、".join(str(x) for x in d["related_files"][:5])
        block = head + extra
        if used + len(block) > max_chars:
            # 退一步：只留标题+结论
            block = head
            if used + len(block) > max_chars:
                break
        lines.append(block)
        used += len(block)
    if not lines:
        return ""
    more = len(live) - len(lines)
    tail = "\n（另有 %d 条更早的决策，需要时用 Memory tool 查）" % more if more > 0 else ""
    return ("\n【已定决策（不要重新讨论已定的方案；确需推翻请说明并记录新决策）】\n"
            + "\n".join(lines) + tail + "\n")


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

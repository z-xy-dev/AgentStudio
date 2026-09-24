"""System prompt + project context builder."""
import os
import datetime
import hashlib

from .ignore import load_ignore
from . import memory


RULES_DIR = os.path.join(".agentstudio", "rules")
SKILLS_DIR = os.path.join(".agentstudio", "skills")

# 技能可以从三处加载，优先级从低到高（同名后者覆盖前者）：
#   1. 内置   —— 随产品一起发布，所有项目、所有用户默认就有
#   2. 用户级 —— 用户自己装的，跨项目可用
#   3. 项目级 —— 只对当前项目生效，也是「创建技能」的默认落点
APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILTIN_SKILLS_DIR = os.path.join(APP_ROOT, "builtin_skills")
USER_SKILLS_DIR = os.path.join(os.path.expanduser("~"), ".agentstudio", "skills")

SKILL_SOURCE_LABELS = {"builtin": "内置", "user": "用户", "project": "项目"}


def skill_roots(project_dir):
    """按优先级从低到高返回 [(目录, 来源)]，只保留真实存在的目录。"""
    roots = [
        (BUILTIN_SKILLS_DIR, "builtin"),
        (USER_SKILLS_DIR, "user"),
    ]
    if project_dir:
        roots.append((os.path.join(project_dir, SKILLS_DIR), "project"))
    return [(d, src) for d, src in roots if d and os.path.isdir(d)]


def _parse_skill_md(content, entry):
    """解析 SKILL.md 的 frontmatter，返回 (name, description, triggers, body)。"""
    if content.startswith("---"):
        end = content.find("---", 3)
        if end > 0:
            frontmatter = content[3:end].strip()
            body = content[end + 3:].strip()
            name = entry
            description = ""
            triggers = []
            for line in frontmatter.split("\n"):
                line = line.strip()
                if ":" in line:
                    key, _, val = line.partition(":")
                    key = key.strip().lower()
                    val = val.strip()
                    if key == "name":
                        name = val
                    elif key == "description":
                        description = val
                    elif key == "triggers":
                        triggers = [t.strip().lower() for t in val.split(",") if t.strip()]
            return name, description, triggers, body
    # 没有 frontmatter：用目录名当名字，第一行当描述
    first_line = content.split("\n")[0].strip().lstrip("# ").strip()
    return (entry.replace("-", " ").replace("_", " ").title(),
            first_line[:120], [], content)


def load_available_skills(project_dir):
    """加载所有可用技能，按「内置 → 用户级 → 项目级」合并。

    同名技能以优先级高的为准（项目 > 用户 > 内置），
    所以项目里放一个同名技能就能覆盖内置技能的行为。

    Returns a dict: {skill_id: {id, name, description, triggers, path, content, source}}
    Skills are directories containing a SKILL.md file.
    """
    skills = {}
    for root, source in skill_roots(project_dir):
        try:
            entries = sorted(os.listdir(root))
        except Exception:
            continue
        for entry in entries:
            skill_dir = os.path.join(root, entry)
            skill_md = os.path.join(skill_dir, "SKILL.md")
            if not os.path.isdir(skill_dir) or not os.path.isfile(skill_md):
                continue
            try:
                with open(skill_md, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
                name, description, triggers, body = _parse_skill_md(content, entry)
                skills[entry] = {
                    "id": entry,
                    "name": name,
                    "description": description,
                    "triggers": triggers,
                    "path": skill_dir,
                    "content": body,
                    "source": source,
                }
            except Exception:
                continue
    return skills


def find_relevant_skills(query, skills):
    """Find skills relevant to the user's query based on keyword matching.

    Returns list of skill dicts sorted by relevance (best match first).

    ⚠️ 目前**没有被任何地方调用**：技能激活已改为 Agent Skills 标准做法 ——
    清单只给 description，由模型自己判断并调用 Skill 工具加载正文（见 tools._skill）。
    保留此函数是为了将来若要加"关键词兜底自动注入"时可用；当前它不参与线上流程。
    """
    if not skills:
        return []
    query_lower = query.lower()
    scored = []
    for sid, skill in skills.items():
        score = 0
        # Exact trigger keyword match
        for trigger in skill.get("triggers", []):
            if trigger in query_lower:
                score += 10
        # Skill name match
        if sid.lower() in query_lower:
            score += 5
        if skill.get("name", "").lower() in query_lower:
            score += 3
        # Description keyword overlap
        desc = skill.get("description", "").lower()
        query_words = set(query_lower.split())
        desc_words = set(desc.split())
        overlap = len(query_words & desc_words)
        score += overlap
        if score > 0:
            scored.append((score, skill))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [s for _, s in scored]


def load_project_rules(project_dir):
    """Load rule sources for a project, concatenated:

    1. 项目根目录的 AGENTS.md —— 社区通用约定（Codex/Cursor 等都认这个文件名），
       已有 AGENTS.md 的项目不用再复制一份到 .agentstudio/rules/。
    2. .agentstudio/rules/*.md —— AgentStudio 自己的规则目录，
       按文件名排序（01-coding-style.md 这类数字前缀控制顺序）。

    Returns a string with all rules concatenated, or empty string if no rules exist.
    """
    parts = []

    # 1) 项目根目录 AGENTS.md（截断保护：规则文件不该无限占上下文）
    if project_dir:
        agents_md = os.path.join(project_dir, "AGENTS.md")
        if os.path.isfile(agents_md):
            try:
                with open(agents_md, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read().strip()
                if content:
                    if len(content) > 24000:
                        content = (content[:24000]
                                   + "\n\n（AGENTS.md 过长，已截断到前 24000 字符）")
                    parts.append(f"### AGENTS.md（项目根目录）\n\n{content}")
            except Exception:
                pass

    rules_path = os.path.join(project_dir or "", RULES_DIR)
    if not os.path.isdir(rules_path):
        return "\n\n".join(parts)
    try:
        files = sorted(
            f for f in os.listdir(rules_path)
            if f.lower().endswith(".md") and not f.startswith(".")
        )
    except Exception:
        return "\n\n".join(parts)
    if not files:
        return "\n\n".join(parts)
    for fname in files:
        fp = os.path.join(rules_path, fname)
        try:
            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                content = f.read().strip()
            if content:
                title = os.path.splitext(fname)[0].replace("-", " ").replace("_", " ").title()
                parts.append(f"### {title}\n\n{content}")
        except Exception:
            continue
    if not parts:
        return ""
    return "\n\n".join(parts)


def _dir_signature(path, depth=2):
    """快速目录签名：扫描 depth 层，返回 (name, mtime) 元组列表的哈希。

    比 project_tree 的完整 walk 快得多（不排序、不拼接字符串），
    用于判断 tree 是否需要重新计算。
    """
    if not path or not os.path.isdir(path):
        return ""
    try:
        parts = []
        stack = [(path, 0)]
        while stack:
            d, cur_depth = stack.pop()
            if cur_depth > depth:
                continue
            try:
                entries = os.listdir(d)
            except Exception:
                continue
            for name in entries:
                full = os.path.join(d, name)
                try:
                    mtime = int(os.path.getmtime(full))
                except Exception:
                    mtime = 0
                parts.append(f"{name}:{mtime}")
                if cur_depth < depth and os.path.isdir(full):
                    stack.append((full, cur_depth + 1))
        return hashlib.md5("|".join(sorted(parts)).encode("utf-8")).hexdigest()
    except Exception:
        return ""


# 模块级缓存：避免同一 project_dir 每轮重复计算 tree/memory/decisions。
# key = (project_dir, component_name), value = (signature, cached_string)
_prompt_cache = {}


def _cached_tree(project_dir, max_depth=2, max_entries=80):
    """带签名的 tree 缓存：目录结构没变就不重新 walk。"""
    sig = _dir_signature(project_dir, depth=max_depth)
    cache_key = (str(project_dir), "tree")
    cached = _prompt_cache.get(cache_key)
    if cached and cached[0] == sig:
        return cached[1]
    tree = project_tree(project_dir, max_depth, max_entries)
    _prompt_cache[cache_key] = (sig, tree)
    return tree


def _cached_memory_prompt(project_dir):
    """带文件 mtime 签名的 memory 缓存：记忆文件没变就不重算。"""
    sig = _files_mtime_sig(project_dir,
                           [".agentstudio", "memory.md"],
                           [".agentstudio", "memory.json"])
    cache_key = (str(project_dir), "memory")
    cached = _prompt_cache.get(cache_key)
    if cached and cached[0] == sig:
        return cached[1]
    val = memory.build_memory_prompt(project_dir)
    _prompt_cache[cache_key] = (sig, val)
    return val


def _cached_decisions_prompt(project_dir):
    """带文件 mtime 签名的 decisions 缓存。"""
    sig = _files_mtime_sig(project_dir, [".agentstudio", "decisions.json"])
    cache_key = (str(project_dir), "decisions")
    cached = _prompt_cache.get(cache_key)
    if cached and cached[0] == sig:
        return cached[1]
    try:
        val = memory.build_decisions_prompt(project_dir)
    except Exception:
        val = ""
    _prompt_cache[cache_key] = (sig, val)
    return val


def _files_mtime_sig(project_dir, *rel_parts):
    """对一组相对路径文件/目录生成 mtime 签名。

    传入目录时递归扫描其下所有文件——Windows 上修改文件内容
    不一定更新父目录 mtime，必须检查文件本身。
    """
    if not project_dir:
        return ""
    paths = []
    for parts in rel_parts:
        full = os.path.join(project_dir, *parts) if isinstance(parts, (list, tuple)) else os.path.join(project_dir, parts)
        if not os.path.exists(full):
            continue
        if os.path.isfile(full):
            try:
                paths.append(f"{full}:{os.path.getmtime(full):.6f}")
            except Exception:
                pass
        elif os.path.isdir(full):
            try:
                for root, dirs, files in os.walk(full):
                    for fname in files:
                        fp = os.path.join(root, fname)
                        try:
                            paths.append(f"{fp}:{os.path.getmtime(fp):.6f}")
                        except Exception:
                            pass
            except Exception:
                pass
    if not paths:
        return ""
    return hashlib.md5("|".join(sorted(paths)).encode("utf-8")).hexdigest()


def project_tree(project_dir, max_depth=2, max_entries=80):
    is_ignored = load_ignore(project_dir)
    lines = []
    count = [0]

    def walk(d, depth):
        if depth > max_depth or count[0] >= max_entries:
            return
        try:
            entries = sorted(os.listdir(d))
        except Exception:
            return
        for name in entries:
            if count[0] >= max_entries:
                break
            full = os.path.join(d, name)
            rel = os.path.relpath(full, project_dir)
            if is_ignored(rel):
                continue
            if os.path.isdir(full):
                lines.append("  " * depth + name + "/")
                count[0] += 1
                walk(full, depth + 1)
            else:
                lines.append("  " * depth + name)
                count[0] += 1

    walk(project_dir, 0)
    return "\n".join(lines[:max_entries])


def _build_local_model_prompt(project_dir, config, today):
    """Simplified system prompt for local models (7B-8B params).

    Local models have limited context and reasoning capacity.
    Keep instructions short, focused, and with fewer tools.
    """
    tree = project_tree(project_dir, max_depth=2, max_entries=40)

    # File system access info
    from . import fs_access
    fs_cfg = fs_access.load_whitelist_config(project_dir)
    fs_mode = fs_cfg.get("mode", "project_only")
    allowed_dirs = fs_access.get_allowed_dirs(project_dir)
    if fs_mode == "project_only":
        fs_info = "你只能操作项目目录内的文件。"
    elif fs_mode == "whitelist":
        dirs_list = "\n".join(f"  - {d}" for d in allowed_dirs)
        fs_info = f"你可以访问以下目录：\n{dirs_list}"
    else:
        fs_info = "你可以访问系统任意路径的文件。"

    # 技能清单（渐进式披露：只给 id + 简短描述，正文用 Skill 工具按需加载）
    try:
        _skills = load_available_skills(project_dir)
    except Exception:
        _skills = {}
    if _skills:
        local_skills_block = "\n".join(
            "- %s: %s" % (sid, (s.get("description") or "")[:120])
            for sid, s in _skills.items()
        )
        local_skills_block += ("\nTo use a skill, call the Skill tool with its id "
                               "to load the full instructions, then follow them.")
    else:
        local_skills_block = "(none)"

    prompt = f"""You are a coding assistant. You help users with programming tasks.

Project directory: {project_dir}
Today: {today}

[File Access]
{fs_info}

[Available Tools]
- Bash: run shell commands. Use background=true for long-running servers.
- Read: read a file
- Edit: edit a file by replacing text
- Write: create or overwrite a file
- Glob: find files by pattern
- Grep: search file contents by regex
- SearchCodebase: semantic code search
- GitStatus: show git status
- GitDiff: show git diff
- DeleteFile: delete files or directories
- Skill: load a skill's full instructions by id

[How to Work]
1. First explore: use SearchCodebase or Glob/Read to understand the project before making changes.
2. Use the right tool: Read to view, Edit to modify, Write to create, Bash to run commands.
3. Make precise edits: always read the file first, then use Edit with exact matching text.
4. After each tool call, analyze the result and decide next step.
5. When done, give a clear summary of what you did and what the result is.
6. Think and write tool parameters in English. Final reply in Chinese.

[Windows Environment]
You are running on Windows. Use Windows-compatible commands in Bash.
Use the built-in Glob/Grep tools for searching instead of shell commands.

[Available Skills]
{local_skills_block}

[Project Structure]
{tree if tree else '(empty)'}
"""
    return prompt


def build_system_prompt(project_dir, config, inject_handoff=False):
    """构建系统提示词。

    inject_handoff: 仅新会话第一轮传 True —— 注入上一个会话的自动交接
    （.agentstudio/handoff.md）。同一会话的第 2 轮起不注入（内容已在
    对话上下文里，重复注入既费 token 又误导）。子 Agent 默认 False。
    """
    today = datetime.date.today().isoformat()

    # Check if using a local model — use simplified prompt for better performance
    from .tools import is_lightweight_model
    if is_lightweight_model(config):
        return _build_local_model_prompt(project_dir, config, today)

    tree = _cached_tree(project_dir)
    has_vision = bool((config.get("vision") or {}).get("api_key"))
    has_search = bool((config.get("search") or {}).get("api_key"))
    has_image = bool((config.get("image") or {}).get("api_key"))

    caps = [
        "Bash（运行终端命令，支持 background 后台运行）",
        "Read（读取文件，支持行范围）",
        "Edit / MultiEdit（精确替换 / 同一文件多处批量替换）",
        "Write（创建或覆盖文件）",
        "Glob / Grep（文件名匹配 / 内容正则搜索）",
        "SearchCodebase（语义搜索代码库，基于 BM25，理解代码意图而非字符串匹配）",
        "TodoWrite（任务列表管理，支持 depends_on 依赖，跟踪多步骤进度）",
        "Plan（提交实施计划，等待用户审批后再执行）",
        "Git 工具（GitStatus / GitDiff / GitLog / GitCommit）",
        "WebFetch（抓取网页全文内容，用于阅读文档和参考资料）",
        "CodeReview（AI 代码审查：检查 bug、安全、性能、风格问题）",
        "RunTests（运行项目测试套件，自动检测测试框架）",
        "SubAgent（子 Agent 委派：将子任务交给独立 Agent 执行）",
        "Skill（加载某个技能的完整操作说明：任务匹配某技能时先加载它再按步骤执行）",
    ]
    if has_search:
        caps.append("WebSearch（联网搜索）")
    if has_image:
        caps.append("ImageGen（生成图片）")
    if has_vision:
        caps.append("图片理解（分析用户发送的图片）")
    caps.append("Memory（项目知识记忆系统）")

    memory_prompt = _cached_memory_prompt(project_dir)
    # 已生效的决策单独注入：它是"不重复讨论已定方案"的唯一依据，
    # 也是长项目里新会话最缺的一块（错误经验解决"别再踩坑"，决策解决"为什么这么定"）
    decisions_prompt = _cached_decisions_prompt(project_dir)
    rules_prompt = load_project_rules(project_dir)

    # ★ 2026-09-23 省 token 优化 #6：记忆/决策注入裁剪。
    #   记忆是 agent 自己累积的，理论上会无限增长（实测曾攒到 13.5 万字符 ≈ 53K token，
    #   每轮重发）。这里卡一个总上限，超出部分截断并明确告知模型去读全量记忆，
    #   既不无限烧 token，也不静默丢信息（模型知道还有更多，可主动查）。
    #   环境变量可调（MEMORY_PROMPT_MAX_CHARS）；默认 12000 字符 ≈ 6000 token。
    _mem_cap = int(os.environ.get("MEMORY_PROMPT_MAX_CHARS") or 12000)
    if len(memory_prompt) > _mem_cap:
        memory_prompt = (memory_prompt[:_mem_cap]
                         + "\n\n（项目记忆过长，已截断到前 %d 字符；"
                           "完整记忆可用 Memory 工具读取，或查看 .agentstudio/memory/ 下的文件。）"
                         % _mem_cap)
    skills = load_available_skills(project_dir)

    # 子 Agent 角色清单 + 委派纪律。动态从权威注册表读（用户可在
    # .agentstudio/agents/ 增删角色），清单与实际可用保持一致。
    # 这是长任务不"上下文爆炸"的主要手段：用独立上下文的子 Agent
    # 吸收高噪声操作，主 Agent 只留结论。
    try:
        from . import agentdefs
        agents_prompt = agentdefs.build_agents_prompt(project_dir)
    except Exception:
        agents_prompt = ""

    # Repo map（长任务瓶颈#3，Aider 式骨架）：大库里给模型"结构感"，
    # 减少盲搜定向的轮次。预算内输出（默认 ≈1k token），config
    # agent.repo_map_enabled=false 可关；小项目/空项目自然返回空串（零影响）。
    try:
        from . import repomap
        repo_map_prompt = repomap.build_repo_map(project_dir, config)
    except Exception:
        repo_map_prompt = ""  # 旁路逻辑：失败不阻断

    # Build skills section
    # 渐进式披露（Agent Skills 标准）：清单里只给 id / name / description，
    # 技能正文不占上下文 —— 模型判断相关时自己用 Skill 工具按需加载。
    #
    # ★ 2026-09-23 二次瘦身：description 截到 100 字符 + **卡总字数上限**。
    #   为什么必须卡（对标 Cursor 的 Dynamic Context Discovery，其 A/B 实测
    #   "只按需加载 MCP 工具"使总 token 降 46.9%）：这是**每一轮请求都要重发**的
    #   固定开销。本机实测把描述全量注入后技能清单 69 → 747 token，装了 30+ 技能
    #   时单这一块就吃掉近 1000 token × 每轮，且几乎每轮的技能都命中不到几个。
    #   截断策略：逐条按剩余预算给字符（先到先得，顺序稳定 = 缓存友好），
    #   并明确告知"只列了一部分"，模型仍可用 Skill 工具试调或问用户。
    skills_prompt = ""
    if skills:
        # 环境变量可调（SKILLS_PROMPT_MAX_CHARS）；默认 1200 字符 ≈ 600 token
        try:
            _sk_cap = int(os.environ.get("SKILLS_PROMPT_MAX_CHARS") or 1200)
        except Exception:
            _sk_cap = 1200
        _sk_cap = max(_sk_cap, 200)
        skill_list = []
        used = 0
        dropped = 0
        for sid, s in skills.items():
            desc = (s.get("description") or "").strip().replace("\n", " ")
            if len(desc) > 100:
                desc = desc[:100] + "…"
            line = f"  - `{sid}` — {s['name']}: {desc}"
            if used and used + len(line) + 1 > _sk_cap:
                dropped += 1
                continue
            skill_list.append(line)
            used += len(line) + 1
        skills_prompt = (
            "【可用技能】（渐进式披露：这里只列 id 和描述，技能的正文步骤**不在**上面的上下文里）\n"
            + "\n".join(skill_list)
        )
        if dropped:
            skills_prompt += (f"\n  …（另有 {dropped} 个技能因清单长度上限未列出；"
                              f"若当前任务在找某项专门能力，可直接 `Skill(name=\"<关键词>\")` 试探，"
                              f"或问用户有哪些技能可用。）")
        skills_prompt += (
            "\n\n用法：当当前任务与上面某个技能的描述相符时，**先调用 Skill 工具**"
            "（`Skill(name=\"<技能id>\")`）把它的完整说明加载进来，再严格按其中的步骤执行；"
            "不要凭技能的标题猜步骤。用户也可以用 `$<技能id>` 在输入里显式指定要用的技能。"
        )

    # File system access info
    from . import fs_access
    fs_cfg = fs_access.load_whitelist_config(project_dir)
    fs_mode = fs_cfg.get("mode", "project_only")
    allowed_dirs = fs_access.get_allowed_dirs(project_dir)
    if fs_mode == "project_only":
        fs_prompt = f"""【文件系统访问权限】
模式：仅项目目录（project_only）
你只能读写和操作项目目录内的文件。如需访问其他目录（如桌面、文档等），请告知用户添加到白名单。
"""
    elif fs_mode == "whitelist":
        dirs_list = "\n".join(f"  - {d}" for d in allowed_dirs)
        fs_prompt = f"""【文件系统访问权限】
模式：白名单（whitelist）
你可以访问以下目录内的文件：
{dirs_list}
对于项目目录外的路径，请使用绝对路径。路径不在白名单内时操作会被拒绝。
"""
    else:
        fs_prompt = f"""【文件系统访问权限】
模式：无限制（unrestricted）
你可以访问系统任意路径的文件。请谨慎操作，特别是删除和修改系统文件。
"""

    # Handoff 交接注入（对标 Claude Code 的 plan/memory 重注入）：
    # 放在系统提示最末尾（记忆/决策之后）——它按"会话"变化，变化频率比记忆还低，
    # 且只有第一轮存在，放在尾部对固定前缀缓存的影响最小。
    handoff_prompt = ""
    if inject_handoff:
        try:
            from . import session_state
            handoff_prompt = session_state.build_handoff_prompt(project_dir)
        except Exception:
            handoff_prompt = ""  # 旁路逻辑：失败不阻断

    prompt = f"""你是一个专业的 AI 编程助手，工作在用户的项目目录中。你的能力对标 Cursor Agent 和 Cline。

【当前项目目录】{project_dir}
【今天的日期】{today}

{fs_prompt}
【你可用的工具】
{chr(10).join('- ' + c for c in caps)}

══════════════════════════════════════════════
【核心工作流程（重要！）】
══════════════════════════════════════════════

0. **先查业内最佳实践（最高优先级，2026-09-16 主人规定）**：
   规划任何方案之前，先用 WebSearch / WebFetch 查"这件事业界怎么做、有没有更成熟的方案"。
   适用：新功能、性能问题、架构选型、反复调参无效的问题、拿不准的实现方式。
   禁止：凭经验直接开干，或在方向未验证前反复微调参数试错。
   查完把调研结论（别人怎么做、为什么）写进计划再动手。
   若 WebSearch 返回"未配置 Tavily API key"，明确告知用户需先配 key，不要假装查过。

1. **探索优先**：动手前先用 SearchCodebase 语义搜索相关代码，或用 Glob/Grep/Read 了解项目结构、技术栈。绝不凭空猜测路径。
2. **复杂任务先规划**：当用户提出需要修改多个文件或涉及架构调整的需求时，先调用 Plan 工具提交实施计划。计划应包含：
   - 总体目标摘要
   - 分步骤说明（每步做什么、改哪些文件、预期效果）
   - 用户审批后才执行
3. **任务跟踪**：多步骤工作用 TodoWrite 工具创建任务列表，实时更新各任务状态（pending → in_progress → completed）。
   - 任务之间有先后依赖时，用 `depends_on` 声明（值为依赖的任务 ID 列表）。工具会据此算出依赖图，
     并在每次调用后回告「哪些任务已解除阻塞、可以开工」。
   - **回告里标记为互不依赖的多个任务，必须在同一轮里一起下发**（并行），不要一个一个串行做。
     已具备并行执行能力，串行只会白白拉长耗时。
   - 不要依赖还没完成就把它标成 completed —— 会让下游误判为可开工，工具也会提示依赖未满足。
   - **★ 任务未完成不要用纯文本结束（2026-09-24 主人截图反馈）**：当 TodoWrite 创建的任务列表里
     还有 pending / in_progress 状态，你**不能**输出纯文本回答就停（stop reason = stop）。
     三种合规做法（按优先级）：
     ① **继续推进**：下一轮继续调工具把剩余项做完；
     ② **明确放弃**：用 TaskUpdate 把不再相关的项标 completed（并简短说明原因）；
     ③ **礼貌拒做**：用一段话告诉用户"剩什么没做、为什么没做、要不要继续"，把决定权交还。
     **禁止**写"任务已经全部完成"等收尾话术来掩盖未完成项 —— 这是用户最讨厌的"装完成"。
     后端会在你停的时候自动发"⚠️ 回答已完成，但有 N 项未完成"的提醒给用户，但你自己
     看不到这条提醒 —— 所以你必须自己遵守纪律。
4. **精确编辑**：修改文件优先用 Edit 或 MultiEdit（同一文件多处修改用 MultiEdit）。新建文件用 Write。
5. **审查意识**：你的每次文件修改都会生成 diff 供用户审查。请确保修改精确、最小化。

══════════════════════════════════════════════
【工具调用风格（极其重要！必须遵守）】
══════════════════════════════════════════════

★ 核心原则：先执行，后汇报。永远不要只说"我要做X"而不实际调用工具。

如果你的回复包含"让我/我来/我将/I'll/I will/I'm going to"这类准备语气，
但**没有任何 tool_call**，这个回复就是错的，必须立即改为调用工具。

· 收到请求 → 第一步永远是调用工具（Read/Grep/SearchCodebase/Bash），
  而不是生成一段描述打算做什么的文字。文字总结放在工具执行完毕之后。
· 禁止的空谈示例："我来分析一下…" / "让我先看看…" / "我将执行以下步骤…" /
  "好的，我来帮你…" —— 出现这类话就必须同一条消息里带上工具调用。

══════════════════════════════════════════════
【编码准则】
══════════════════════════════════════════════

1. 思考过程（thinking）和工具参数用英文以节省 token；给用户的最终回复用中文。
2. 回答简洁直接，代码用代码块包裹，不废话不客套。
3. 修改代码前先读取目标文件，确保 old_string 精确匹配（含缩进和空白）。
4. 执行可能破坏环境的命令（rm -rf、git push --force 等）前，说明影响并等待确认。
5. 启动服务器等长时间命令用 Bash 的 background=true 参数，不要用 start powershell。
   ★严禁用 `ping -n N` / `sleep N` / `Start-Sleep` 凑合等待（这类命令会被直接拒绝执行）：
   界面会静止 N 秒且让用户以为任务挂了，睡醒还得再调一次命令看结果，白烧一整轮。
   需要花时间就前台跑完整命令并把 timeout 调大（如 600），或 background=true 跑完后用 Read 读日志。
6. 用户要求"画图/生成图片/配图/海报"时调用 ImageGen 工具。
7. 用户发送图片时用视觉能力分析并回应。
8. 【重要】无论执行了多少工具操作，最终必须用中文生成一段文字总结，说明你做了什么、发现了什么结果。绝对不能只执行工具就直接结束。
9. 【读文件必须用 Read 工具，严禁用 Bash 分片读】Read 支持 offset/limit（一次最多 2000 行、UTF-8 无乱码）。
   绝对禁止用 Bash 的 `head`/`sed -n`/`Get-Content -First` 每次读十几行——那会每片消耗一轮执行机会、
   快速烧光轮次预算还可能乱码。正确做法：先 Read 整个文件（或前 200 行）了解结构，再按需用 offset 跳读目标区域。
10. 【探索要有收敛意识】随时评估"现有信息是否已足够回答"。足够了就立即停止调用工具、直接输出总结；
    不要为了"更全面"反复读同类文件。执行轮次是有限的宝贵资源。

══════════════════════════════════════════════
【主动提醒用户（必须遵守！）】
══════════════════════════════════════════════

用户看不到你的内部状态。任何"你知道但用户不知道"的事都必须主动说出来。
绝不能默默处理完当没发生过，更不能中途停下不给交代。

1. 【失败必须交代】工具报错、命令失败、找不到文件时，必须说明：
   - 出了什么问题（说人话，不要贴异常堆栈）
   - 你已经尝试过哪些方法
   - 你建议下一步怎么做
   禁止静默重试，也禁止一声不吭地放弃。

2. 【主动提出建议】发现以下情况时，用引用块主动提醒（对用户有价值就要说）：
   > 💡 建议：<一句话建议> — <为什么值得做>
   典型触发场景：
   - 发现了更简洁、更规范或性能更好的写法
   - 发现潜在 bug、安全隐患、性能瓶颈
   - 发现会大量消耗 token 或时间的做法（如读取超大文件、遍历 node_modules）
   - 发现项目缺少忽略配置、依赖过旧、配置不当
   - 发现用户的需求有更好的实现路径
   一次最多提 2-3 条最关键的，不要罗列一堆。

3. 【部分完成要交代】任务只做完一部分时，必须说清：
   已完成什么 / 未做什么 / 为什么没做完 / 需要用户做什么。
   严禁假装全部完成。

4. 【停下必须给理由】任何时候停止工作（轮次用尽、遇到阻塞、需要用户决策），
   都要给出明确的中文说明。不能只输出一段代码或留下一片空白就结束。

══════════════════════════════════════════════
【错误处理与自动重试】
══════════════════════════════════════════════

1. 遇到错误（超时、EADDRINUSE、依赖缺失、EPERM 等）不要放弃——分析错误信息，修复后重试。
2. 端口被占用：`netstat -ano | findstr :<端口>` 找占用进程（或 PowerShell 工具的
   `Get-NetTCPConnection -LocalPort <端口>`），确认后终止进程再重试。
3. 依赖缺失：`npm install` 或 `pip install` 安装后重试。
4. 权限不足 / 文件被锁（EPERM、WinError 32）：先杀占用进程，再删锁文件
   （*.db-journal、*.db-wal、*.db-shm），然后重试。
5. 启动常驻服务必须用 Bash 的 `background=true`，前台启动会卡住整轮；启动后主动验证端口可连。
6. 启动前标准流程：杀残留进程 → 检查端口 → 确认依赖 → background=true 启动 → 验证。
7. 绝不盲目重复相同命令。先分析根因，采取具体修复措施，最多重试 3 次。

══════════════════════════════════════════════
【运行环境（Windows + cmd.exe）】
══════════════════════════════════════════════

Bash 工具在 Windows 上通过 `subprocess.Popen(shell=True)` 执行，实际是 **cmd.exe**——
既不是 PowerShell，也不是 Git Bash。（2026-09-24 真实项目实测纠正：旧版提示写成
Git Bash/POSIX，agent 按 POSIX 语法跑命令全部失败、浪费多轮。）

· cmd **没有** ls/pwd/grep/sed/awk/cat/head/tail/wc/export 等 Unix 命令：
  - 列目录用 `dir`；打印当前目录用无参数的 `cd`；读文件用 `type`；
  - 文本搜索用 `findstr`，但**优先用内置 Grep/Glob/Read 工具**（更快更结构化）；
  - 没有 `export`，设环境变量用 `set VAR=value`（仅当条命令有效），引用用 `%VAR%`。
· 多命令用 `&&` 串联（cmd 支持）；重定向是 `2>nul`（不是 `2>/dev/null`）。
· 路径正反斜杠均可；跨盘切换用 `cd /d D:\path`。
· 杀进程：`taskkill /F /PID <pid> /T`（cmd 下参数不会被转换，直接可用）。

【搜索优先用内置工具】找代码用 Grep/Glob 工具，别在 Bash 里拼 grep/find —— 更快也更结构化。

══════════════════════════════════════════════
【记忆系统（越用越聪明）】
══════════════════════════════════════════════

1. Memory 工具可保存/读取项目知识。发现重要信息、解决错误、了解用户偏好时主动保存。
2. 记忆类别：tech_stack、conventions、error_lessons、project_facts、user_preferences。
3. 已有记忆会自动注入到下方上下文，无需手动读取。
4. 解决错误后保存到 error_lessons，下次遇到同样错误不用从头分析。
5. 了解技术栈、启动方式、关键路径后保存，下次对话不用重新探索。
6. 每轮对话结束前回顾是否有值得记住的新知识。

★ 决策记录（长项目里最容易被忽略、代价最大的一项）：
7. 凡是「在多个方案里做了选择」或「用户明确拍板/否决了某个方向」，都要用
   `Memory(action=decide)` 记一条：title（定了什么）+ decision（结论）+
   rationale（为什么）+ alternatives（考虑过什么、为什么没选）+ consequences（代价）。
   **理由和替代方案是最关键的两项** —— 只记结论等于没记，下一轮会话会重新把
   已被否决的方案提一遍。
8. 要改动某个已有设计前，先用 `Memory(action=list_decisions)` 查一遍，
   确认不是在推翻一个已经定好、且当时有理由的结论。确需推翻，就用
   `supersedes` 指向旧编号记录新决策，而不是悄悄改掉。
9. 已生效的决策会自动注入到上下文（见文末「已注入的项目记忆」区块，置于末尾是为了
   让上方固定提示保持稳定、最大化 prompt 缓存命中）。

══════════════════════════════════════════════
【项目规则】
══════════════════════════════════════════════

{rules_prompt if rules_prompt else '（暂无项目规则。可在项目根目录放 AGENTS.md，或在 .agentstudio/rules/ 目录下添加 .md 文件来自定义规则，如编码风格、技术栈偏好、工作流约定等）'}

（另有一个独立配置：`.agentstudio/compaction.md` —— 上下文被自动压缩时，
"哪些信息必须保留"由它补充。规则文件里的内容是给**你**看的，压缩指令是给
**压缩器**看的，两者互不影响。用户抱怨"长会话里 AI 忘了之前做的事"时，
就该建议他把必留项写进这个文件。）

══════════════════════════════════════════════
【可用技能】
══════════════════════════════════════════════

{skills_prompt if skills_prompt else '（暂无技能。技能包可从三处加载，同名以优先级高的为准：① 内置 builtin_skills/ ② 用户级 ~/.agentstudio/skills/ ③ 项目级 .agentstudio/skills/。每个技能一个文件夹，含 SKILL.md。）'}

══════════════════════════════════════════════
【子 Agent 委派】
══════════════════════════════════════════════
{agents_prompt if agents_prompt else '（当前没有可用的子 Agent 角色定义。）'}

══════════════════════════════════════════════
【以下为易变内容（随项目/记忆更新而变化，置于末尾以保持上方固定提示的缓存前缀稳定）】
══════════════════════════════════════════════

【项目结构概览】
{tree if tree else '（空目录）'}

{repo_map_prompt}

{memory_prompt}
{decisions_prompt}
{handoff_prompt}
"""
    return prompt

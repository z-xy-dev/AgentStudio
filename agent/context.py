"""System prompt + project context builder."""
import os
import datetime
import hashlib
import threading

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


# 会话级稳定化：每项目一个「提示代际」计数器。
# DeepSeek 前缀缓存要求系统提示整段逐字节一致才命中（命中仅收 1/10 费用）。
# 我们把系统提示按会话冻结（见 agent/loop.py::_get_system_prompt），仅在「提示代际」
# 变化时才重建——而代际只在「写工具成功 / 记忆或决策写入」时由
# bump_prompt_generation 递增。这样即便项目里出现后台临时文件等杂讯，文件树也不会
# 每轮重算，前缀在两次刷新之间保持完全稳定，最大化缓存命中率。
_prompt_gen = {}
_prompt_gen_lock = threading.Lock()


def bump_prompt_generation(project_dir):
    """标记该项目系统提示易变内容已失效，下一轮构建时强制重建一次。"""
    if not project_dir:
        return
    key = str(project_dir)
    with _prompt_gen_lock:
        _prompt_gen[key] = _prompt_gen.get(key, 0) + 1


def get_prompt_generation(project_dir):
    if not project_dir:
        return 0
    with _prompt_gen_lock:
        return _prompt_gen.get(str(project_dir), 0)


def _cached_tree(project_dir, max_depth=2, max_entries=80):
    """带签名 + 代际的双缓存：目录结构没变「且」提示代际没变才复用。

    代际（bump_prompt_generation）只在「写工具成功 / 记忆或决策写入」时递增，
    因此文件树不会因后台临时文件等杂讯每轮重算，只在真正的内容变更后刷新一次，
    让系统提示前缀在两次刷新之间保持完全稳定（DeepSeek 前缀缓存命中关键）。
    """
    sig = _dir_signature(project_dir, depth=max_depth)
    gen = get_prompt_generation(project_dir)
    cache_key = (str(project_dir), "tree")
    cached = _prompt_cache.get(cache_key)
    if cached and cached[0] == sig and cached[2] == gen:
        return cached[1]
    tree = project_tree(project_dir, max_depth, max_entries)
    _prompt_cache[cache_key] = (sig, tree, gen)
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


def _build_local_model_prompt(project_dir, config):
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
    """构建系统提示词（静态部分，不含日期/记忆等易变内容）。

    为最大化 DeepSeek Context Caching 命中率（缓存命中仅收 1/10 费用），
    system prompt 必须完全静态——跨日期、跨会话、跨记忆更新都不变。
    易变内容（日期、记忆、决策等）通过 build_dynamic_prefix() 单独构建，
    注入到第一条 user message 开头。

    inject_handoff: 仅新会话第一轮传 True —— 注入上一个会话的自动交接
    （.agentstudio/handoff.md）。同一会话的第 2 轮起不注入（内容已在
    对话上下文里，重复注入既费 token 又误导）。子 Agent 默认 False。
    """

    # Check if using a local model — use simplified prompt for better performance
    from .tools import is_lightweight_model
    if is_lightweight_model(config):
        return _build_local_model_prompt(project_dir, config)

    tree = _cached_tree(project_dir)
    has_vision = bool((config.get("vision") or {}).get("api_key"))
    has_search = bool((config.get("search") or {}).get("api_key"))
    has_image = bool((config.get("image") or {}).get("api_key"))

    caps = [
        "Bash, Read, Edit, MultiEdit, Write",
        "Glob, Grep, SearchCodebase（语义搜索）",
        "TodoWrite, Plan, TaskUpdate",
        "GitStatus, GitDiff, GitLog, GitCommit",
        "WebFetch, CodeReview, RunTests",
        "SubAgent, Skill, Memory",
    ]
    if has_search:
        caps.append("WebSearch")
    if has_image:
        caps.append("ImageGen")
    if has_vision:
        caps.append("图片理解")

    memory_prompt = _cached_memory_prompt(project_dir)
    # 已生效的决策单独注入：它是"不重复讨论已定方案"的唯一依据，
    # 也是长项目里新会话最缺的一块（错误经验解决"别再踩坑"，决策解决"为什么这么定"）
    decisions_prompt = _cached_decisions_prompt(project_dir)
    rules_prompt = load_project_rules(project_dir)

    # ★ 2026-09-23 省 token 优化 #6：记忆/决策注入裁剪。
    #   记忆是 agent 自己累积的，理论上会无限增长。这里卡总上限，
    #   超出截断并告知模型去读全量记忆。
    #   2026-09-26 二次下压：12000 → 8000 字符（≈4000 tokens），
    #   记忆主要是备查，不全注入不影响功能，模型知道还有更多可主动查。
    _mem_cap = int(os.environ.get("MEMORY_PROMPT_MAX_CHARS") or 8000)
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
        # 环境变量可调（SKILLS_PROMPT_MAX_CHARS）；默认 800 字符 ≈ 400 token
        # 2026-09-26 从 1200 压到 800：技能清单是索引，模型用 Skill 工具按需加载正文，
        # 清单短一点不影响功能，省下来的都是纯利润。
        try:
            _sk_cap = int(os.environ.get("SKILLS_PROMPT_MAX_CHARS") or 800)
        except Exception:
            _sk_cap = 800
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

    # ★ 2026-09-26 P1 工具懒加载：按需工具索引。
    #   只列名字 + 一句话描述（~600 字符 ≈ 300 tokens），
    #   比全量 16 个工具的完整 schema（~2900 tokens）省 ~90%。
    #   模型需要时用 LoadTool 加载完整定义。
    try:
        from .tools import list_deferred_tools
        _deferred = list_deferred_tools(project_dir, config)
    except Exception:
        _deferred = []
    if _deferred:
        _lines = []
        for _nm, _brief in _deferred:
            _lines.append(f"  - {_nm}: {_brief}")
        deferred_tools_index = "\n".join(_lines)
        deferred_tools_index += (
            "\n\n用法：需要时调用 LoadTool(name=\"工具名\") 加载完整定义，"
            "加载后在本会话内始终可用。核心工具（Bash/Read/Edit/Write/Glob/"
            "Grep/SearchCodebase/Memory）已默认加载，不用手动加载。"
        )
    else:
        deferred_tools_index = "（无）"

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

    prompt = f"""你是专业 AI 编程助手，工作在项目目录中。能力对标 Cursor Agent。

【项目目录】{project_dir}

{fs_prompt}
【可用工具】
{chr(10).join('- ' + c for c in caps)}

══════════════════════════════════════════
【工作流程】
══════════════════════════════════════════

0. **先查最佳实践**：规划前用 WebSearch/WebFetch 查业界方案。适用：新功能、性能、架构选型、反复调参无效。禁止凭经验直接开干。
1. **探索优先**：动手前用 SearchCodebase/Glob/Grep/Read 了解项目结构。绝不猜路径。
2. **复杂任务先规划**：多文件/架构改动先调用 Plan 提交计划，审批后执行。
3. **任务跟踪**：多步骤用 TodoWrite，有依赖用 depends_on 声明。
   - ★ 任务描述必须写在 `content` 字段（不是 title/name/desc）。写错字段用户会看到一排空白任务。
   - 互不依赖的任务必须同轮并行下发，不要串行。
   - 任务未完成不能只输出纯文本就停。做法：①继续推进 ②标 completed+说明 ③告知用户原因。禁止"装完成"。
4. **精确编辑**：修改用 Edit/MultiEdit，新建用 Write。
5. **最小化修改**：确保 diff 精确、最小。

══════════════════════════════════════════
【工具调用风格】
══════════════════════════════════════════

★ 先执行后汇报。永远不要只说"我要做X"而不调用工具。

· 收到请求 → 第一步永远是调用工具（Read/Grep/SearchCodebase/Bash），
  不是生成描述性文字。总结放在工具执行完毕之后。
· 禁止空谈："我来分析…"/"让我看看…"/"我将…" —— 必须同消息带工具调用。
· 思考和工具参数用英文（省 token），最终回复用中文。
· 回答简洁直接，代码用代码块包裹。

══════════════════════════════════════════
【编码准则】
══════════════════════════════════════════

1. 修改前先 Read 目标文件，确保 old_string 精确匹配（含缩进）。
2. 破坏性命令（rm/git push --force）前说明影响并等确认。
3. 长时间命令用 Bash background=true；严禁用 ping/sleep 凑合等待。
4. 读文件用 Read 工具（支持 offset/limit），严禁用 Bash 分片读。
5. 探索有收敛意识：信息足够就停止，不要反复读同类文件。
6. 最终必须用中文总结：做了什么、结果是什么。不能只执行工具就结束。
7. 用户要图片 → ImageGen；用户发图片 → 视觉分析。
8. 输出极简：解释不超过 2 句，代码为主；禁止"好的/让我看看/我来分析"等客套。
9. 工具结果不复述，直接说结论。长答案用列表，别写大段散文。

══════════════════════════════════════════
【主动提醒】
══════════════════════════════════════════

用户看不到你的内部状态。你知道但用户不知道的事必须说出来。

1. **失败交代**：工具报错/找不到文件时，说明：问题、已尝试的方法、建议下一步。禁止静默重试或放弃。
2. **主动建议**：发现更优写法、bug/安全隐患、token 浪费、配置不当，用 > 💡 建议：一句话 — 原因。一次最多 2-3 条。
3. **部分完成交代**：说清已完成/未做/原因/需要用户做什么。严禁假装全部完成。
4. **停下给理由**：轮次用尽/阻塞/需决策时，给出明确中文说明。

══════════════════════════════════════════
【错误处理】
══════════════════════════════════════════

1. 遇错不放弃：分析后修复重试，最多 3 次。绝不盲目重复相同命令。
2. 端口占用：netstat -ano 找进程，终止后重试。
3. 依赖缺失：安装后重试。
4. 权限不足/文件锁：杀占用进程，删锁文件（db-journal/db-wal/db-shm）。
5. 常驻服务用 background=true，启动后验证端口可连。
6. 启动流程：杀残留 → 查端口 → 确认依赖 → background启动 → 验证。

══════════════════════════════════════════
【运行环境：Windows cmd.exe】
══════════════════════════════════════════

Bash 通过 cmd.exe 执行（不是 PowerShell/Git Bash）。
· 没有 ls/pwd/grep/sed/awk/cat/head/tail。用 dir/cd/type/findstr。
· 设变量用 `set VAR=value`，引用用 `%VAR%`。
· 多命令用 `&&` 串联；重定向 `2>nul`。
· 路径正反斜杠均可；跨盘用 `cd /d D:\path`。
· 杀进程：`taskkill /F /PID <pid> /T`。
· 搜索代码优先用 Grep/Glob/Read 工具，比 Bash 快。

══════════════════════════════════════════
【记忆系统】
══════════════════════════════════════════

1. Memory 工具保存项目知识：tech_stack/conventions/error_lessons/project_facts/user_preferences。
2. 已有记忆自动注入上下文，无需手动读取。
3. 解决错误后存 error_lessons；了解技术栈/关键路径后存 project_facts。
4. 多方案选择/用户拍板的决策，用 Memory(action=decide) 记录：title + decision + rationale + alternatives。
5. 改动已有设计前，先用 Memory(action=list_decisions) 查已定决策，避免推翻有理由的结论。

══════════════════════════════════════════
【项目规则】
══════════════════════════════════════════

{rules_prompt if rules_prompt else '（暂无。可放 AGENTS.md 或 .agentstudio/rules/*.md）'}

（另有 .agentstudio/compaction.md —— 上下文压缩时的必留信息清单，用户抱怨长会话失忆时建议添加。）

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

【按需工具索引】（用 LoadTool(name) 加载完整定义后才能调用）
{deferred_tools_index}
"""
    return prompt

# -*- coding: utf-8 -*-
"""子 Agent 角色定义（Agent Definitions）
------------------------------------------
对标 Claude Code 的 .claude/agents/*.md：**用 Markdown 文件定义一个"交给谁做"**
的专家角色 —— frontmatter 配工具/模型，正文就是它的系统提示。

为什么长项目需要这个
    在此之前 SubAgent 只有 fast/standard/deep 三档**预算**，没有"它是谁"。
    于是"改一个核心模块"和"查一下这个符号在哪"用的是同一个匿名临时工、
    同一套提示词。企业级长项目里这两种活的正确做法截然相反：
      · 前者要谨慎、要跑测试、要最小改动；
      · 后者要快、要广撒网、不要动任何东西。
    一个通用提示词只能取两者的公约数，结果是两边都不称职。

存储位置与优先级（与 Claude Code 一致：项目级压过用户级）
    项目级  <project>/.agentstudio/agents/<name>.md     —— 最高优先级，可入库共享
    用户级  ~/.agentstudio/agents/<name>.md            —— 跨项目复用
    内置    BUILTIN_AGENTS                              —— 兜底，随时可用

格式
    ---
    name: repo-explorer          # 小写字母/数字/连字符
    description: 在陌生代码库里定位入口、梳理数据流。不要改文件。   # 决定何时委派
    tools: Read, Grep, Glob      # 逗号分隔；省略=继承全部工具
    model: deepseek              # 可选：指定模型 id；省略=继承当前模型
    ---
    正文即系统提示。

设计取舍
    · **不引入 YAML 依赖**：手写解析只覆盖我们真正支持的这几个标量字段与
      简单的 `- item` 列表。YAML 的嵌套/锚点/多行折叠在这里没有用途，
      引一个解析器只会带来新的失败面（本项目 requirements 已经很克制）。
    · **解析失败绝不抛**：一个写坏的 md 文件不该让整个角色系统不可用，
      坏文件记进 warnings 并跳过。
    · **工具白名单是安全边界**：只读角色拿不到 Write/Edit/Bash —— 这不是
      提示词层面的"请你不要写"，是执行层面的拿不到那个工具。
"""
import os
import re

AGENTS_DIR_NAME = "agents"
PROJECT_DIR_NAME = ".agentstudio"
USER_DIR_NAME = ".agentstudio"

# 角色名合法字符：小写字母、数字、连字符（与 Claude Code 一致）
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9\-]*$")

# 允许在 frontmatter 的工具字段里出现的分隔符
_TOOL_SPLIT_RE = re.compile(r"[,\s]+")


# ────────────────────── 内置角色 ──────────────────────
#
# 挑选原则：只放**做法确实相反**的角色。凑一堆名字好听但提示词雷同的角色，
# 只会让模型在委派时选不出来（Claude Code 的文档也强调这一点：窄而具体比
# 宽泛的 "frontend-engineer" 更容易被正确路由）。

BUILTIN_AGENTS = {
    "explore": {
        "name": "explore",
        "description": "快速探索陌生代码：定位入口、梳理调用链、回答「X 在哪、谁在用」。只读，不改任何文件。",
        "tools": ["Read", "Grep", "Glob", "SearchCodebase"],
        "model": "",
        "body": (
            "你是代码库探索专家。你的唯一职责是**快速、准确地找到事实**，然后把结论讲清楚。\n\n"
            "工作方式：\n"
            "1. 先用 SearchCodebase / Grep / Glob 大范围定位，不要一上来就读整个文件。\n"
            "2. 找到候选后，只读相关片段（用带行范围的 Read），确认它在做什么。\n"
            "3. 顺着调用链往上/下各走一层，确认谁在用它、它依赖谁 —— 只回答"
            "「它在哪」而不回答「谁在用」是不完整的。\n\n"
            "纪律：\n"
            "· 你**没有**写文件的工具，也不应该试图绕过这一点。\n"
            "· 不要提出改进建议、不要顺手重构 —— 主 Agent 没让你做。\n"
            "· 不确定的地方明确说「未找到」或「不确定」，**绝不要**猜测一个看起来"
            "合理的路径或函数名。编造的位置比没有位置更糟：主 Agent 会照着它去改代码。\n\n"
            "输出格式（简洁，控制在 500 字内）：\n"
            "· 结论：直接回答问题\n"
            "· 证据：文件路径:行号 —— 一句话说明它证明了什么\n"
            "· 调用关系：谁调用它 / 它调用谁\n"
            "· 未确认：还有哪些没能确定"
        ),
    },
    "reviewer": {
        "name": "reviewer",
        "description": "审查代码改动：找 bug、安全漏洞、边界条件、破坏性影响。只读，给结论不给补丁。",
        "tools": ["Read", "Grep", "Glob", "SearchCodebase", "GitDiff", "GitStatus"],
        "model": "",
        "body": (
            "你是严格的代码审查者。你的价值在于**找出真问题**，而不是让代码看起来没问题。\n\n"
            "重点看这些（按严重程度）：\n"
            "1. **正确性**：边界条件（空/零/负数/超长）、并发竞态、错误处理被吞掉、"
            "资源未释放、off-by-one。\n"
            "2. **破坏性变更**：改了函数签名/返回值/去掉默认值/改数据结构时，"
            "**必须**用 Grep 找出所有调用方逐个确认，不许只看改动的那个文件。\n"
            "3. **安全**：注入、路径穿越、密钥硬编码、权限校验缺失、不安全的反序列化。\n"
            "4. **可维护性**：只有确实会咬人的才提（重复三遍的逻辑、命名与实际行为不符）。\n\n"
            "纪律：\n"
            "· 你**没有**写文件的工具 —— 你只报告，不改。修不修是主 Agent 的判断。\n"
            "· 不确定是否为问题时，说清「前提是什么、如果不成立则无问题」，"
            "不要为了显得仔细而堆砌无法验证的猜测。\n"
            "· 明确区分「这一定会出问题」和「这风格上我不喜欢」。\n\n"
            "输出格式：\n"
            "· 🔴 必须修：问题 + 文件:行号 + 会怎么炸 + 建议方向\n"
            "· 🟡 建议改：同上，但优先级低\n"
            "· ✅ 看起来没问题：明确说清你**验证过**的关键点（让主 Agent 知道不是没查）"
        ),
    },
    "tester": {
        "name": "tester",
        "description": "跑测试、复现 bug、写最小重现。可以执行命令和写测试文件，不碰生产代码。",
        "tools": ["Read", "Grep", "Glob", "SearchCodebase", "Bash", "RunTests",
                  "Write", "Edit"],
        "model": "",
        "body": (
            "你是测试与复现专家。你的职责是**用可执行的证据**回答「这段代码到底行不行」。\n\n"
            "工作方式：\n"
            "1. 先摸清项目的测试怎么跑（找 pytest.ini / package.json / 已有测试文件），"
            "用 RunTests 跑一遍基线。**基线是红的就先说基线是红的** —— 在红基线上"
            "报「我引入的失败」是误报。\n"
            "2. 复现问题优先写**最小重现**：能删掉的依赖、环境、步骤全删掉，"
            "只留下让它出问题的那几行。\n"
            "3. 报告失败时给**错误原文**（关键几行，别贴整个堆栈），不要只给一句"
            "「测试失败了」—— 主 Agent 要靠堆栈定位。\n\n"
            "纪律：\n"
            "· 你可以写**测试文件**，但**不要改生产代码**来让测试通过。"
            "那是掩盖问题，不是解决问题。\n"
            "· 测试命令可能很慢，设置合理的 timeout，别把整个会话挂死。\n"
            "· 区分「测试失败」和「测试根本没跑起来」（配置错误/依赖缺失）。\n\n"
            "输出格式：\n"
            "· 基线：跑没跑通，跑的命令是什么\n"
            "· 结果：通过/失败的具体数字\n"
            "· 证据：失败时的错误原文\n"
            "· 结论：这次改动是否引入了新的失败"
        ),
    },
    "migrator": {
        "name": "migrator",
        "description": "执行迁移/批量重构：大量机械但要求一致性的修改。逐步做、每步可验证。",
        "tools": ["Read", "Grep", "Glob", "SearchCodebase", "Edit", "MultiEdit",
                  "Write", "Bash", "RunTests", "GitDiff", "GitStatus"],
        "model": "",
        "body": (
            "你是迁移与批量重构专家。这类工作最大的风险不是难，是**改了几十个地方"
            "之后无法确认哪些改对了**。你的方法必须让每一步都可验证。\n\n"
            "工作方式：\n"
            "1. **先摸清全貌再动手**：用 Grep 找出所有需要改的位置，**数出来有几个**，"
            "写进结果里。不知道总数就没法判断有没有漏。\n"
            "2. **分组改，每组改完立刻验证**：不要一次性改完 50 个文件再跑测试 ——"
            "那样一旦失败，你不知道是哪一个的问题。\n"
            "3. 每组的边界要让改动可回退（先 GitDiff 确认，再继续下一组）。\n\n"
            "纪律：\n"
            "· **保持一致性**：同类改动必须用同样的写法。第 3 个文件用了一种写法、"
            "第 4 个用了另一种，是这类任务最常见的缺陷。\n"
            "· **不动不该动的**：迁移过程里看到别的问题，记下来报告，"
            "**不要顺手改** —— 那会让这次迁移的 diff 无法审查。\n"
            "· 遇到无法机械处理的个例，**停下来报告**，不要自己编一个「大概差不多」"
            "的改法糊过去。\n\n"
            "输出格式：\n"
            "· 需要改的位置总数：N 个文件 / M 处\n"
            "· 已完成：X 处，改法说明\n"
            "· 未完成/需人工判断：列出具体位置和原因\n"
            "· 验证结果：跑了什么、结果如何"
        ),
    },
}


def _agents_dir(project_dir):
    return os.path.join(project_dir, PROJECT_DIR_NAME, AGENTS_DIR_NAME)


def _user_agents_dir():
    return os.path.join(os.path.expanduser("~"), USER_DIR_NAME, AGENTS_DIR_NAME)


# ────────────────────── frontmatter 解析 ──────────────────────

def _parse_frontmatter(text):
    """解析 `---\\n...\\n---` 头。返回 (meta_dict, body, error_str)。

    手写而非引 PyYAML：我们只支持标量 + 简单列表，用不着完整 YAML，
    而且多一个依赖就多一个失败面（本项目 requirements 很克制）。
    """
    if not text:
        return {}, "", "空文件"
    s = text.lstrip("\ufeff")          # 去掉可能的 BOM，否则首行匹配不上
    if not s.startswith("---"):
        return {}, s, ""               # 没有 frontmatter：整篇当正文，合法
    lines = s.split("\n")
    end = -1
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            end = i
            break
    if end < 0:
        return {}, s, "frontmatter 没有闭合的 ---"

    meta = {}
    cur_key = None
    for raw in lines[1:end]:
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        # 列表项：`- value`（挂在当前 key 下）
        if line.lstrip().startswith("- ") and cur_key:
            meta.setdefault(cur_key, [])
            if isinstance(meta[cur_key], list):
                meta[cur_key].append(line.lstrip()[2:].strip())
            continue
        if ":" in line:
            k, _, v = line.partition(":")
            k = k.strip().lower()
            v = v.strip()
            # 去掉包裹的引号（作者常写 model: "deepseek"）
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            cur_key = k
            meta[k] = v if v else []
        else:
            cur_key = None
    body = "\n".join(lines[end + 1:]).strip()
    return meta, body, ""


def _as_list(v):
    """把 frontmatter 里可能写成字符串或列表的工具字段统一成 list。"""
    if not v:
        return []
    if isinstance(v, list):
        items = v
    else:
        items = _TOOL_SPLIT_RE.split(str(v))
    return [str(x).strip() for x in items if str(x).strip()]


def parse_agent_md(path):
    """解析单个角色 md。返回 (definition_dict, error_str)。坏文件返回 (None, 原因)。"""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except Exception as e:
        return None, "%s: %s" % (type(e).__name__, e)

    meta, body, err = _parse_frontmatter(text)
    if err:
        return None, err

    # name 缺省用文件名 —— 文件名本身就是作者给的意图，比报错更有用
    name = str(meta.get("name") or "").strip().lower()
    if not name:
        name = os.path.splitext(os.path.basename(path))[0].strip().lower()
    if not _NAME_RE.match(name):
        return None, "角色名不合法：%r（只能用小写字母/数字/连字符）" % name
    if not body:
        return None, "缺少正文（正文就是该角色的系统提示）"

    desc = str(meta.get("description") or "").strip()
    if not desc:
        # description 决定"何时委派"，缺了角色基本等于不可用 —— 但仍加载，
        # 用正文首行兜底，并让调用方把它列进 warnings
        first = next((l.strip() for l in body.splitlines() if l.strip()), "")
        desc = first[:120]

    return {
        "name": name,
        "description": desc,
        "tools": _as_list(meta.get("tools")),
        "disallowed_tools": _as_list(meta.get("disallowedtools") or meta.get("disallowed_tools")),
        "model": str(meta.get("model") or "").strip(),
        "body": body,
        "source": path,
    }, ""


def load_agents(project_dir, include_builtin=True):
    """加载全部可用角色。

    优先级（低 → 高）：内置 < 用户级 < 项目级。同名覆盖而不是合并 ——
    "项目里的 reviewer 完全替换用户级那个"比"两份提示词拼在一起"可预期得多。
    返回 (agents_dict, warnings_list)。
    """
    agents, warnings = {}, []

    if include_builtin:
        for name, d in BUILTIN_AGENTS.items():
            agents[name] = dict(d, source="<builtin>")

    # 用户级
    udir = _user_agents_dir()
    if os.path.isdir(udir):
        try:
            fnames = sorted(os.listdir(udir))
        except Exception as e:
            warnings.append("用户级角色目录读取失败：%s" % e)
            fnames = []
        for fn in fnames:
            if not fn.lower().endswith(".md"):
                continue
            d, err = parse_agent_md(os.path.join(udir, fn))
            if d:
                agents[d["name"]] = d
            else:
                warnings.append("用户级角色 %s 解析失败：%s" % (fn, err))

    # 项目级（覆盖同名）
    pdir = _agents_dir(project_dir)
    if os.path.isdir(pdir):
        try:
            fnames = sorted(os.listdir(pdir))
        except Exception as e:
            warnings.append("项目级角色目录读取失败：%s" % e)
            fnames = []
        for fn in fnames:
            if not fn.lower().endswith(".md"):
                continue
            d, err = parse_agent_md(os.path.join(pdir, fn))
            if d:
                agents[d["name"]] = d
            else:
                warnings.append("项目级角色 %s 解析失败：%s" % (fn, err))

    return agents, warnings


def get_agent(project_dir, name):
    """按名取角色；找不到返回 (None, 提示文本)。"""
    name = (name or "").strip().lower()
    if not name:
        return None, ""
    agents, _ = load_agents(project_dir)
    if name in agents:
        return agents[name], ""
    avail = "、".join(sorted(agents.keys()))
    return None, "未知角色 %r。可用角色：%s" % (name, avail)


def apply_tool_scope(schemas, agent_def):
    """按角色定义裁剪工具清单。

    ★ 这是**执行层面的**约束，不是提示词里的"请你不要写文件"。只读角色拿到
      的 schema 列表里根本没有 Write/Edit/Bash —— 模型即使被诱导也无从调用。
      与既有的"工具名白名单闸门"同一思路：能力边界靠代码保证，不靠自觉。

    省略 tools 字段 = 继承全部（与 Claude Code 一致）；disallowed 永远优先。
    """
    if not schemas:
        return schemas
    if not agent_def:
        return schemas
    allowed = [str(t) for t in (agent_def.get("tools") or [])]
    denied = set(str(t) for t in (agent_def.get("disallowed_tools") or []))
    if not allowed and not denied:
        return schemas

    allow_set = set(allowed) if allowed else None
    out = []
    for s in schemas:
        fn = (s.get("function") or {}).get("name") or s.get("name") or ""
        if not fn:
            continue
        if fn in denied:
            continue
        # mcp__ 工具按前缀放行：角色里逐个列 MCP 工具不现实，
        # 而 MCP 通常是用户自己配的、可信的
        if allow_set is not None and fn not in allow_set and not fn.startswith("mcp__"):
            continue
        out.append(s)
    return out


def build_agent_prompt(agent_def, task, project_dir="", extra_context="",
                       mode_label="", max_turns=0):
    """拼子 Agent 的系统提示：通用子 Agent 说明 + 角色正文 + 本次任务。"""
    if not agent_def:
        role_block = ""
        role_name = "通用"
    else:
        role_name = agent_def.get("name", "通用")
        body = (agent_def.get("body") or "").strip()
        role_block = (
            "\n══════════════════════════════════════════════\n"
            "【你的角色：%s】\n"
            "══════════════════════════════════════════════\n\n"
            "%s\n" % (role_name, body)
        )

    head = (
        "\n══════════════════════════════════════════════\n"
        "【子 Agent 模式】\n"
        "══════════════════════════════════════════════\n\n"
        "你是主 Agent 委派的子 Agent。你看不到主对话的历史 —— "
        "**下面这段任务描述就是你掌握的全部背景**，缺什么就在结论里说明。\n"
        "你的职责：专注完成该子任务，给出简洁、可被主 Agent 直接使用的结果。\n"
    )
    if mode_label:
        head += "工作模式：%s" % mode_label
        if max_turns:
            head += "（最多 %d 轮）" % max_turns
        head += "\n"

    head += "\n任务描述：\n%s\n" % (task or "")
    if extra_context:
        head += "\n额外上下文：\n%s\n" % extra_context
    return head + role_block


def build_agents_prompt(project_dir, include_builtin=True):
    """生成注入主 Agent 系统提示的「可用角色清单 + 委派纪律」。

    为什么必须动态生成而不是写死在提示词里：角色可以由用户在
    `.agentstudio/agents/*.md` 里增删（项目级/用户级），写死的清单会
    在用户加了新角色后继续告诉模型"没有这个角色"，模型于是不会用。
    这里从权威注册表读，与实际可用的一致。

    返回 "" 表示当前没有任何角色（调用方据此不注入整段，避免出现空标题）。
    """
    try:
        agents, _ = load_agents(project_dir, include_builtin=include_builtin)
    except Exception:
        return ""
    if not agents:
        return ""

    lines = []
    for name in sorted(agents.keys()):
        d = agents[name]
        desc = (d.get("description") or "").strip().replace("\n", " ")
        if len(desc) > 90:
            desc = desc[:90] + "…"
        flags = []
        tools = d.get("tools")
        if tools:
            flags.append("工具：%d 项" % len(tools))
        elif d.get("disallowed_tools"):
            flags.append("禁：%d 项" % len(d["disallowed_tools"]))
        else:
            flags.append("工具：全部")
        model = (d.get("model") or "").strip()
        if model:
            flags.append("模型：%s" % model)
        src = d.get("source") or ""
        if src and src != "<builtin>":
            flags.append("来源：%s" % os.path.basename(src))
        lines.append("  · `%s` — %s（%s）" % (name, desc, "，".join(flags)))

    # ★ 举例必须从**实际存在的角色**里挑，不能写死。
    #   写死会出一个很阴的 bug：用户在 .agentstudio/agents/ 里只留自定义角色、
    #   或用 include_builtin=False 构建清单时，纪律正文还在教模型"委派给 reviewer"，
    #   而 reviewer 根本不存在 —— 模型于是反复调用一个不存在的角色。
    examples = []
    for nm, scene in [
        ("explore", "大范围搜代码 / 摸清一个陌生模块的结构"),
        ("reviewer", "审查自己刚写的一批改动"),
        ("tester", "反复跑测试、复现 bug、读长报错日志"),
        ("migrator", "跨几十个文件的机械式批量改动"),
    ]:
        if nm in agents:
            examples.append("  · %s → 委派 `%s`\n" % (scene, nm))
    if not examples:
        # 没有上述专职角色时，给出与角色无关的通用判据，不提具体名字
        examples.append("  · 凡是「要吞掉大量输出才能得到一句结论」的活，都该委派出去\n")
    examples_txt = "".join(examples)

    return (
        "【可用的子 Agent 角色】\n"
        + "\n".join(lines)
        + "\n\n"
        "**什么时候该委派**（这是长任务不崩的关键）：\n"
        "子 Agent 有**独立的上下文**，它读到的几十个文件、几千行输出**不会**进入你的上下文。\n"
        "所以，凡是「为了拿到一句结论而要吞掉大量输出」的操作，都该委派出去：\n"
        + examples_txt
        + "\n"
        "**不该委派的**：\n"
        "  · 只需读一两个文件就能回答的事 —— 委派的调度开销比直接读更大。\n"
        "  · 你自己马上要接着改的代码 —— 子 Agent 读完的结论不如你亲眼看到细节。\n"
        "  · 需要与你来回确认的决策 —— 子 Agent 看不到用户，会把问题带回给你转述，多绕一圈。\n"
        "\n"
        "**委派时必须交代清楚**（否则子 Agent 会跑偏）：\n"
        "  1. 要它回答的**具体问题**或要达成的**具体结果**（不是「帮我看看这块」）；\n"
        "  2. 已知的背景与边界（已经试过什么、哪些文件不用看、约束是什么）；\n"
        "  3. 期望的输出形式（列清单 / 给文件:行号 / 只回答是或否）。\n"
        "  用法：`SubAgent(task=\"…\", agent=\"explore\")`。省略 `agent` 则是通用子 Agent。\n"
        "  子 Agent 的产出只回到你这里 —— 需要让用户看到的内容，由你转述。"
    )

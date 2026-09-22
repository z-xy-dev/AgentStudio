"""AgentStudio agent tools - registry."""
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

from .codebase import (
    _search_codebase,
)

from .exec_cmd import (
    _bash,
    _bash_background,
)

from .fs import (
    _delete_file,
    _edit,
    _glob,
    _grep,
    _multi_edit,
    _read,
    _resolve_or_error,
    _write,
)

from .git_ops import (
    _code_review,
    _git_commit,
    _git_diff,
    _git_log,
    _git_status,
)

from .skill import (
    _memory,
    _skill,
)

from .subagent import (
    _subagent,
)

from .task import (
    _plan,
    _task_update,
    _todo_write,
    drop_sub_store,
)

from .testing import (
    _run_tests,
)

from .web import (
    _image_gen,
    _webfetch,
    _websearch,
)
# ---- tool metadata -------------------------------------------------------
# category: read | write | exec  (used by permission logic)
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "Bash",
            "description": "在项目的终端里运行 shell 命令（Windows 用 cmd）。用于编译、测试、查看文件、运行脚本等。对于长时间运行的命令（如 npm run dev / python server.py），设置 background=true 让它在后台运行。可以通过 cwd 参数指定工作目录（需在白名单内）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "要执行的 shell 命令"},
                    "timeout": {"type": "integer", "description": "超时秒数，默认30。npm install等慢命令可设为120。", "default": 30},
                    "background": {"type": "boolean", "description": "设为true时命令在后台运行（用于启动服务器等持续运行的命令），立即返回不等待。", "default": False},
                    "cwd": {"type": "string", "description": "工作目录（相对路径或绝对路径，需在白名单内）。不填则使用项目目录。"}
                },
                "required": ["command"],
            },
        },
        "category": "exec",
    },
    {
        "type": "function",
        "function": {
            "name": "Read",
            "description": "读取项目中的文件内容。可指定行范围。",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件路径（相对项目目录）"},
                    "offset": {"type": "integer", "description": "起始行（从 1 开始），默认 1"},
                    "limit": {"type": "integer", "description": "读取行数，默认 2000"},
                },
                "required": ["path"],
            },
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "Edit",
            "description": "在文件中精确替换一段文本。必须提供旧的原文和新的替换文本。",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件路径（相对项目目录）"},
                    "old_string": {"type": "string", "description": "要被替换的原文（需唯一）"},
                    "new_string": {"type": "string", "description": "替换后的新文本"},
                },
                "required": ["path", "old_string", "new_string"],
            },
        },
        "category": "write",
    },
    {
        "type": "function",
        "function": {
            "name": "Write",
            "description": "写入或创建文件。如果文件已存在则覆盖，不存在则创建。",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件路径（相对项目目录）"},
                    "content": {"type": "string", "description": "要写入的文件内容"},
                },
                "required": ["path", "content"],
            },
        },
        "category": "write",
    },
    {
        "type": "function",
        "function": {
            "name": "Glob",
            "description": "按通配符查找项目中的文件路径，例如 '**/*.py'。适合定位文件。",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "glob 模式，如 'src/**/*.ts'"},
                    "path": {"type": "string", "description": "可选，限定搜索的起始子目录"},
                },
                "required": ["pattern"],
            },
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "Grep",
            "description": "在项目文件中按正则搜索内容，返回匹配的文件与行。",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "正则表达式"},
                    "glob": {"type": "string", "description": "可选，按文件类型过滤，如 '*.py'"},
                    "path": {"type": "string", "description": "可选，限定搜索目录"},
                },
                "required": ["pattern"],
            },
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "WebSearch",
            "description": "联网搜索实时信息（默认免 key：Bing RSS；在设置里填了 Tavily/Brave 的 api_key 则自动切换过去）。适合查文档、最新资讯、报错解决方案。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词"}
                },
                "required": ["query"],
            },
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "WebFetch",
            "description": "抓取网页全文内容。当你需要读取某个 URL 的完整内容（如文档、博客、API 参考）时使用，比 WebSearch 提供更详细的信息。",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "要抓取的网页 URL"},
                    "max_chars": {"type": "integer", "description": "最大字符数，默认 8000", "default": 8000},
                },
                "required": ["url"],
            },
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "ImageGen",
            "description": "用通义万相生成图片。当你需要根据文字描述画图、做配图、生成海报时使用。返回图片 URL。",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "画面描述（中文即可，越具体越好）"},
                    "size": {"type": "string", "description": "可选尺寸，如 1024*1024 / 1024*768 / 768*1024，默认 1024*1024"},
                },
                "required": ["prompt"],
            },
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "Memory",
            "description": ("记忆或检索项目知识，以及记录结构化决策。\n"
                            "· action=save：保存经验（类别 tech_stack/conventions/error_lessons/project_facts/user_preferences）\n"
                            "· action=read：读取完整记忆\n"
                            "· action=update_active：更新当前活跃上下文\n"
                            "· action=decide：记录一条**决策**（定了什么 / 为什么 / 考虑过哪些替代方案 / 代价）。"
                            "凡是在多个方案里做了选择、或用户明确拍板了某个方向（技术选型、数据模型、依赖策略、接口约定、"
                            "以及明确的否决），都应记录。它是后续会话「不重复讨论已定方案」的唯一依据。\n"
                            "· action=list_decisions：查已有决策（改方案前先查，避免推翻已定结论而不自知）"),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["save", "read", "update_active", "decide", "list_decisions"], "description": "save=保存记忆, read=读取全部记忆, update_active=更新活跃上下文, decide=记录决策, list_decisions=查询决策"},
                    "category": {"type": "string", "enum": ["tech_stack", "conventions", "error_lessons", "project_facts", "user_preferences"], "description": "记忆类别（action=save 时用）"},
                    "text": {"type": "string", "description": "要记住的内容（action=save 时必填）"},
                    "active_context": {"type": "string", "description": "当前活跃上下文（action=update_active 时必填）"},
                    "title": {"type": "string", "description": "决策标题：一句话说明定了什么（action=decide 时必填，同标题视为同一条决策，会就地更新）"},
                    "decision": {"type": "string", "description": "决策结论：具体定了什么（action=decide 时必填）"},
                    "rationale": {"type": "string", "description": "为什么这么定（最关键的一项，别省）"},
                    "alternatives": {"type": "string", "description": "考虑过但没选的替代方案，以及为什么没选"},
                    "consequences": {"type": "string", "description": "这个决定的代价 / 影响 / 后续约束"},
                    "decision_category": {"type": "string", "enum": ["architecture", "data", "deps", "api", "process", "security", "perf", "other"], "description": "决策类别（action=decide / list_decisions 时用）"},
                    "status": {"type": "string", "enum": ["accepted", "superseded", "rejected"], "description": "决策状态（默认 accepted；list_decisions 时可按此过滤）"},
                    "related_files": {"type": "array", "items": {"type": "string"}, "description": "相关文件路径"},
                    "supersedes": {"type": "string", "description": "被本决策取代的旧决策编号（如 '0003'）"},
                    "limit": {"type": "integer", "description": "list_decisions 最多返回几条（默认全部，最近在前）"},
                },
                "required": ["action"],
            },
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "TodoWrite",
            "description": ("创建或更新任务列表，用于跟踪多步骤工作的进度。首次调用时传入完整的任务列表，"
                            "后续调用更新各任务状态。前端会实时渲染任务面板。\n"
                            "可用 depends_on 声明任务间的依赖关系；工具会回告哪些任务已解除阻塞、"
                            "可以在同一轮里并行下发（互不依赖的任务不要串行做）。"),
            "parameters": {
                "type": "object",
                "properties": {
                    "todos": {
                        "type": "array",
                        "description": "任务列表",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "description": "任务ID（如 '1', '2', '3'）"},
                                "content": {"type": "string", "description": "任务描述"},
                                "status": {"type": "string", "enum": ["pending", "in_progress", "completed"], "description": "pending=待执行, in_progress=执行中, completed=已完成"},
                                "priority": {"type": "string", "enum": ["high", "medium", "low"], "description": "优先级"},
                                "depends_on": {"type": "array", "items": {"type": "string"}, "description": "本任务依赖的任务ID列表；只有这些任务全部 completed 后本任务才可开工。不依赖任何任务就留空或不传。"}
                            },
                            "required": ["id", "content", "status", "priority"],
                        },
                    },
                },
                "required": ["todos"],
            },
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "TaskUpdate",
            "description": ("更新单个任务的状态（完成/进行中）。比 TodoWrite 更轻量，只需传 task_id 和新状态。"
                            "每完成一个子步骤就应调用一次，让用户实时看到进度。"
                            "调用后会回告哪些任务因此解除阻塞、可以开工（多个互不依赖的可并行下发）；"
                            "若依赖还没完成就标 completed，会被提示依赖未满足。"),
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "要更新的任务 ID"},
                    "status": {"type": "string", "enum": ["pending", "in_progress", "completed"], "description": "新状态"},
                },
                "required": ["task_id", "status"],
            },
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "Plan",
            "description": "提交实施计划供用户审批。当用户提出复杂需求（需要修改多个文件、架构调整、新功能开发）时，先用此工具提交一个结构化计划。用户审批后才开始执行。计划应包含每个步骤的具体操作描述、涉及文件、依赖关系等。",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "description": "计划摘要：一句话描述总体目标"},
                    "steps": {
                        "type": "array",
                        "description": "实施步骤列表",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "description": "步骤ID（如 'step-1'）"},
                                "title": {"type": "string", "description": "步骤标题"},
                                "detail": {"type": "string", "description": "详细说明：要做什么、修改哪些文件、预期效果"},
                                "files": {"type": "array", "items": {"type": "string"}, "description": "预计涉及的文件路径"},
                                "depends_on": {"type": "array", "items": {"type": "string"}, "description": "依赖的其他步骤ID列表（哪些步骤完成后才能开始此步骤）。无依赖则为空数组"},
                                "estimated_minutes": {"type": "integer", "description": "预估执行时间（分钟）"},
                                "risk": {"type": "string", "enum": ["low", "medium", "high"], "description": "风险等级：low=低风险简单修改，medium=中等风险需要注意，high=高风险涉及核心逻辑"},
                            },
                            "required": ["id", "title", "detail"],
                        },
                    },
                },
                "required": ["summary", "steps"],
            },
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "MultiEdit",
            "description": "对同一个文件执行多组替换。当你需要在同一文件中替换多处文本时，用这个工具比多次调用 Edit 更高效。默认 atomic=true：任何一处没匹配上就整批不写入，避免文件被改成半成品；若你明确接受部分成功（例如多处互不相关的独立改动），可传 atomic=false。",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件路径（相对项目目录）"},
                    "edits": {
                        "type": "array",
                        "description": "替换列表",
                        "items": {
                            "type": "object",
                            "properties": {
                                "old_string": {"type": "string", "description": "要被替换的原文（需在该文件中唯一）"},
                                "new_string": {"type": "string", "description": "替换后的新文本"},
                            },
                            "required": ["old_string", "new_string"],
                        },
                    },
                    "atomic": {"type": "boolean", "description": "是否要求全部成功才写入，默认 true。false 表示允许部分成功。", "default": True},
                },
                "required": ["path", "edits"],
            },
        },
        "category": "write",
    },
    {
        "type": "function",
        "function": {
            "name": "SearchCodebase",
            "description": "语义搜索整个代码库。基于 TF-IDF 倒排索引，按相关性排序返回匹配的代码片段。适合查找函数定义、理解模块间关系、定位实现逻辑。比 Grep 更智能——理解代码语义而非仅匹配字符串。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索查询（自然语言描述，如 'user authentication login' 或 '文件读取错误处理'）"},
                    "top_k": {"type": "integer", "description": "返回结果数量，默认 10", "default": 10},
                },
                "required": ["query"],
            },
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "GitStatus",
            "description": "查看当前项目的 Git 状态：分支名、已暂存/未暂存/未跟踪文件列表。用于了解项目当前变更情况。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "GitDiff",
            "description": "查看 Git 差异：未暂存的变更（unstaged）或已暂存的变更（staged）。返回 unified diff 格式的变更内容。",
            "parameters": {
                "type": "object",
                "properties": {
                    "staged": {"type": "boolean", "description": "true=查看已暂存的差异, false=查看未暂存的差异（默认）", "default": False},
                    "file": {"type": "string", "description": "可选：只查看指定文件的差异"},
                },
                "required": [],
            },
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "GitLog",
            "description": "查看 Git 提交历史。返回最近 N 条提交的哈希、作者、日期和消息。",
            "parameters": {
                "type": "object",
                "properties": {
                    "count": {"type": "integer", "description": "返回的提交数量，默认 10", "default": 10},
                },
                "required": [],
            },
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "GitCommit",
            "description": "提交当前已暂存的变更到 Git。如果 message 设为空或 'auto'，将自动根据 diff 生成符合 Conventional Commits 规范的提交消息。",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "提交消息。设为空字符串或 'auto' 则自动生成。"},
                },
                "required": [],
            },
        },
        "category": "write",
    },
    {
        "type": "function",
        "function": {
            "name": "RunTests",
            "description": "运行项目的测试套件。可运行全部测试或指定文件。测试失败时会返回详细错误信息，方便你修复后重跑。项目测试命令可在项目设置中配置，或通过 test_cmd 参数临时指定。",
            "parameters": {
                "type": "object",
                "properties": {
                    "test_cmd": {"type": "string", "description": "可选：自定义测试命令。如不指定则使用项目配置中的默认测试命令。"},
                    "timeout": {"type": "integer", "description": "超时秒数，默认 120", "default": 120},
                    "pattern": {"type": "string", "description": "可选：只运行匹配的测试（如特定文件名或测试名），具体用法取决于测试框架"},
                },
                "required": [],
            },
        },
        "category": "exec",
    },
    {
        "type": "function",
        "function": {
            "name": "SubAgent",
            "description": ("委派一个子 Agent 独立完成一个子任务。子 Agent 有自己独立的上下文窗口，"
                            "它跑几十轮探索都不会污染你的上下文 —— 只会把最终结论返回给你。\n"
                            "**特别适合丢给它做的活**：\n"
                            "  · 高噪声操作：跑测试、读大日志、批量 grep（输出很长但对结论没用的）\n"
                            "  · 独立可并行的子任务：多个模块同时改、多处同时查\n"
                            "  · 需要换个视角的活：让 reviewer 审查、让 explore 摸陌生代码\n"
                            "指定 agent 角色可以让它按该角色的做法工作（见下方角色清单）；"
                            "不指定则为通用角色。互不依赖的多个子任务请在同一轮里一起委派。"),
            "parameters": {
                "type": "object",
                "properties": {
                    "task": {"type": "string", "description": "子任务的详细描述：要做什么、目标是什么、输入输出要求。子 Agent **看不到**你的对话历史，缺的背景必须写在这里"},
                    "agent": {"type": "string", "description": "角色名（可选）。指定后子 Agent 会按该角色的做法与输出格式工作，工具范围也随之收窄。留空=通用角色"},
                    "focus_files": {"type": "array", "items": {"type": "string"}, "description": "建议子 Agent 重点关注的文件路径列表（可选），会预先注入上下文"},
                    "mode": {"type": "string", "enum": ["standard", "fast", "deep"], "description": "子 Agent 模式：fast=快速简洁（减少轮次，适合简单任务），standard=标准平衡，deep=深度彻底（适合复杂任务）", "default": "standard"},
                    "extra_context": {"type": "string", "description": "额外的上下文信息，如相关代码、设计约束、接口约定等（可选）"},
                },
                "required": ["task"],
            },
        },
        "category": "exec",
    },
    {
        "type": "function",
        "function": {
            "name": "CodeReview",
            "description": "对指定文件或当前变更进行代码审查，检查潜在 bug、安全问题、性能问题、代码风格和可维护性。返回结构化的审查报告。当用户要求审查代码、code review、检查问题时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": ["diff", "file", "all"], "description": "审查范围：diff=未提交的变更，file=指定文件，all=整个项目（不推荐，大项目太慢）", "default": "diff"},
                    "file": {"type": "string", "description": "当 scope=file 时，指定要审查的文件路径（相对项目目录）"},
                    "depth": {"type": "string", "enum": ["quick", "standard", "deep"], "description": "审查深度：quick=快速检查明显问题，standard=标准审查，deep=深度详细审查", "default": "standard"},
                },
                "required": [],
            },
        },
        "category": "read",
    },
    {
        "type": "function",
        "function": {
            "name": "DeleteFile",
            "description": "删除文件或文件夹。支持批量删除多个路径。删除操作不可恢复，请谨慎使用。路径可以是相对项目目录的路径，也可以是绝对路径（需在白名单内）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要删除的文件或目录路径列表（相对项目目录或绝对路径）"
                    },
                    "recursive": {"type": "boolean", "description": "是否递归删除目录（默认 true）", "default": True},
                },
                "required": ["paths"],
            },
        },
        "category": "write",
    },
    {
        "type": "function",
        "function": {
            "name": "Skill",
            "description": (
                "加载某个技能的完整操作说明（SKILL.md 正文）并按其步骤执行。"
                "当任务与「可用技能」清单里某个技能的描述相符时，先调用本工具加载它，再动手——"
                "清单里只有技能的 id/描述，正文必须加载后才可见。"
                "不带 name 调用会列出所有可用技能。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "要加载的技能 id（如 disk-space-doctor）"},
                },
                "required": [],
            },
        },
        "category": "read",
    },
]

TOOL_SCHEMAS = [{"type": t["type"], "function": t["function"]} for t in TOOLS]

def get_all_tool_schemas(project_dir, config=None):
    """Get all available tool schemas: built-in + MCP servers.

    Returns a list of tool schema dicts in OpenAI function format.
    MCP tool names are prefixed with 'mcp__<server>__<tool>'.
    """
    from .registry import (
        TOOLS,
        filter_tools_for_local_model,
        is_lightweight_model,

    )
    tools = list(TOOLS)  # copy built-in tools

    # Add MCP tools if configured
    try:
        from ..mcp_client import get_mcp_manager
        mcp_mgr = get_mcp_manager(project_dir)
        mcp_tools = mcp_mgr.get_all_tools()
        tools.extend(mcp_tools)
    except Exception:
        pass  # MCP failures should never break the agent

    # Lightweight model optimization: reduce tool count for small / free models
    if is_lightweight_model(config):
        tools = filter_tools_for_local_model(tools)

    return tools

LOCAL_MODEL_KEYWORDS = [
    "localhost", "127.0.0.1", "ollama", "llama.cpp", "local",
    "qwen2.5-coder", "qwen3:", "deepseek-r1", "mistral",
]

# Free / lightweight cloud models that also benefit from reduced tool count
LIGHTWEIGHT_MODEL_KEYWORDS = [
    "glm-4-flash", "glm-4.5-flash", "glm-4.7-flash",
    "qwen-turbo", "qwen-plus",
    "deepseek-chat-lite",
]

def is_local_model(config=None):
    """Detect if the current provider is a local model (Ollama, etc.).

    Checks base_url for localhost/127.0.0.1 or model name for known local models.
    """
    from .registry import (
        LOCAL_MODEL_KEYWORDS,

    )
    if not config:
        return False
    main = config.get("main") or {}
    base_url = (main.get("base_url") or "").lower()
    model = (main.get("model") or "").lower()

    if "localhost" in base_url or "127.0.0.1" in base_url:
        return True

    for kw in LOCAL_MODEL_KEYWORDS:
        if kw in model:
            return True

    return False

def is_lightweight_model(config=None):
    """Detect if the current model is a lightweight/free tier model that
    benefits from reduced tool count and simplified prompts.

    This includes both local models and free-tier cloud models.
    """
    from .registry import (
        LIGHTWEIGHT_MODEL_KEYWORDS,
        is_local_model,

    )
    if not config:
        return False
    if is_local_model(config):
        return True
    main = config.get("main") or {}
    model = (main.get("model") or "").lower()
    for kw in LIGHTWEIGHT_MODEL_KEYWORDS:
        if kw in model:
            return True
    return False

# Core tools that even small local models can handle well
LOCAL_MODEL_CORE_TOOLS = {
    "Bash", "Read", "Edit", "Write", "Glob", "Grep",
    "SearchCodebase", "GitStatus", "GitDiff", "DeleteFile", "Skill",
}

def filter_tools_for_local_model(tools):
    """Filter tool list to only core tools for local models.

    Small local models (7B-8B) get overwhelmed by too many tool choices.
    Keep only the most essential tools to reduce decision fatigue.
    """
    from .registry import (
        LOCAL_MODEL_CORE_TOOLS,

    )
    filtered = []
    for t in tools:
        name = t.get("function", {}).get("name", "")
        if name in LOCAL_MODEL_CORE_TOOLS:
            filtered.append(t)
        # Keep MCP tools (user explicitly configured them)
        elif name.startswith("mcp__"):
            filtered.append(t)
    return filtered

def get_tool_category(name):
    """Get the category of a tool by name.

    Returns 'read', 'write', 'exec', or 'mcp'.
    Used for permission checks and auto-lint triggering.
    """
    # Check for MCP tools first
    from .registry import (
        TOOLS,

    )
    if name.startswith("mcp__"):
        return "mcp"

    # Check built-in tools
    for t in TOOLS:
        if t.get("function", {}).get("name") == name:
            return t.get("category", "read")

    return "read"  # default to safest category

TOOL_MAP = {t["function"]["name"]: t for t in TOOLS}

def risky_command(cmd):
    """Heuristic: does this shell command look destructive / require confirmation?"""
    low = cmd.lower()
    danger = ["rm -rf", "rm -r", "del /", "format", "mkfs", "shutdown",
              "reboot", "curl ", "wget ", "pip install", "npm install",
              "git push --force", "git reset --hard", "dd if="]
    return any(d in low for d in danger)

def execute(name, args, ctx):
    """Execute a tool. ctx = {project_dir, config, emit, abort_check, tool_id}. Returns (text_result, images)."""
    project_dir = ctx["project_dir"]
    args = args or {}
    abort_check = ctx.get("abort_check")
    emit = ctx.get("emit")
    tool_id = ctx.get("tool_id", "")
    if name == "Bash":
        cmd = args.get("command", "")
        timeout = args.get("timeout", 30)
        background = args.get("background", False)
        cwd_arg = args.get("cwd", "")
        # Resolve cwd if provided
        cwd = project_dir
        if cwd_arg:
            resolved, err = _resolve_or_error(cwd_arg, project_dir, "Bash")
            if err:
                return err, []
            cwd = resolved
        if background:
            # ★ 后台任务也要超时（2026-09-19 根治）：默认 600s，agent 可用
            #   `background_timeout` 形参显式调高/调低，传 0 表示不限时。
            bg_timeout = args.get("background_timeout", None)
            if bg_timeout is not None:
                try: bg_timeout = int(bg_timeout)
                except Exception: bg_timeout = None
            return _bash_background(cmd, project_dir, cwd=cwd, abort_check=abort_check, emit=emit, tool_id=tool_id, timeout=bg_timeout), []
        return _bash(cmd, project_dir, cwd=cwd, timeout=timeout, abort_check=abort_check, emit=emit, tool_id=tool_id), []
    if name == "Read":
        return _read(args.get("path", ""), project_dir, args.get("offset", 1), args.get("limit", 2000), abort_check), []
    if name == "Edit":
        return _edit(args.get("path", ""), project_dir, args.get("old_string", ""), args.get("new_string", ""), abort_check), []
    if name == "Write":
        return _write(args.get("path", ""), project_dir, args.get("content", ""), abort_check), []
    if name == "Glob":
        return _glob(args.get("pattern", ""), args.get("path"), project_dir), []
    if name == "Grep":
        return _grep(args.get("pattern", ""), args.get("glob"), args.get("path"), project_dir), []
    if name == "WebSearch":
        return _websearch(args.get("query", ""), ctx["config"]), []
    if name == "WebFetch":
        return _webfetch(args.get("url", ""), args.get("max_chars", 8000)), []
    if name == "ImageGen":
        return _image_gen(args.get("prompt", ""), args.get("size"), ctx["config"], ctx.get("emit"))
    if name == "Memory":
        # 只透传 _memory 自己认识的可选参数：整包 **args 会把 action/category/
        # text/active_context 再传一遍，直接 TypeError（"multiple values for argument"）
        extra = {k: args[k] for k in (
            "title", "decision", "rationale", "alternatives", "consequences",
            "decision_category", "status", "related_files", "supersedes", "limit",
        ) if k in args}
        return _memory(args.get("action", "read"), args.get("category", ""),
                       args.get("text", ""), args.get("active_context", ""),
                       project_dir, **extra), []
    if name == "TodoWrite":
        # ★ ctx 必须透传：子 Agent 靠 ctx['subagent'] + ctx['todo_scope'] 用
        #   自己的任务板，否则会把主 Agent 的列表整个冲掉
        return _todo_write(args.get("todos", []), ctx.get("emit"), ctx), []
    if name == "TaskUpdate":
        return _task_update(args.get("task_id", ""), args.get("status", ""),
                            ctx.get("emit"), ctx), []
    if name == "Plan":
        return _plan(args.get("summary", ""), args.get("steps", []), ctx.get("emit"), ctx.get("abort_check"), ctx.get("plan_callback")), []
    if name == "MultiEdit":
        return _multi_edit(args.get("path", ""), project_dir, args.get("edits", []),
                           atomic=args.get("atomic", True), abort_check=abort_check), []
    if name == "SearchCodebase":
        return _search_codebase(args.get("query", ""), args.get("top_k", 10), project_dir,
                               ctx.get("emit"), ctx.get("config")), []
    if name == "GitStatus":
        return _git_status(project_dir), []
    if name == "GitDiff":
        return _git_diff(project_dir, args.get("staged", False), args.get("file", "")), []
    if name == "GitLog":
        return _git_log(project_dir, args.get("count", 10)), []
    if name == "GitCommit":
        return _git_commit(project_dir, args.get("message", "auto"), ctx.get("config"), ctx.get("emit")), []
    if name == "CodeReview":
        return _code_review(project_dir, args.get("scope", "diff"), args.get("file", ""),
                           args.get("depth", "standard"), ctx.get("config"), ctx.get("emit")), []
    if name == "DeleteFile":
        return _delete_file(args.get("paths", []), project_dir, args.get("recursive", True), abort_check), []
    if name == "RunTests":
        return _run_tests(project_dir, args.get("test_cmd", ""), args.get("timeout", 120),
                          args.get("pattern", ""), ctx.get("config"), ctx.get("emit")), []
    if name == "SubAgent":
        return _subagent(
            project_dir,
            task=args.get("task", ""),
            focus_files=args.get("focus_files", []),
            mode=args.get("mode", "standard"),
            extra_context=args.get("extra_context", ""),
            agent=args.get("agent", "") or "",
            config=ctx.get("config"),
            emit=ctx.get("emit"),
            abort_check=ctx.get("abort_check"),
        ), []

    if name == "Skill":
        return _skill(args.get("name", ""), project_dir), []

    # MCP tool dispatch
    if name.startswith("mcp__"):
        parts = name.split("__", 2)
        if len(parts) == 3:
            _, server_name, tool_name = parts
            try:
                from ..mcp_client import get_mcp_manager
                mcp_mgr = get_mcp_manager(project_dir)
                result = mcp_mgr.call_tool(server_name, tool_name, args)
                return f"[MCP:{server_name}/{tool_name}]\n{result}", []
            except Exception as e:
                return f"[MCP Error] {type(e).__name__}: {e}", []

    return f"[unknown tool: {name}]", []

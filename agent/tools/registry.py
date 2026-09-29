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
    sleep_wait_in_command,
    _sleep_wait_guard_message,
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
            "description": "运行 shell 命令（Windows=cmd.exe）：编译、测试、脚本、文件操作等。长任务用 background=true 后台跑。禁止 ping/sleep 等待。",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "要执行的命令"},
                    "timeout": {"type": "integer", "description": "超时秒数，默认30", "default": 30},
                    "background": {"type": "boolean", "description": "后台运行（启动服务/长任务）", "default": False},
                    "cwd": {"type": "string", "description": "工作目录，默认项目目录"}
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
            "description": ("读取项目中的文件内容。可指定行范围。"
                            "读大文件时请先用 Grep 定位关键词再用 offset/limit 精读那一段，"
                            "比整份读取省 token。"),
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
            "description": ("在项目文件中按正则搜索内容，返回匹配的文件与行号。"
                            "定位到行号后用 Read 带 offset/limit 精读，"
                            "是阅读大文件最省 token 的方式。"),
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
            "description": ("保存/读取项目知识，记录结构化决策。\n"
                            "action: save(存) / read(读) / decide(记决策) / list_decisions(查决策) / update_active(更新活跃上下文)。\n"
                            "多方案选择/用户拍板的事用 decide 记：title + decision + rationale + alternatives。"),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["save", "read", "update_active", "decide", "list_decisions"]},
                    "category": {"type": "string", "enum": ["tech_stack", "conventions", "error_lessons", "project_facts", "user_preferences"], "description": "记忆类别（save用）"},
                    "text": {"type": "string", "description": "内容（save必填）"},
                    "active_context": {"type": "string", "description": "活跃上下文（update_active用）"},
                    "title": {"type": "string", "description": "决策标题（decide必填）"},
                    "decision": {"type": "string", "description": "决策结论（decide必填）"},
                    "rationale": {"type": "string", "description": "为什么这么定（decide必填）"},
                    "alternatives": {"type": "string", "description": "未选方案及原因（decide）"},
                    "consequences": {"type": "string", "description": "代价/影响（decide）"},
                    "decision_category": {"type": "string", "enum": ["architecture", "data", "deps", "api", "process", "security", "perf", "other"], "description": "决策类别"},
                    "status": {"type": "string", "enum": ["accepted", "superseded", "rejected"], "description": "状态，默认accepted"},
                    "related_files": {"type": "array", "items": {"type": "string"}, "description": "相关文件"},
                    "supersedes": {"type": "string", "description": "取代的旧决策编号"},
                    "limit": {"type": "integer", "description": "list_decisions返回条数，默认全部"},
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
            "description": "创建/更新任务列表，跟踪多步骤进度。depends_on 声明依赖，工具回告哪些任务已解除阻塞。无依赖的任务请并行下发。",
            "parameters": {
                "type": "object",
                "properties": {
                    "todos": {
                        "type": "array",
                        "description": "任务列表",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "description": "任务ID"},
                                "content": {"type": "string", "description": "任务描述（必填，写这一条要做什么）"},
                                "title": {"type": "string", "description": "任务描述的别名；content 为空时会用它兜底，但请优先用 content"},
                                "status": {"type": "string", "enum": ["pending", "in_progress", "completed"], "description": "状态"},
                                "priority": {"type": "string", "enum": ["high", "medium", "low"], "description": "优先级"},
                                "depends_on": {"type": "array", "items": {"type": "string"}, "description": "依赖的任务ID列表"}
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
            "description": "更新单个任务状态。比 TodoWrite 轻量，传 task_id 和新状态即可。调用后回告解除阻塞的任务。",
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
            "description": "提交实施计划供用户审批。复杂需求（多文件/架构/新功能）先提交计划，审批后再执行。",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "description": "计划摘要"},
                    "steps": {
                        "type": "array",
                        "description": "实施步骤",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "description": "步骤ID"},
                                "title": {"type": "string", "description": "步骤标题"},
                                "detail": {"type": "string", "description": "做什么、改哪些文件、预期效果"},
                                "files": {"type": "array", "items": {"type": "string"}, "description": "涉及的文件"},
                                "depends_on": {"type": "array", "items": {"type": "string"}, "description": "依赖的步骤ID"},
                                "estimated_minutes": {"type": "integer", "description": "预估时间（分钟）"},
                                "risk": {"type": "string", "enum": ["low", "medium", "high"], "description": "风险等级"},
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
            "description": "对同一文件执行多组替换，比多次调 Edit 更高效。默认 atomic=true：任一处没匹配上就整批不写入，避免文件被改成半成品；明确接受部分成功时可传 atomic=false。",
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
                    "atomic": {"type": "boolean", "description": "true=全部成功才写入（默认）；false=允许部分成功", "default": True},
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
            "description": "语义搜索整个代码库，按相关性返回代码片段（BM25 倒排索引）。适合定位函数定义、理解模块关系、找实现逻辑 —— 比 Grep 更懂语义而非只匹配字符串。",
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
            "description": "运行项目测试套件（全部或指定文件）。失败时返回详细错误信息，方便修复后重跑。测试命令取项目配置，也可用 test_cmd 临时指定。",
            "parameters": {
                "type": "object",
                "properties": {
                    "test_cmd": {"type": "string", "description": "自定义测试命令。不指定则用项目配置里的默认命令"},
                    "timeout": {"type": "integer", "description": "超时秒数，默认 120", "default": 120},
                    "pattern": {"type": "string", "description": "只运行匹配的测试（文件名或测试名），用法取决于测试框架"},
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
            "description": ("委派子 Agent 独立完成子任务。子 Agent 有独立上下文，不污染主上下文。\n"
                            "适合：跑测试/读大日志/批量搜索等高噪声操作，或并行子任务。\n"
                            "agent 指定角色，留空=通用。互不依赖的子任务请同轮一起委派。"),
            "parameters": {
                "type": "object",
                "properties": {
                    "task": {"type": "string", "description": "子任务详细描述（子Agent看不到主对话历史，背景写在这里）"},
                    "agent": {"type": "string", "description": "角色名，留空=通用"},
                    "focus_files": {"type": "array", "items": {"type": "string"}, "description": "重点关注的文件路径"},
                    "mode": {"type": "string", "enum": ["standard", "fast", "deep"], "description": "fast=快，standard=平衡，deep=深", "default": "standard"},
                    "extra_context": {"type": "string", "description": "额外上下文：代码/约束/约定等"},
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
            "description": "对指定文件或当前变更做代码审查，检查 bug、安全、性能、风格与可维护性，返回结构化报告。用户要求 code review / 审查代码 / 检查问题时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": ["diff", "file", "all"], "description": "diff=未提交的变更，file=指定文件，all=整个项目（大项目太慢，不推荐）", "default": "diff"},
                    "file": {"type": "string", "description": "scope=file 时要审查的文件路径（相对项目目录）"},
                    "depth": {"type": "string", "enum": ["quick", "standard", "deep"], "description": "quick=只查明显问题，standard=标准，deep=详细", "default": "standard"},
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
            "description": "删除文件或文件夹，支持批量。不可恢复，谨慎使用。路径可为相对项目目录或绝对路径（需在白名单内）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要删除的文件/目录路径列表"
                    },
                    "recursive": {"type": "boolean", "description": "递归删除目录，默认 true", "default": True},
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
                "任务与「可用技能」清单里某个技能描述相符时，先调用本工具加载它再动手 —— "
                "清单里只有 id/描述，正文加载后才可见。不带 name 调用会列出所有可用技能。"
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

# ★ 2026-09-26 省 token 优化 P1：工具懒加载（Lazy Tool Loading）。
#   24 个工具的完整 schema 约 4700 tokens，每轮都发，但大部分会话只用到 3-5 个。
#   策略：core 级工具始终加载（最常用的 8 个，~1800 tokens），standard 级
#   工具按需通过 LoadTool 元工具加载。预期省 ~2900 tokens/轮（~60%）。
#
#   设计要点：
#   - 闸门（unknown_tool）用完整 TOOLS 注册表判定，不因懒加载误拦
#   - LoadTool 是元工具，本身始终在 core 里
#   - 加载过的工具保留在 active 列表里，不用反复加载
#   - 系统提示词里列出所有工具名 + 一句话描述，模型知道有啥可加载
CORE_TOOL_NAMES = {
    "Bash", "Read", "Edit", "Write", "Glob", "Grep",
    "SearchCodebase", "Memory", "LoadTool",
}

# LoadTool 元工具定义（插入到 TOOLS 最前面，确保在 core 列表里）
_LOAD_TOOL_DEF = {
    "type": "function",
    "function": {
        "name": "LoadTool",
        "description": ("加载一个按需工具的完整定义。核心工具已默认加载，"
                        "其他工具需要时用此命令加载。加载后在本会话内始终可用。\n"
                        "可用工具清单见系统提示词末尾的「按需工具索引」。"),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "工具名，如 TodoWrite / Plan / SubAgent / GitStatus"},
            },
            "required": ["name"],
        },
    },
    "category": "read",
    "handler": None,  # 特殊处理：不在 execute_tools_parallel 里执行
}

def _install_load_tool():
    """把 LoadTool 元工具插入 TOOLS 列表开头。"""
    # 检查是否已经加过（防止重复调用）
    for t in TOOLS:
        if t["function"]["name"] == "LoadTool":
            return
    TOOLS.insert(0, _LOAD_TOOL_DEF)
    # 同步更新 TOOL_SCHEMAS
    TOOL_SCHEMAS.insert(0, {"type": _LOAD_TOOL_DEF["type"],
                             "function": _LOAD_TOOL_DEF["function"]})

_install_load_tool()


def get_core_tool_schemas(project_dir, config=None):
    """获取核心工具 schemas（始终加载的高频工具）。"""
    all_tools = get_all_tool_schemas(project_dir, config)
    core = []
    for t in all_tools:
        fn = t.get("function", {})
        name = fn.get("name", "")
        if name in CORE_TOOL_NAMES:
            core.append(t)
    return core


def get_tool_schema_by_name(name, project_dir=None, config=None):
    """按名字获取单个工具的完整 schema。找不到返回 None。"""
    all_tools = get_all_tool_schemas(project_dir, config) if project_dir else TOOL_SCHEMAS
    for t in all_tools:
        fn = t.get("function", {})
        if fn.get("name") == name:
            return t
    return None


def list_deferred_tools(project_dir=None, config=None):
    """列出所有按需工具的名字和一句话描述（用于系统提示词索引）。"""
    all_tools = get_all_tool_schemas(project_dir, config) if project_dir else TOOL_SCHEMAS
    items = []
    for t in all_tools:
        fn = t.get("function", {})
        name = fn.get("name", "")
        if name and name not in CORE_TOOL_NAMES:
            desc = fn.get("description", "")
            # 取第一句话
            brief = desc.split("\n")[0].split("。")[0].split("；")[0]
            if len(brief) > 60:
                brief = brief[:57] + "..."
            items.append((name, brief))
    return items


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


def _read_max_chars_from_ctx(ctx):
    """取出"单次 Read 最多塞进上下文多少字符"的上限。

    ★ 为什么做成函数而不是就地写常量（2026-09-23）：
      loop.py 已按预算把单条工具输出上限算成 tool_out_max（预算/20，封顶 30000），
      但 Read 内部过去硬编码 12000 —— 两处口径打架，谁小谁说了算，于是
      "把单条上限调大"这个配置对 Read 完全无效（实测：Server.py 读到 12000 就被砍）。
      这里统一从 ctx 的 agent_cfg 取同一个键，Read 的 cap 与全局上限保持一致。

      ctx 里拿不到（子 Agent / 测试直调）时退回 30000，与 loop.py 的上限同值。
    """
    try:
        cfg = (ctx or {}).get("agent_cfg") or {}
        v = int(cfg.get("tool_output_max_chars", 0) or 0)
        if v > 0:
            return v
    except Exception:
        pass
    return 30000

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
    """Heuristic: does this shell command look destructive / require confirmation?

    ═══ 2026-09-23 加固：同一套「近似绕过」问题 ═══

    旧实现是一串**子串包含**判断：`any(d in low for d in danger)`，其中
    danger 里写着 `"rm -rf"`、`"git reset --hard"`、`"pip install"` 等。
    子串匹配对**空白/标志顺序**毫无容忍 —— 实测 8 种写法全部漏判：

        `rm  -rf /x`（两个空格）   `rm -fr /x`（标志顺序）
        `rm -f -r /x`（分开写）    `rm --recursive --force /x`（长标志）
        `rm\\t-rf /x`（Tab 分隔）     `git reset  --hard`
        `git push  --force`        `pip  install x`

    这些**都是会被用户（或模型）真实写出来的形态**，不是构造出来的怪输入。
    而 `risky_command` 决定要不要弹窗确认，漏判 = 危险命令不弹窗。

    修法沿用本项目范式：**先归一化（折叠空白、统一大小写），再用
    正则/token 判模式**，而不是拿固定子串去 `in`。
    """
    low = re.sub(r"\s+", " ", str(cmd or "")).strip().lower()
    if not low:
        return False
    # 旧的"完全一致写法"名单保留为快速路径（成本低、语义直白）
    if any(d in low for d in _RISKY_SUBSTRINGS):
        return True
    # ★ 形态归一后的模式判据：容忍空白数、标志顺序、长短标志、Tab
    #   注意：**只把"递归"当风险**，`rm -f a.log`（非递归强制删单个文件）不算 ——
    #   它很常见且可逆性由 checkpoint 兜底，误判会让正常清理步骤每次都弹窗。
    if re.search(r"(^|[;&|(\s])rm\s+(?:-{1,2}[a-z-]+\s+)*"
                 r"(?:-{1,2}[a-z-]*r[a-z-]*|--recursive)", low):
        return True
    if re.search(r"(^|[;&|(\s])(del|rd|rmdir)\s+/[a-z]", low):
        return True
    if re.search(r"(^|[;&|(\s])(format|mkfs|shutdown|reboot|diskpart)\b", low):
        return True
    if re.search(r"(^|[;&|(\s])(curl|wget)\s", low):
        return True
    if re.search(r"(^|[;&|(\s])(pip|npm|yarn|pnpm)\s+(install|i|add)\b", low):
        return True
    if re.search(r"git\s+reset\s+(--hard|-{1,2}[a-z-]*hard)", low):
        return True
    if re.search(r"git\s+push\s+(--force|-f\b|--force-with-lease)", low):
        return True
    if re.search(r"\bdd\s+if=", low):
        return True
    return False


# 旧的子串名单（保留：低成本快速路径，且已被大量测试覆盖其语义）。
_RISKY_SUBSTRINGS = [
    "rm -rf", "rm -r", "del /", "format", "mkfs", "shutdown",
    "reboot", "curl ", "wget ", "pip install", "npm install",
    "git push --force", "git reset --hard", "dd if=",
]

def execute(name, args, ctx):
    """Execute a tool. ctx = {project_dir, config, emit, abort_check, tool_id}. Returns (text_result, images)."""
    project_dir = ctx["project_dir"]
    args = args or {}
    abort_check = ctx.get("abort_check")
    emit = ctx.get("emit")
    tool_id = ctx.get("tool_id", "")
    if name == "Bash":
        cmd = args.get("command", "")
        # ★ 睡眠式等待闸（2026-09-25 根治）：`ping -n 200` 当 sleep 会让界面静止
        #   数分钟且白烧一轮。放在 background 分支之前，两条执行路径都覆盖。
        #   拒绝而非执行：提示词会被忽略，闸不会；且回给模型两条正确做法。
        _sleep_sec = sleep_wait_in_command(cmd)
        if _sleep_sec:
            return _sleep_wait_guard_message(_sleep_sec, cmd), []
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
        return _read(args.get("path", ""), project_dir, args.get("offset", 1),
                     args.get("limit", 2000), abort_check,
                     read_max_chars=_read_max_chars_from_ctx(ctx)), []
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
            conv_id=ctx.get("conv_id", ""),
            turn_id=ctx.get("turn_id", ""),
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

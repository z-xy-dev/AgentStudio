"""Agent tools: schemas + executors.

Each tool returns a plain string (the tool_result content). The agent loop
emits intermediate SSE events; ImageGen additionally returns JSON describing
generated images so the loop can render them inline.
"""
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

from . import providers
from .ignore import load_ignore


def _tool_log(msg):
    """打印工具执行日志到 stderr。"""
    ts = time.strftime("%H:%M:%S", time.localtime())
    print(f"[tools {ts}] {msg}", file=sys.stderr, flush=True)


def _smart_decode(b):
    """Smart decode bytes to string.
    Tries UTF-8 first, then GBK (Windows Chinese), then latin-1 as fallback.
    Works correctly on all platforms, especially Windows where CMD defaults to GBK.
    """
    if not b:
        return ""
    if isinstance(b, str):
        return b
    for enc in ("utf-8", "gbk", "cp936", "big5", "latin-1"):
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("utf-8", errors="replace")


# ---- 本地预览地址识别 -----------------------------------------------------
# dev server（node / vite / next / express …）的启动输出常带 ANSI 彩色、光标控制
# 等转义序列；若直接贪婪匹配，转义字节会被一起吃进 URL，导致预览地址"乱码"。
# 正确做法：先剥 ANSI，再匹配，最后去掉查询串/片段与尾部杂标点。
_ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]"              # CSI：颜色、光标移动等
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"     # OSC：终端标题等
    r"|\x1b[@-Z\\-_]"                         # 其它两字节转义
)
_PREVIEW_URL_RE = re.compile(
    r"https?://(?:localhost|127\.0\.0\.1)(?::\d+)?(?:/[^\s\x22'<>\x60|^\\]*)?",
    re.IGNORECASE,
)


def _strip_ansi(text):
    """剥掉 ANSI 转义序列（彩色输出 / 光标控制等）。"""
    if not text:
        return ""
    return _ANSI_RE.sub("", text)


def _extract_preview_url(text):
    """从进程输出里提取本地预览地址。

    先剥 ANSI，再匹配 http(s)://localhost|127.0.0.1[:port][/path]，
    最后去掉查询串/片段与尾部杂标点（`).,;:'"` 等）。找不到返回 None。
    """
    clean = _strip_ansi(text)
    if not clean:
        return None
    m = _PREVIEW_URL_RE.search(clean)
    if not m:
        return None
    url = m.group(0).split("?", 1)[0].split("#", 1)[0]
    url = url.rstrip(").,;:'\"!]}>")
    url = url.rstrip("/")
    return url or None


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
            "description": "记忆或检索项目知识。action=save 时保存经验（类别：tech_stack/conventions/error_lessons/project_facts/user_preferences），action=read 读取完整记忆，action=update_active 更新当前活跃上下文。遇到重要的项目信息、错误解决方案、用户偏好时主动保存。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["save", "read", "update_active"], "description": "save=保存记忆, read=读取全部记忆, update_active=更新活跃上下文"},
                    "category": {"type": "string", "enum": ["tech_stack", "conventions", "error_lessons", "project_facts", "user_preferences"], "description": "记忆类别"},
                    "text": {"type": "string", "description": "要记住的内容（action=save 时必填）"},
                    "active_context": {"type": "string", "description": "当前活跃上下文（action=update_active 时必填）"},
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
            "description": "创建或更新任务列表，用于跟踪多步骤工作的进度。首次调用时传入完整的任务列表，后续调用更新各任务状态。前端会实时渲染任务面板。",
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
                                "priority": {"type": "string", "enum": ["high", "medium", "low"], "description": "优先级"}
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
            "description": "更新单个任务的状态（完成/进行中）。比 TodoWrite 更轻量，只需传 task_id 和新状态。每完成一个子步骤就应调用一次，让用户实时看到进度。",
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
            "description": "委派一个子 Agent 独立完成一个子任务。子 Agent 拥有完整的工具能力（读写文件、运行命令、搜索代码库等），完成后将结果返回给你。适合将大任务拆分为独立的子任务并行或串行执行，例如：写测试、修复某个模块的 bug、实现某个独立功能。",
            "parameters": {
                "type": "object",
                "properties": {
                    "task": {"type": "string", "description": "子任务的详细描述：要做什么、目标是什么、输入输出要求"},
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
    tools = list(TOOLS)  # copy built-in tools

    # Add MCP tools if configured
    try:
        from .mcp_client import get_mcp_manager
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


def _resolve(project_dir, path, require_allowed=True):
    """Resolve a path and check access permissions.

    - Absolute paths are used directly
    - Relative paths are joined with project_dir
    - Paths are validated against the access whitelist

    Returns the resolved absolute path, or None if access is denied.
    """
    from . import fs_access
    resolved, error = fs_access.resolve_path(path, project_dir, require_allowed=require_allowed)
    if error:
        return None, error
    return resolved, None


def _resolve_or_error(path, project_dir, tool_name="Tool"):
    """Helper: resolve path, return (full_path, error_msg_or_None)."""
    full, err = _resolve(project_dir, path)
    if err:
        return None, f"[{tool_name}] {err}"
    return full, None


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
            return _bash_background(cmd, project_dir, cwd=cwd, abort_check=abort_check, emit=emit, tool_id=tool_id), []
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
        return _memory(args.get("action", "read"), args.get("category", ""), args.get("text", ""), args.get("active_context", ""), project_dir), []
    if name == "TodoWrite":
        return _todo_write(args.get("todos", []), ctx.get("emit")), []
    if name == "TaskUpdate":
        return _task_update(args.get("task_id", ""), args.get("status", ""), ctx.get("emit")), []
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
                from .mcp_client import get_mcp_manager
                mcp_mgr = get_mcp_manager(project_dir)
                result = mcp_mgr.call_tool(server_name, tool_name, args)
                return f"[MCP:{server_name}/{tool_name}]\n{result}", []
            except Exception as e:
                return f"[MCP Error] {type(e).__name__}: {e}", []

    return f"[unknown tool: {name}]", []


def _skill(skill_id, project_dir):
    """Skill 工具：按需加载某个技能的 SKILL.md 正文（渐进式披露）。

    清单里模型只看得到技能的 id / name / description；正文要显式加载才可见，
    这样上下文不会被一堆用不上的技能说明占满。
    """
    from .context import load_available_skills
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
    from . import memory as mem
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


def _bash_background(command, project_dir, cwd=None, abort_check=None, emit=None, tool_id=""):
    """Start a long-running command in the background.

    Uses the BackgroundTaskManager for tracking. Output goes to a persistent
    log file under .agentstudio/tasks/ so it can be queried later.
    """
    task_id = f"bg-{uuid.uuid4().hex[:12]}"
    tasks_dir = os.path.join(project_dir, ".agentstudio", "tasks")
    os.makedirs(tasks_dir, exist_ok=True)
    log_path = os.path.join(tasks_dir, f"{task_id}.log")
    work_dir = cwd or project_dir

    try:
        if emit:
            emit({"type": "bash_output", "tool_id": tool_id,
                  "line": f"$ {command}  [后台运行 · task_id={task_id}]"})

        # Open log file for writing
        log_file = open(log_path, "w", encoding="utf-8", errors="replace")

        if os.name == 'nt':
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=work_dir,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                # CREATE_NO_WINDOW 阻止 Windows 为每个 cmd.exe /c 分配新控制台
                # （否则会弹出空白 cmd 窗口）；保留 NEW_PROCESS_GROUP 以便整套 kill。
                creationflags=(getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                               | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)),
            )
        else:
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=work_dir,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                preexec_fn=os.setsid if hasattr(os, 'setsid') else None,
            )

        # Register with the task manager
        bg_manager().register(task_id, proc, command, log_path, project_dir)

        # Wait a few seconds for startup output
        start = time.time()
        wait_secs = 6
        while time.time() - start < wait_secs:
            if abort_check and abort_check():
                break
            time.sleep(0.4)
            if proc.poll() is not None:
                break

        # Flush and read startup output
        try:
            log_file.flush()
        except Exception:
            pass

        out = ""
        try:
            with open(log_path, "rb") as f:
                raw = f.read()
            out = _smart_decode(raw).strip()
        except Exception:
            pass

        if out and emit:
            for line in out.split("\n")[:50]:
                if line.strip():
                    emit({"type": "bash_output", "tool_id": tool_id, "line": line.rstrip()})

        rc = proc.poll()
        if rc is not None:
            if emit:
                emit({"type": "bash_output", "tool_id": tool_id, "line": "", "is_end": True, "exit_code": rc})
            try: log_file.close()
            except Exception: pass
            if rc != 0:
                return f"[后台命令已退出，退出码 {rc} · task_id={task_id}]\n{out[:4000]}\n\n请分析上述错误输出，修复问题后重试。"
            return f"[后台命令已正常退出，退出码 {rc} · task_id={task_id}]\n{out[:2000]}"

        # Check for startup errors
        error_patterns = ["EADDRINUSE", "EPERM", "EACCES", "Cannot find module",
                          "Error:", "FATAL", "TypeError", "ReferenceError",
                          "command not found", "No such file", "Permission denied"]
        found_errors = [p for p in error_patterns if p.lower() in out.lower()]

        if found_errors:
            bg_manager().stop_task(task_id)
            try: log_file.close()
            except Exception: pass

            hints = []
            if "EADDRINUSE" in out or "already in use" in out.lower():
                hints.append("端口被占用：用 `netstat -ano | findstr :端口号` 查找占用进程，用 `taskkill /PID <PID> /F` 终止后重试")
            if "EPERM" in out or "EACCES" in out or "Permission denied" in out:
                hints.append("权限不足：文件可能被其他进程锁定，先 `taskkill /F /IM node.exe` 杀掉所有 Node 进程，删除锁文件后重试")
            if "Cannot find module" in out or "command not found" in out:
                hints.append("依赖缺失：运行 `npm install` 或 `pip install` 安装依赖后重试")

            hint_text = "\n".join(f"  - {h}" for h in hints) if hints else "请分析上述错误信息，找到根因并修复后重试。"
            return f"[后台命令检测到错误，进程已终止 · task_id={task_id}]\n{out[:4000]}\n\n检测到错误: {', '.join(found_errors)}\n建议修复方案:\n{hint_text}"

        # Process is running cleanly
        if emit:
            emit({"type": "bash_output", "tool_id": tool_id,
                  "line": f"[后台命令正在运行中 · task_id={task_id} · PID={proc.pid}]",
                  "is_end": True, "exit_code": None})
        # ★ 从启动输出里识别本地服务地址（dev server 都会打印 http://localhost:PORT），
        #   推给前端自动填进「🌐 预览」面板，打通"改完代码立刻看到页面"的闭环。
        #   用 _extract_preview_url 剥掉 ANSI 转义并去掉查询/片段，避免地址"乱码"。
        if emit:
            _pv_url = _extract_preview_url(out or "")
            if _pv_url:
                emit({"type": "preview_url", "url": _pv_url})
        return (f"[后台命令已启动 · task_id={task_id} · PID={proc.pid}]\n"
                f"运行 {wait_secs} 秒后未检测到错误。\n\n"
                f"启动输出：\n{out[:2000] if out else '（无输出）'}\n\n"
                f"可通过任务管理面板查看实时输出、停止任务。")

    except Exception as e:
        return f"[后台命令错误] {type(e).__name__}: {e}"


# ═══════════════════════════════════════════════════════════
# Background Task Manager — global registry for bg processes
# ═══════════════════════════════════════════════════════════

class BackgroundTaskManager:
    """Global registry of background tasks for tracking, querying, and stopping.

    Tasks are stored per-project_dir. Each task has:
      - id: unique task id
      - command: the shell command
      - proc: subprocess.Popen object (if still running)
      - log_path: path to the log file capturing stdout+stderr
      - status: running / exited / killed / error
      - exit_code: int or None
      - started_at: timestamp
      - ended_at: timestamp or None
      - pid: process id
    """
    _instance = None
    _lock = threading.Lock()

    def __init__(self):
        self.tasks = OrderedDict()  # task_id -> task_info
        self._watchers = {}  # task_id -> watcher thread

    @classmethod
    def get(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def register(self, task_id, proc, command, log_path, project_dir):
        """Register a newly started background task."""
        with self._lock:
            self.tasks[task_id] = {
                "id": task_id,
                "command": command,
                "proc": proc,
                "log_path": log_path,
                "status": "running",
                "exit_code": None,
                "started_at": time.time(),
                "ended_at": None,
                "pid": proc.pid,
                "project_dir": project_dir,
            }
        # Start a watcher thread to detect when the process exits
        self._start_watcher(task_id)

    def _start_watcher(self, task_id):
        def watch():
            task = self.tasks.get(task_id)
            if not task:
                return
            proc = task["proc"]
            try:
                rc = proc.wait()
                with self._lock:
                    t = self.tasks.get(task_id)
                    if t and t["status"] == "running":
                        t["status"] = "exited"
                        t["exit_code"] = rc
                        t["ended_at"] = time.time()
            except Exception:
                with self._lock:
                    t = self.tasks.get(task_id)
                    if t and t["status"] == "running":
                        t["status"] = "error"
                        t["ended_at"] = time.time()
            # Clean up watcher entry
            self._watchers.pop(task_id, None)

        t = threading.Thread(target=watch, daemon=True)
        self._watchers[task_id] = t
        t.start()

    def list_tasks(self, project_dir=None):
        """List all tasks, optionally filtered by project_dir."""
        with self._lock:
            result = []
            for tid, task in self.tasks.items():
                if project_dir and task.get("project_dir") != project_dir:
                    continue
                # Refresh status from proc if still running
                if task["status"] == "running" and task["proc"]:
                    rc = task["proc"].poll()
                    if rc is not None:
                        task["status"] = "exited"
                        task["exit_code"] = rc
                        task["ended_at"] = task.get("ended_at") or time.time()
                # Return a copy without the proc object
                info = {k: v for k, v in task.items() if k != "proc"}
                result.append(info)
            return list(reversed(result))  # newest first

    def get_task(self, task_id):
        """Get task info (without proc object)."""
        with self._lock:
            task = self.tasks.get(task_id)
            if not task:
                return None
            if task["status"] == "running" and task["proc"]:
                rc = task["proc"].poll()
                if rc is not None:
                    task["status"] = "exited"
                    task["exit_code"] = rc
                    task["ended_at"] = task.get("ended_at") or time.time()
            return {k: v for k, v in task.items() if k != "proc"}

    def get_output(self, task_id, tail_lines=200, offset=0):
        """Read task output from log file.

        Returns dict with lines and total count.
        """
        task = self.tasks.get(task_id)
        if not task:
            return None
        log_path = task["log_path"]
        if not os.path.isfile(log_path):
            return {"lines": [], "total": 0, "offset": 0}
        try:
            with open(log_path, "rb") as f:
                raw = f.read()
            text = _smart_decode(raw)
            lines = text.split("\n")
            total = len(lines)
            if offset > 0:
                lines = lines[offset:]
            if tail_lines and len(lines) > tail_lines:
                lines = lines[-tail_lines:]
            return {"lines": lines, "total": total, "offset": offset}
        except Exception as e:
            return {"error": str(e), "lines": [], "total": 0, "offset": 0}

    def stop_task(self, task_id):
        """Stop (kill) a running task. Returns True if stopped."""
        with self._lock:
            task = self.tasks.get(task_id)
            if not task:
                return False, "任务不存在"
            if task["status"] != "running":
                return False, f"任务已处于 {task['status']} 状态"
            proc = task["proc"]
            if not proc:
                return False, "无进程句柄"
        try:
            if os.name == "nt":
                # Windows: use taskkill to kill the process tree
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True, timeout=5,
                )
            else:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
            with self._lock:
                task["status"] = "killed"
                task["ended_at"] = time.time()
                if task["exit_code"] is None:
                    task["exit_code"] = -1
            return True, "已终止"
        except Exception as e:
            return False, str(e)

    def cleanup(self, task_id):
        """Remove a finished task from the registry and delete its log file."""
        with self._lock:
            task = self.tasks.pop(task_id, None)
        if task:
            try:
                if os.path.isfile(task["log_path"]):
                    os.unlink(task["log_path"])
            except Exception:
                pass
            return True
        return False


# Module-level singleton accessor
def bg_manager():
    return BackgroundTaskManager.get()


def _bash(command, project_dir, cwd=None, timeout=30, abort_check=None, emit=None, tool_id=""):
    """Execute shell command. Uses thread-based non-blocking output reading so that
    abort and timeout can be detected promptly even when the command produces no output."""
    if not command.strip():
        return "（空命令）"
    work_dir = cwd or project_dir
    _tool_log(f"Bash 开始执行: timeout={timeout}s, 目录={work_dir}, 命令={command[:100]}")
    try:
        # Windows: 使用更可靠的UTF-8编码方案
        is_windows = sys.platform.startswith("win")
        if is_windows:
            # 改进方案：对于简单的命令，尝试不使用 chcp 65001
            # 复杂的命令或需要读取文件时，才添加编码处理
            if "powershell" in command.lower():
                # PowerShell 命令：处理编码问题
                full_cmd = command
                # 避免在命令中直接使用 chcp 65001
                # 改为使用编码参数和环境变量
                if "Get-Content" in command or "type " in command or "cat " in command:
                    # 对于读取文件内容的命令，添加编码处理
                    full_cmd = re.sub(
                        r'Get-Content\s+(?!-Encoding)',
                        'Get-Content -Encoding UTF8 ',
                        command, flags=re.IGNORECASE)
            elif any(keyword in command.lower() for keyword in ["type ", "cat ", "findstr", "find ", "dir "]):
                # 对于可能涉及中文字符的cmd命令，使用chcp方案但要更小心
                full_cmd = f"chcp 65001 >nul 2>&1 && {command}"
            else:
                # 其他命令直接执行
                full_cmd = command
        else:
            full_cmd = command

        env = os.environ.copy()
        if is_windows:
            env["PYTHONIOENCODING"] = "utf-8"
        # 禁止 npx/npm 交互式提示安装包，避免卡死等待用户输入 y/n
        env["npm_config_yes"] = "true"
        env["CI"] = "true"

        proc = subprocess.Popen(
            full_cmd,
            shell=True,
            cwd=work_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=1,
            env=env,
            # Windows 下隐藏控制台窗口（无控制台父进程时 cmd.exe /c 会被分配新窗口）
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )

        # ── 修复：用线程+队列实现非阻塞输出读取 ──
        # proc.stdout.readline() 是阻塞的，若命令长时间无输出，
        # 超时和 abort 检测都会被卡住。改用后台线程把输出行写入队列，
        # 主线程循环检查队列+超时+abort，响应更及时。
        output_queue = queue.Queue()
        reader_done = threading.Event()

        def _reader_thread():
            """后台线程：持续读取子进程 stdout，逐行放入队列。"""
            try:
                while True:
                    raw = proc.stdout.readline()
                    if not raw:
                        break
                    output_queue.put(raw)
            except Exception:
                pass
            finally:
                reader_done.set()

        t = threading.Thread(target=_reader_thread, daemon=True)
        t.start()

        all_output = b""
        start = time.time()
        output_overflow = False

        while True:
            # 检查 abort（每次循环都检查，响应更及时）
            if abort_check and abort_check():
                try:
                    proc.terminate()
                    proc.kill()
                except Exception:
                    pass
                t.join(timeout=2)
                if emit:
                    emit({"type": "bash_output", "tool_id": tool_id, "line": "[命令已被停止]", "is_end": True, "exit_code": -1})
                return f"[命令已被停止]"

            # 检查超时
            elapsed = time.time() - start
            if elapsed > timeout:
                try:
                    proc.terminate()
                    proc.kill()
                except Exception:
                    pass
                t.join(timeout=2)
                captured = _smart_decode(all_output).strip()
                timeout_msg = f"[命令超时（>{timeout}s）被终止]"
                if captured:
                    timeout_msg += f"\n\n--- 超时前捕获的输出 ---\n{captured[:4000]}\n--- 输出结束 ---\n\n请分析上述输出中的错误信息，尝试修复问题后重试。常见原因：端口被占用(用 netstat -ano | findstr :端口号 查找并 taskkill)、依赖缺失、权限不足等。"
                if emit:
                    emit({"type": "bash_output", "tool_id": tool_id, "line": f"[命令超时（>{timeout}s）被终止]", "is_end": True, "exit_code": -2})
                return timeout_msg

            # 从队列中读取可用的输出行（短超时，避免阻塞太久）
            try:
                raw = output_queue.get(timeout=0.1)
            except queue.Empty:
                # 队列空：检查进程是否已结束
                if reader_done.is_set() and proc.poll() is not None:
                    break
                continue

            all_output += raw
            text_line = _smart_decode(raw).rstrip("\n\r")
            if text_line.strip():
                if emit:
                    emit({"type": "bash_output", "tool_id": tool_id, "line": text_line})

            # 输出超限：先终止进程再跳出，避免进程泄漏
            if len(all_output) > 16000:
                output_overflow = True
                try:
                    proc.terminate()
                    proc.kill()
                except Exception:
                    pass
                t.join(timeout=2)
                break

        # 进程结束后，排空队列中剩余的输出
        while not output_queue.empty():
            try:
                raw = output_queue.get_nowait()
                all_output += raw
            except queue.Empty:
                break

        # 确保进程已结束并读取退出码
        try:
            proc.wait(timeout=2)
        except Exception:
            pass
        exit_code = proc.returncode if proc.returncode is not None else -1

        if output_overflow:
            if emit:
                emit({"type": "bash_output", "tool_id": tool_id, "line": "[输出过长，已截断]", "is_end": True, "exit_code": exit_code})

        out = _smart_decode(all_output)
        if not out.strip():
            out = f"（命令执行完毕，退出码 {exit_code}，无输出）"
        if len(out) > 8000:
            out = out[:8000] + "\n... (输出过长，已截断)"
        _tool_log(f"Bash 执行完成: 退出码={exit_code}, 输出长度={len(out)}")
        return out
    except Exception as e:
        _tool_log(f"Bash 执行异常: {type(e).__name__}: {e}")
        return f"[Bash 错误] {type(e).__name__}: {e}"


def _read(path, project_dir, offset, limit, abort_check=None):
    full, err = _resolve_or_error(path, project_dir, "Read")
    if err:
        return err
    if not os.path.isfile(full):
        return f"[Read] 文件不存在: {path}"
    try:
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            # 检查文件大小，大文件逐行读取以便及时响应中止
            if abort_check:
                f.seek(0, 2)
                file_size = f.tell()
                f.seek(0)
                # 大文件读取前检查中止
                if file_size > 1024 * 1024:  # >1MB
                    if abort_check():
                        return "[Read] 操作已被中止"
                    # 逐行读取以便检查中止
                    lines = []
                    for line_num, line in enumerate(f):
                        lines.append(line)
                        if line_num % 100 == 0 and abort_check():
                            return f"[Read] 操作已被中止（已读取 {line_num+1} 行）"
                else:
                    lines = f.readlines()
            else:
                lines = f.readlines()
    except Exception as e:
        return f"[Read] 无法读取: {e}"
    total = len(lines)
    offset = max(1, int(offset or 1))
    limit = int(limit or 2000)
    chunk = lines[offset - 1: offset - 1 + limit]
    body = "".join(chunk)
    head = f"（文件 {path}，共 {total} 行，显示第 {offset}–{min(offset - 1 + limit, total)} 行）\n"
    if len(body) > 12000:
        body = body[:12000] + "\n... (内容过长已截断)"
    return head + body


# ══════════════════════════════════════════════════════════════════
# Edit 容错匹配
# ──────────────────────────────────────────────────────────────────
# 纯精确字符串替换的失败率很高：模型输出常见缩进/行尾空白/CRLF 差异，
# 或者干脆凭记忆复述原文导致个别字符不同。三级降级：
#   1) 精确匹配  2) 归一化匹配（行尾空白/制表符/换行符）  3) 行级模糊匹配
# 三级都失败时，回喂"最接近的位置 + 差异点 + 该怎么做"，而不是只说
# "未找到"——后者会让模型原样重试，白白烧掉一整轮上下文。
# ══════════════════════════════════════════════════════════════════

EDIT_FUZZY_THRESHOLD = 0.70  # 模糊匹配接受阈值


def _norm_for_edit(s):
    """归一化文本以便容错匹配。

    返回 (norm_text, offsets)，offsets[i] = norm_text[i] 对应的原始下标（末尾带哨兵）。
    处理：CRLF/CR → LF、制表符 → 空格、删除行尾空白。
    """
    out, offsets = [], []
    i, n = 0, len(s)
    at_line_start = True  # 行首缩进统一成一个空格（tab 与任意数量空格等价）
    while i < n:
        ch = s[i]
        if ch == "\r":
            out.append("\n")
            offsets.append(i)
            i += 2 if (i + 1 < n and s[i + 1] == "\n") else 1
            at_line_start = True
            continue
        if ch == "\n":
            out.append("\n")
            offsets.append(i)
            i += 1
            at_line_start = True
            continue
        if ch in " \t":
            j = i
            while j < n and s[j] in " \t":
                j += 1
            if j >= n or s[j] in "\r\n":
                i = j  # 行尾空白，丢弃
                continue
            if at_line_start:
                out.append(" ")
                offsets.append(i)
                i = j  # 整段缩进只记一个空格
            else:
                out.append(" ")
                offsets.append(i)
                i += 1
            continue
        out.append(ch)
        offsets.append(i)
        i += 1
        at_line_start = False
    offsets.append(n)
    return "".join(out), offsets


def _line_no(text, idx):
    """下标 → 行号（1 起）。"""
    return text.count("\n", 0, idx) + 1


def _fuzzy_candidates(content_lines, old_lines, limit=300):
    """挑出值得比较的窗口起点：先用首行/最长行快速筛选，避免 O(n×m) 全扫。"""
    n = len(old_lines)
    first = old_lines[0].strip()
    cands = []
    if first:
        cands = [i for i, ln in enumerate(content_lines) if ln.strip() == first]
    if not cands:
        key = max(old_lines, key=lambda x: len(x.strip())).strip()
        if key:
            cands = [i for i, ln in enumerate(content_lines) if key in ln]
    if not cands:
        cands = list(range(max(0, len(content_lines) - n + 1)))
    return cands[:limit]


def _locate_old_string(content, old):
    """在 content 中定位 old，带三级容错。

    返回 dict：
      status : 'ok' | 'multiple' | 'notfound'
      mode   : 'exact' | 'normalized' | 'fuzzy'   (仅 ok)
      start / end / matched                        (仅 ok)
      count / occurrences [(行号, 片段)]           (仅 multiple)
      best {'start_line','end_line','similarity','snippet'}  (仅 notfound)
    """
    # 1) 精确匹配
    idx = content.find(old)
    if idx >= 0:
        if content.find(old, idx + 1) < 0:
            return {"status": "ok", "mode": "exact", "start": idx,
                    "end": idx + len(old), "matched": old}
        occ, pos = [], idx
        while pos >= 0 and len(occ) < 5:
            occ.append((_line_no(content, pos), content[pos:pos + len(old)].split("\n")[0][:80]))
            pos = content.find(old, pos + 1)
        return {"status": "multiple", "count": content.count(old), "occurrences": occ}

    # 2) 归一化匹配（行尾空白 / 制表符 / CRLF）
    norm_content, offsets = _norm_for_edit(content)
    norm_old = _norm_for_edit(old)[0]
    if norm_old:
        nidx = norm_content.find(norm_old)
        if nidx >= 0:
            if norm_content.find(norm_old, nidx + 1) < 0:
                start, end = offsets[nidx], offsets[nidx + len(norm_old)]
                return {"status": "ok", "mode": "normalized", "start": start,
                        "end": end, "matched": content[start:end]}
            return {"status": "multiple", "count": norm_content.count(norm_old),
                    "occurrences": [(_line_no(content, offsets[nidx]),
                                     content[offsets[nidx]:offsets[nidx] + 80].split("\n")[0])]}

    # 3) 行级模糊匹配
    content_lines = content.split("\n")
    old_lines = old.replace("\r\n", "\n").split("\n")
    while old_lines and not old_lines[0].strip():
        old_lines.pop(0)
    while old_lines and not old_lines[-1].strip():
        old_lines.pop()
    if not old_lines:
        return {"status": "notfound", "best": None}

    n = len(old_lines)
    target = "\n".join(old_lines)
    scored = []
    for i in _fuzzy_candidates(content_lines, old_lines):
        window = "\n".join(content_lines[i:i + n])
        if not window.strip():
            continue
        scored.append((difflib.SequenceMatcher(None, window, target).ratio(), i))
    if not scored:
        return {"status": "notfound", "best": None}

    scored.sort(reverse=True)
    best_ratio, best_i = scored[0]
    snippet = "\n".join(content_lines[best_i:best_i + n])
    if best_ratio < EDIT_FUZZY_THRESHOLD:
        return {"status": "notfound", "best": {
            "start_line": best_i + 1, "end_line": best_i + n,
            "similarity": best_ratio, "snippet": snippet}}

    runner_ratio, runner_i = scored[1] if len(scored) > 1 else (0.0, -1)
    if runner_ratio >= EDIT_FUZZY_THRESHOLD and best_ratio - runner_ratio < 0.03:
        # 两处都高度相似 → 有歧义，宁可让模型补上下文也不要替它乱选
        return {"status": "multiple", "count": 2, "occurrences": [
            (best_i + 1, content_lines[best_i][:80]),
            (runner_i + 1, content_lines[runner_i][:80])]}

    start = len("\n".join(content_lines[:best_i])) + (1 if best_i > 0 else 0)
    return {"status": "ok", "mode": "fuzzy", "start": start,
            "end": start + len(snippet), "matched": snippet,
            "similarity": best_ratio}


def _edit_multiple_message(path, old, loc):
    """old_string 不唯一时的提示：给出位置，让模型补上下文。"""
    occ = loc.get("occurrences") or []
    pos = "、".join(f"第 {ln} 行" for ln, _ in occ[:5])
    extra = "（仅列出前 5 处）" if len(occ) >= 5 else ""
    return (f"[Edit] old_string 在 {path} 中出现 {loc.get('count', '多')} 次，无法确定改哪一处：{pos}{extra}\n"
            f"  请在 old_string 前后多带几行上下文让它唯一，或改用 MultiEdit 一次性改多处。")


def _edit_notfound_message(path, content, old, best):
    """未命中时的自纠提示：指出最接近的位置和差异，而不是干巴巴一句"未找到"。"""
    head = (f"[Edit] 未在 {path} 中找到 old_string。已尝试容错匹配"
            f"（忽略行尾空白/制表符/换行符差异、模糊匹配）仍未命中。\n")
    if not best:
        return head + "  该文件可能不含你描述的内容，请先用 Read 查看真实内容再改。"

    sim = f"{best['similarity'] * 100:.0f}%"
    snippet = best["snippet"]
    if len(snippet) > 800:
        snippet = snippet[:800] + "\n  ...(已截断)"
    quoted = "\n".join("  | " + l for l in snippet.split("\n")[:20])
    old_first = old.replace("\r\n", "\n").split("\n")[0]
    return (head
            + f"  最接近的位置：第 {best['start_line']}–{best['end_line']} 行（相似度 {sim}）\n"
            + "  文件里该处实际是：\n"
            + quoted + "\n"
            + f"  你给出的原文首行是：{old_first[:80]}\n"
            + f"  请重新 Read {path} 的第 {max(1, best['start_line'] - 3)}–{best['end_line'] + 3} 行，"
              "然后完全照抄文件里的原文（含缩进与空行）作为 old_string 再改一次；"
              "不要凭记忆复述原文。")


def _edit(path, project_dir, old, new, abort_check=None):
    full, err = _resolve_or_error(path, project_dir, "Edit")
    if err:
        return err
    if not os.path.isfile(full):
        return f"[Edit] 文件不存在: {path}"
    if old == new:
        return "[Edit] old_string 与 new_string 相同，未改动"
    
    # 检查中止信号
    if abort_check and abort_check():
        return "[Edit] 操作已被中止"
    
    try:
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    except Exception as e:
        return f"[Edit] 读取失败: {e}"
    
    # 再次检查中止信号
    if abort_check and abort_check():
        return "[Edit] 操作已被中止"
    
    loc = _locate_old_string(content, old)
    if loc["status"] == "multiple":
        return _edit_multiple_message(path, old, loc)
    if loc["status"] == "notfound":
        return _edit_notfound_message(path, content, old, loc.get("best"))

    start, end = loc["start"], loc["end"]
    matched = loc["matched"]
    mode = loc["mode"]

    # 计算起始行号和行数变化
    old_lines = matched.count("\n") + 1
    new_lines = new.count("\n") + 1
    start_line = _line_no(content, start)
    end_line_old = start_line + old_lines - 1
    end_line_new = start_line + new_lines - 1
    line_diff = new_lines - old_lines
    diff_str = f"+{line_diff}" if line_diff > 0 else str(line_diff)
    # 写入前检查中止信号
    if abort_check and abort_check():
        return "[Edit] 操作已被中止"
    
    content = content[:start] + new + content[end:]
    with open(full, "w", encoding="utf-8") as f:
        f.write(content)

    note = ""
    if mode == "normalized":
        note = "\n  ⚠️ 容错匹配：原文与文件存在行尾空白/制表符/换行符差异，已按文件实际内容定位"
    elif mode == "fuzzy":
        note = (f"\n  ⚠️ 容错匹配：原文与文件不完全一致（相似度 "
                f"{loc.get('similarity', 0) * 100:.0f}%），已按最接近位置替换，请确认结果符合预期")

    return (f"[Edit] 已在 {path} 完成替换{note}\n"
            f"  位置：第 {start_line} 行\n"
            f"  原内容：{old_lines} 行（第 {start_line}–{end_line_old} 行）\n"
            f"  新内容：{new_lines} 行（第 {start_line}–{end_line_new} 行）\n"
            f"  行数变化：{diff_str} 行\n"
            f"  影响 {old_lines}→{new_lines} 行")


def _write(path, project_dir, content, abort_check=None):
    full, err = _resolve_or_error(path, project_dir, "Write")
    if err:
        return err
    
    # 检查中止信号
    if abort_check and abort_check():
        return "[Write] 操作已被中止"
    try:
        os.makedirs(os.path.dirname(full), exist_ok=True)
        is_new = not os.path.isfile(full)

        old_lines = old_chars = 0
        enc = "utf-8"
        if not is_new:
            with open(full, "rb") as f:
                raw = f.read()
            old_chars = len(raw)
            old_lines = raw.count(b"\n") + (1 if raw else 0)
            # 原文件不是 UTF-8（多为 GBK）时按其原编码写回，避免整文件变乱码
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError:
                enc = "gbk"
            # 整文件清空不可逆：宁可拒绝，也不要让一次误调用抹掉内容
            if old_chars > 0 and not (content or "").strip():
                return (f"[Write] 拒绝执行：{path} 已存在且非空（{old_lines} 行），"
                        f"而新内容为空。整文件清空无法从 diff 里找回，"
                        f"请提供真实内容；若确实要删除请改用 DeleteFile。")

        with open(full, "w", encoding=enc) as f:
            f.write(content)
        lines = content.count("\n") + 1 if content else 0
        action = "创建" if is_new else "覆盖写入"
        msg = f"[Write] 已{action}文件: {path} ({lines} 行, {len(content)} 字符)"
        if not is_new:
            msg += f"\n  原文件: {old_lines} 行, {old_chars} 字符"
            # 模型用 Write 重写大文件时很容易只吐出一部分，这里显式告警
            if old_lines >= 30 and lines < old_lines * 0.4:
                msg += (f"\n  ⚠️ 内容大幅减少（{old_lines} → {lines} 行），"
                        f"请确认没有漏写；如有问题可用快照回滚。")
            if enc != "utf-8":
                msg += f"\n  ⚠️ 原文件非 UTF-8，已按 {enc} 编码写回，避免整文件乱码。"
        return msg
    except Exception as e:
        return f"[Write] 写入失败: {e}"


def _glob(pattern, subpath, project_dir):
    base = project_dir
    if subpath:
        base, err = _resolve_or_error(subpath, project_dir, "Glob")
        if err:
            return err
    # Check that pattern doesn't escape via .. etc.
    # Resolve the first match and verify it's allowed (we filter results)
    matches = []
    for m in globlib.glob(os.path.join(base, pattern), recursive=True):
        # Check each match against whitelist
        from . import fs_access
        allowed, _ = fs_access.is_path_allowed(m, project_dir)
        if not allowed:
            continue
        if os.path.isfile(m):
            try:
                rel = os.path.relpath(m, project_dir)
            except ValueError:
                rel = m  # On different drive, show full path
            matches.append(rel)
        if len(matches) >= 200:
            break
    if not matches:
        return f"（Glob '{pattern}' 无匹配）"
    return "\n".join(matches[:200])


def _grep(pattern, glob_filter, subpath, project_dir):
    try:
        rx = re.compile(pattern, re.IGNORECASE)
    except Exception as e:
        return f"[Grep] 正则错误: {e}"
    base = project_dir
    if subpath:
        base, err = _resolve_or_error(subpath, project_dir, "Grep")
        if err:
            return err
    is_ignored = load_ignore(project_dir)
    from . import fs_access
    results = []
    for root, dirs, files in os.walk(base):
        # Filter directories by whitelist
        allowed_dirs = []
        for d in dirs:
            dp = os.path.join(root, d)
            allowed, _ = fs_access.is_path_allowed(dp, project_dir)
            if allowed:
                allowed_dirs.append(d)
        dirs[:] = allowed_dirs
        for fn in files:
            fp = os.path.join(root, fn)
            # Check file is in allowed path
            allowed, _ = fs_access.is_path_allowed(fp, project_dir)
            if not allowed:
                continue
            try:
                rel = os.path.relpath(fp, project_dir)
            except ValueError:
                rel = fp
            if is_ignored(rel):
                continue
            if glob_filter and not fn.lower().endswith(glob_filter.lower().lstrip("*")):
                continue
            try:
                with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                    for i, line in enumerate(f, 1):
                        if rx.search(line):
                            results.append(f"{rel}:{i}: {line.rstrip()}")
                            if len(results) >= 100:
                                break
            except Exception:
                continue
            if len(results) >= 100:
                break
        if len(results) >= 100:
            break
    if not results:
        return f"（Grep '{pattern}' 无匹配）"
    return "\n".join(results[:100])


def _search_provider(cfg):
    """决定用哪个搜索后端。

    auto（默认）：配了 key 就走 Tavily（质量最好），否则走免 key 的 Bing RSS，
    保证开箱即用——参考 Cline / Roo Code / OpenClaw 等开源 agent 的做法
    （默认免 key，想提升质量再填 key）。
    """
    p = (cfg.get("provider") or "auto").strip().lower()
    if p in ("", "auto"):
        return "tavily" if (cfg.get("api_key") or "").strip() else "bing"
    return p


def _fmt_results(items):
    out = []
    for it in items:
        out.append("- %s\n  %s\n  %s" % (
            (it.get("title") or "").strip(),
            (it.get("url") or "").strip(),
            (it.get("content") or "").strip()[:400],
        ))
    return "\n".join(out) if out else "[WebSearch] 无结果"


def _parse_bing_rss(xml_text):
    """解析 Bing 的 RSS 输出（免 key 后端）。"""
    import re
    items = re.findall(r"<item>(.*?)</item>", xml_text, re.S)
    out = []
    for it in items:
        def g(tag):
            m = re.search(r"<%s>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</%s>" % (tag, tag), it, re.S)
            return (m.group(1) if m else "").strip()
        out.append({"title": g("title"), "url": g("link"), "content": g("description")})
    return out


def _parse_ddg_html(html):
    """解析 DuckDuckGo HTML 版结果（Bing 不可用时的兜底）。"""
    import re
    out = []
    for m in re.finditer(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', html, re.S):
        url = m.group(1)
        title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        if url and title:
            out.append({"title": title, "url": url, "content": ""})
    if out:
        return out
    # 退化匹配：任意 http(s) 链接 + 标题
    for m in re.finditer(r'<a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>', html, re.S):
        title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        if title and len(title) > 8:
            out.append({"title": title, "url": m.group(1), "content": ""})
    return out


def _search_tavily(query, key, n=5, timeout=30):
    import requests
    r = requests.post("https://api.tavily.com/search",
                      json={"api_key": key, "query": query, "max_results": n},
                      timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError("HTTP %s: %s" % (r.status_code, r.text[:200]))
    items = r.json().get("results", [])
    return [{"title": it.get("title", ""), "url": it.get("url", ""),
             "content": it.get("content", "")} for it in items]


def _search_brave(query, key, n=5, timeout=20):
    import requests
    r = requests.get("https://api.search.brave.com/res/v1/web/search",
                     params={"q": query, "count": n},
                     headers={"X-Subscription-Token": key, "Accept": "application/json"},
                     timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError("HTTP %s: %s" % (r.status_code, r.text[:200]))
    items = (r.json().get("web") or {}).get("results") or []
    return [{"title": it.get("title", ""), "url": it.get("url", ""),
             "content": it.get("description", "")} for it in items]


def _search_bing(query, n=5, timeout=15):
    """免 key：Bing 搜索的 RSS 输出（国内可用，实测稳定）。"""
    import requests
    r = requests.get("https://www.bing.com/search",
                     params={"q": query, "format": "rss", "count": n},
                     headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                     timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError("HTTP %s" % r.status_code)
    items = _parse_bing_rss(r.text)
    return items[:n]


def _search_duckduckgo(query, n=5, timeout=15):
    """免 key 兜底：DuckDuckGo HTML 版。"""
    import requests
    r = requests.post("https://html.duckduckgo.com/html/",
                      data={"q": query},
                      headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                      timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError("HTTP %s" % r.status_code)
    return _parse_ddg_html(r.text)[:n]


def _websearch(query, config):
    cfg = config.get("search") or {}
    key = (cfg.get("api_key") or "").strip()
    provider = _search_provider(cfg)
    # 免 key 链：bing 失败自动退 duckduckgo；配了 key 的走商业 API
    chain = {"auto": ["tavily"] if key else ["bing", "duckduckgo"],
             "bing": ["bing", "duckduckgo"],
             "duckduckgo": ["duckduckgo", "bing"],
             "tavily": ["tavily"], "brave": ["brave"]}.get(provider, [provider])
    errs = []
    for p in chain:
        try:
            if p == "tavily":
                if not key:
                    errs.append("tavily: 未配置 api_key")
                    continue
                items = _search_tavily(query, key)
            elif p == "brave":
                if not key:
                    errs.append("brave: 未配置 api_key")
                    continue
                items = _search_brave(query, key)
            elif p == "bing":
                items = _search_bing(query)
            elif p == "duckduckgo":
                items = _search_duckduckgo(query)
            else:
                errs.append("%s: 未知 provider" % p)
                continue
            if items:
                return _fmt_results(items)
            errs.append("%s: 无结果" % p)
        except Exception as e:
            errs.append("%s: %s" % (p, e))
    return ("[WebSearch] 全部后端均失败 → " + " | ".join(errs) +
            "\n提示：免 key 默认走 Bing RSS；想要更好质量可在设置里填 Tavily/Brave 的 api_key。")


def _webfetch(url, max_chars=8000):
    """抓取网页正文。

    主路径：requests 直连 + 简易 HTML 去标签（快、无需 key、无外部依赖）。
    兜底：Jina Reader（https://r.jina.ai/<url>，免费 keyless，~20 RPM）——
    当直连被拦、抛异常、或只拿到近乎空白的「JS 壳」页面（SPA / 反爬常见）时启用。
    """
    if not url or not url.startswith(("http://", "https://")):
        return "[WebFetch] 错误：无效的 URL，请提供 http(s):// 开头的链接"

    # 1) 直连抓取
    direct = _webfetch_direct(url, max_chars)
    if _is_real_text(direct):
        return direct

    # 2) Jina Reader 兜底
    jina = _webfetch_jina(url, max_chars)
    if jina is not None:
        return jina

    # 两边都拿不到正文：退回直连的错误信息（若有）
    if direct is not None:
        return direct
    return "[WebFetch] 抓取失败：直连与 Jina Reader 兜底均未能取到正文（可能是反爬/付费墙/网络不通）"


def _is_real_text(result):
    """直连抓取结果是否算「拿到正文」：错误前缀或正文过短都算无效。"""
    if not result or result.startswith("[WebFetch] 错误") or result.startswith("[WebFetch] HTTP"):
        return False
    body = result.split("\n\n", 1)[-1] if "\n\n" in result else result
    return len(body.strip()) >= 200


def _webfetch_direct(url, max_chars=8000):
    """直连抓取 + HTML 去标签。出错或 HTTP 非 200 返回错误串，否则返回成功串。"""
    try:
        import requests
        headers = {
            "User-Agent": "Mozilla/5.0 (compatible; AgentStudio/1.0; bot)",
            "Accept": "text/html,text/plain,application/json;q=0.9,*/*;q=0.5",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        r = requests.get(url, headers=headers, timeout=20, allow_redirects=True)
        if r.status_code != 200:
            return f"[WebFetch] HTTP {r.status_code}: {r.reason}"

        content_type = r.headers.get("Content-Type", "")
        # If it's plain text or JSON, return directly
        if "text/plain" in content_type or "application/json" in content_type:
            text = r.text[:max_chars]
            return f"[WebFetch] URL: {url}\nContent-Type: {content_type}\n\n{text}"

        # Basic HTML to text extraction
        html = r.text
        # Remove script and style tags
        import re
        html = re.sub(r'<script[\s\S]*?</script>', '', html, flags=re.IGNORECASE)
        html = re.sub(r'<style[\s\S]*?</style>', '', html, flags=re.IGNORECASE)
        html = re.sub(r'<noscript[\s\S]*?</noscript>', '', html, flags=re.IGNORECASE)
        # Remove HTML comments
        html = re.sub(r'<!--[\s\S]*?-->', '', html)
        # Convert block elements to newlines
        html = re.sub(r'<(br|/p|/div|/h[1-6]|/li|/tr)[^>]*>', '\n', html, flags=re.IGNORECASE)
        # Remove all remaining tags
        text = re.sub(r'<[^>]+>', '', html)
        # Decode common HTML entities
        html_entities = {
            '&amp;': '&', '&lt;': '<', '&gt;': '>',
            '&quot;': '"', '&apos;': "'", '&nbsp;': ' ',
            '&#39;': "'", '&#x27;': "'",
        }
        for entity, char in html_entities.items():
            text = text.replace(entity, char)
        # Clean up whitespace
        lines = [line.strip() for line in text.split('\n')]
        lines = [line for line in lines if line]
        text = '\n'.join(lines)

        # Truncate
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n\n... (内容过长，已截断至 {max_chars} 字符，完整内容请访问原网页)"

        return f"[WebFetch] 已抓取: {url}\n（约 {len(text)} 字符）\n\n{text}"
    except Exception as e:
        return f"[WebFetch] 抓取失败: {type(e).__name__}: {e}"


def _webfetch_jina(url, max_chars=8000):
    """Jina Reader 兜底：https://r.jina.ai/<url>，免费 keyless。取不到返回 None。"""
    try:
        import requests
        r = requests.get("https://r.jina.ai/" + url,
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=25)
        if r.status_code != 200:
            return None
        text = r.text.strip()
        if len(text) < 200:
            return None
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n\n... (内容过长，已截断至 {max_chars} 字符)"
        return f"[WebFetch] 已通过 Jina Reader 抓取: {url}\n（约 {len(text)} 字符）\n\n{text}"
    except Exception:
        return None


def _image_gen(prompt, size, config, emit):
    img_cfg = config.get("image") or {}
    if not img_cfg.get("api_key"):
        return "[ImageGen] 未配置生图 key（需要 DashScope / 通义万相 key）", []
    try:
        urls = providers.generate_image(img_cfg, prompt, size=size, n=1)
    except Exception as e:
        return f"[ImageGen] 生成失败: {e}", []
    images = []
    for u in urls:
        try:
            data = providers.fetch_image_b64(u)
        except Exception:
            data = u
        images.append({"url": u, "data": data})
        if emit:
            emit({"type": "image", "url": u, "data": data, "prompt": prompt})
    return json.dumps({"generated": True, "images": images}, ensure_ascii=False), images


def _todo_write(todos, emit):
    """TodoWrite tool: create/update a task list shown in the UI."""
    global _TODO_STORE
    _TODO_STORE = list(todos)  # sync to store so TaskUpdate can modify individual items
    if emit:
        emit({"type": "todo_update", "todos": todos})
    completed = sum(1 for t in todos if t.get("status") == "completed")
    in_progress = sum(1 for t in todos if t.get("status") == "in_progress")
    pending = sum(1 for t in todos if t.get("status") == "pending")
    return (f"[TodoWrite] 任务列表已更新："
            f"{completed}/{len(todos)} 完成，{in_progress} 进行中，{pending} 待执行")


# In-process task store for TaskUpdate (lightweight single-task status updates)
_TODO_STORE = []

def _task_update(task_id, status, emit):
    """TaskUpdate tool: update a single task's status by ID.

    Much cheaper than TodoWrite (no need to re-send the full list).
    Modifies the in-place store and emits todo_update with the full list.
    """
    global _TODO_STORE
    if not _TODO_STORE:
        # No tasks created yet — nothing to update
        return f"[TaskUpdate] 错误：没有活跃的任务列表（需要先调用 TodoWrite）"
    # Find and update the task
    updated = False
    for t in _TODO_STORE:
        if t.get("id") == str(task_id) or t.get("id") == task_id:
            old = t.get("status", "?")
            t["status"] = status
            updated = True
            break
    if not updated:
        return f"[TaskUpdate] 警告：未找到 ID={task_id} 的任务"
    if emit:
        emit({"type": "todo_update", "todos": list(_TODO_STORE)})
    completed = sum(1 for t in _TODO_STORE if t.get("status") == "completed")
    return f"[TaskUpdate] 任务 {task_id}: {status} ({completed}/{len(_TODO_STORE)} 完成)"


def _plan(summary, steps, emit, abort_check, plan_callback=None):
    """Plan tool: submit a plan for user approval. Blocks until user decides.

    Enhanced with: dependency graph analysis, total time estimate,
    risk summary, parallel group detection, and structured step data.
    """
    # Normalize steps: ensure each has expected fields
    normalized_steps = []
    total_estimate = 0
    risk_counts = {"low": 0, "medium": 0, "high": 0}
    total_files = set()

    for i, s in enumerate(steps):
        step_id = s.get("id") or f"step-{i+1}"
        title = s.get("title", f"步骤 {i+1}")
        detail = s.get("detail", "")
        files = s.get("files", []) or []
        depends_on = s.get("depends_on", []) or []
        estimated_minutes = s.get("estimated_minutes") or 0
        risk = s.get("risk", "medium")
        if risk not in ("low", "medium", "high"):
            risk = "medium"

        normalized_steps.append({
            "id": step_id,
            "title": title,
            "detail": detail,
            "files": files,
            "depends_on": depends_on,
            "estimated_minutes": estimated_minutes,
            "risk": risk,
            "status": "pending",
        })
        total_estimate += estimated_minutes
        risk_counts[risk] += 1
        for f in files:
            total_files.add(f)

    # Compute parallel groups (topological layers)
    step_ids = {s["id"] for s in normalized_steps}
    deps_map = {s["id"]: set(s["depends_on"]) & step_ids for s in normalized_steps}
    layers = []
    remaining = set(step_ids)
    placed = set()
    while remaining:
        layer = set()
        for sid in remaining:
            if deps_map[sid].issubset(placed):
                layer.add(sid)
        if not layer:
            # Circular dependency — just add all remaining as last layer
            layer = remaining
        layers.append(sorted(layer))
        placed |= layer
        remaining -= layer

    # Build enriched plan data
    plan_data = {
        "summary": summary,
        "steps": normalized_steps,
        "stats": {
            "total_steps": len(normalized_steps),
            "total_estimated_minutes": total_estimate,
            "total_files": len(total_files),
            "risk_counts": risk_counts,
            "parallel_layers": len(layers),
        },
        "parallel_layers": layers,
    }

    if plan_callback:
        # ★ 三态返回（2026-09-16）：
        #   True  → 用户批准，按计划执行
        #   False → 用户**主动**拒绝（他看到了计划、点了拒绝）
        #   None  → 当前通道**没有审批能力**（如手机微信侧，没人能看到这个计划）
        #
        # 必须区分后两者。以前只有 True/False 两态，微信桥接层没法表达"我拒签
        # 是因为手机上根本没有弹窗"，只能复用 False 的文案，于是 agent 收到的是
        # "计划被用户拒绝" —— 它信以为真，以为用户不满意，就重新做了一版更深
        # 的计划再提交，又被秒拒，白烧两轮 token（2026-09-16 用户实际踩到）。
        # 对 None 要说清是"通道限制"，并明确告诉 agent 换什么策略：别再规划了，
        # 直接干活或者直接向用户提问。
        approved = plan_callback(plan_data)
        if approved is None:
            note = (
                "[Plan] ⚠️ 当前通道不支持计划审批，本次计划未获批准执行。\n"
                "这不是用户拒绝了你的方案，而是这条通道（例如手机微信）没有弹窗，"
                "用户根本看不到这份计划，无法表态。\n"
                "请不要再重复提交计划：可以直接按你认为最合理的方式执行，"
                "或者把关键的不确定点整理成简短问题，直接问用户。"
            )
            return note
        if approved:
            msg = f"[Plan] ✅ 计划已批准！\n\n{summary}\n\n"
            msg += f"📊 共 {len(normalized_steps)} 个步骤，预估约 {total_estimate} 分钟"
            if total_files:
                msg += f"，涉及 {len(total_files)} 个文件"
            msg += "\n\n执行步骤："
            for s in normalized_steps:
                risk_icon = {"low": "🟢", "medium": "🟡", "high": "🔴"}.get(s["risk"], "⚪")
                time_str = f"（~{s['estimated_minutes']}min）" if s["estimated_minutes"] else ""
                msg += f"\n  {s['id']}. {risk_icon} {s['title']}{time_str}"
            return msg
        return "[Plan] ❌ 计划被用户拒绝。请根据用户反馈调整方案后重新提交。"

    if emit:
        emit({"type": "plan_submitted", "plan": plan_data})

    msg = f"[Plan] 计划已提交：\n{summary}\n\n"
    msg += f"📊 共 {len(normalized_steps)} 个步骤，预估约 {total_estimate} 分钟"
    if total_files:
        msg += f"，涉及 {len(total_files)} 个文件"
    msg += "\n\n步骤："
    for s in normalized_steps:
        risk_icon = {"low": "🟢", "medium": "🟡", "high": "🔴"}.get(s["risk"], "⚪")
        time_str = f"（~{s['estimated_minutes']}min）" if s["estimated_minutes"] else ""
        msg += f"\n  {s['id']}. {risk_icon} {s['title']}{time_str}"
    return msg


def _multi_edit(path, project_dir, edits, atomic=True, abort_check=None):
    """MultiEdit: apply multiple edits to the same file in one call.

    atomic=True（默认）：先把所有替换在一个副本上试算，只有全部命中才落盘。
    否则模型常常一次发 5 处改，其中 2 处没匹配上，结果文件被改成"改了一半"的
    不一致状态，人类还不一定看得出来。部分成功必须显式要求（atomic=false）。
    """
    # 检查中止信号
    if abort_check and abort_check():
        return "[MultiEdit] 操作已被中止"
    
    full, err = _resolve_or_error(path, project_dir, "MultiEdit")
    if err:
        return err
    if not os.path.isfile(full):
        return f"[MultiEdit] 文件不存在: {path}"
    
    # 再次检查中止信号
    if abort_check and abort_check():
        return "[MultiEdit] 操作已被中止"
    
    try:
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    except Exception as e:
        return f"[MultiEdit] 读取失败: {e}"
    if not isinstance(edits, list) or not edits:
        return "[MultiEdit] 错误：edits 不能为空"

    results = []
    success_count = 0
    failure_count = 0
    work = content  # 在副本上试算，成功才写回
    for i, edit in enumerate(edits):
        # 检查中止信号（每处理几个编辑检查一次）
        if abort_check and (i % 5 == 0) and abort_check():
            return f"[MultiEdit] 操作已被中止（已处理 {i} 个编辑）"
        if not isinstance(edit, dict):
            results.append(f"  编辑{i+1}: ❌ 格式错误（应为含 old_string / new_string 的对象）")
            failure_count += 1
            continue
        old = edit.get("old_string", "")
        new = edit.get("new_string", "")
        if old == new:
            results.append(f"  编辑{i+1}: ⏭️ 跳过（新旧相同）")
            continue
        loc = _locate_old_string(work, old)
        if loc["status"] == "multiple":
            results.append(f"  编辑{i+1}: ❌ 原文不唯一（{loc.get('count', '多')} 处匹配），请多带几行上下文")
            failure_count += 1
            continue
        if loc["status"] == "notfound":
            best = loc.get("best")
            where = (f"，最接近第 {best['start_line']} 行"
                     f"（相似度 {best['similarity'] * 100:.0f}%）") if best else ""
            results.append(f"  编辑{i+1}: ❌ 未找到原文{where}")
            failure_count += 1
            continue
        start, end = loc["start"], loc["end"]
        start_line = _line_no(work, start)
        work = work[:start] + new + work[end:]
        success_count += 1
        tag = "✅" if loc["mode"] == "exact" else "✅（容错）"
        results.append(f"  编辑{i+1}: {tag} 已替换（第 {start_line} 行起）")

    head = f"[MultiEdit] 在 {path} 完成 {success_count}/{len(edits)} 处编辑："
    if atomic and failure_count:
        return (head + "\n" + "\n".join(results)
                + f"\n  ⛔ atomic 模式：有 {failure_count} 处未命中，文件未做任何改动。"
                  f"请修正上面的失败项后重试；若这些改动互不相关、确实可以只应用一部分，"
                  f"可再次调用并传 atomic=false。")
    if atomic:
        head = f"[MultiEdit] 在 {path} 完成 {success_count}/{len(edits)} 处编辑（atomic，全部成功）："

    # 写入前检查中止信号
    if abort_check and abort_check():
        return "[MultiEdit] 操作已被中止（编辑已计算但未写入文件）"
    
    with open(full, "w", encoding="utf-8") as f:
        f.write(work)
    return head + "\n" + "\n".join(results)


def _delete_file(paths, project_dir, recursive=True, abort_check=None):
    """DeleteFile: delete files or directories (batch).

    Each path is validated against the access whitelist before deletion.
    Returns a summary of results.
    """
    # 检查中止信号
    if abort_check and abort_check():
        return "[DeleteFile] 操作已被中止"
    
    if not paths:
        return "[DeleteFile] 错误：paths 不能为空"

    results = []
    success_count = 0
    fail_count = 0

    for i, path in enumerate(paths):
        # 检查中止信号
        if abort_check and (i % 5 == 0) and abort_check():
            return f"[DeleteFile] 操作已被中止（已处理 {i} 个路径）"
        full, err = _resolve_or_error(path, project_dir, "DeleteFile")
        if err:
            results.append(f"❌ {path}: 访问被拒绝")
            fail_count += 1
            continue

        if not os.path.exists(full):
            results.append(f"⚠️  {path}: 路径不存在")
            fail_count += 1
            continue

        try:
            if os.path.isfile(full) or os.path.islink(full):
                os.remove(full)
                results.append(f"✅ {path}: 已删除文件")
                success_count += 1
            elif os.path.isdir(full):
                if recursive:
                    shutil.rmtree(full)
                    results.append(f"✅ {path}: 已删除目录（递归）")
                    success_count += 1
                else:
                    # Non-recursive: only delete if empty
                    try:
                        os.rmdir(full)
                        results.append(f"✅ {path}: 已删除空目录")
                        success_count += 1
                    except OSError:
                        results.append(f"❌ {path}: 目录非空，需 recursive=true")
                        fail_count += 1
            else:
                results.append(f"❌ {path}: 未知文件类型")
                fail_count += 1
        except Exception as e:
            results.append(f"❌ {path}: 删除失败 - {type(e).__name__}: {e}")
            fail_count += 1

    header = f"[DeleteFile] 完成：成功 {success_count}，失败 {fail_count}"
    return header + "\n" + "\n".join(results)


def _search_codebase(query, top_k, project_dir, emit=None, config=None):
    """SearchCodebase: hybrid BM25 + vector semantic search across the project.

    配置了可用的 embedding 后端时走 BM25 + 向量 RRF 融合（能命中同义/描述性
    查询）；否则自动退化为纯 BM25，行为与之前一致。
    """
    from . import codeindex
    try:
        stats = codeindex.get_stats(project_dir, config=config)
        if emit:
            vec = stats.get("vectors") or {}
            if vec.get("count"):
                extra = f"，向量 {vec['count']} 条"
            else:
                extra = "（纯关键词模式）"
            emit({"type": "notice", "text": f"🔍 搜索代码库：\"{query[:60]}\"（索引 {stats.get('num_docs', 0)} 片段，{stats.get('vocab_size', 0)} 词汇{extra}）"})
        results = codeindex.search_codebase(project_dir, query, top_k=top_k, config=config)
        if not results:
            return f"[SearchCodebase] 无匹配结果。查询：\"{query}\""
        out = [f"[SearchCodebase] 找到 {len(results)} 个相关代码片段：\n"]
        for i, r in enumerate(results):
            score_bar = "█" * int(r['score'] * 10) + "░" * (10 - int(r['score'] * 10))
            out.append(f"{'─' * 60}")
            out.append(f"{i+1}. {r['path']}:{r['start_line']} (相关度: {r['score']} {score_bar})")
            if r.get('preview'):
                # Truncate preview for readability
                preview = r['preview'][:500]
                out.append(preview)
            out.append("")
        return "\n".join(out)
    except Exception as e:
        return f"[SearchCodebase] 搜索失败: {type(e).__name__}: {e}"


def _git_run(args, project_dir, timeout=10):
    """Run a git command and return (stdout, stderr, returncode)."""
    import subprocess
    try:
        r = subprocess.run(["git"] + args, capture_output=True,
                          cwd=project_dir, timeout=timeout)
        # Windows git may output GBK, so try utf-8 first then fallback
        out = _smart_decode(r.stdout)
        err = _smart_decode(r.stderr)
        return out.strip(), err.strip(), r.returncode
    except Exception as e:
        return "", str(e), -1


def _git_status(project_dir):
    """GitStatus tool: show branch, staged/unstaged/untracked files."""
    out, err, rc = _git_run(["rev-parse", "--abbrev-ref", "HEAD"], project_dir)
    if rc != 0:
        return f"[GitStatus] 不是 Git 仓库或 Git 不可用: {err}"
    branch = out
    out, _, _ = _git_run(["status", "--porcelain"], project_dir)
    if not out:
        return f"[GitStatus] 分支: {branch} | 工作区干净，无未提交变更"
    lines = out.split("\n")
    staged, unstaged, untracked = [], [], []
    for line in lines:
        if not line.strip():
            continue
        code = line[:2]
        file = line[3:].strip()
        if code == "??":
            untracked.append(file)
        elif code[0] in "MARC":
            staged.append(file)
        if code[-1] in "MARC" and code != "??":
            unstaged.append(file)
    result = f"[GitStatus] 分支: {branch}\n"
    if staged:
        result += f"已暂存 ({len(staged)}):\n"
        for f in staged[:20]:
            result += f"  + {f}\n"
    if unstaged:
        result += f"未暂存 ({len(unstaged)}):\n"
        for f in unstaged[:20]:
            result += f"  ~ {f}\n"
    if untracked:
        result += f"未跟踪 ({len(untracked)}):\n"
        for f in untracked[:20]:
            result += f"  ? {f}\n"
    return result


def _git_diff(project_dir, staged=False, file=""):
    """GitDiff tool: show unified diff."""
    args = ["diff"]
    if staged:
        args.append("--cached")
    if file:
        args.extend(["--", file])
    out, err, rc = _git_run(args, project_dir)
    if rc != 0:
        return f"[GitDiff] 错误: {err}"
    if not out:
        return f"[GitDiff] 无差异内容{'（已暂存）' if staged else ''}"
    # Truncate very long diffs
    if len(out) > 6000:
        out = out[:6000] + "\n... (diff truncated)"
    return f"[GitDiff]\n{out}"


def _git_log(project_dir, count=10):
    """GitLog tool: show recent commits."""
    out, err, rc = _git_run(["log", f"-{count}", "--oneline", "--format=%h | %an | %ad | %s", "--date=short"], project_dir)
    if rc != 0:
        return f"[GitLog] 错误: {err}"
    if not out:
        return "[GitLog] 无提交历史"
    return f"[GitLog] 最近 {count} 条提交:\n{out}"


def _git_commit(project_dir, message, config=None, emit=None):
    """GitCommit tool: commit staged changes with optional AI-generated message.

    If message is empty or 'auto', generate a Conventional Commits style message
    from the staged diff using the configured LLM.
    """
    msg = (message or "").strip()

    # Auto-generate commit message
    if not msg or msg.lower() == "auto":
        # Get staged diff
        diff_out, _, rc = _git_run(["diff", "--cached", "--stat"], project_dir)
        if rc != 0 or not diff_out.strip():
            # No staged changes, try to get any diff
            diff_out, _, _ = _git_run(["diff", "--stat"], project_dir)
            if not diff_out.strip():
                return "[GitCommit] ⚠️ 没有暂存的变更，无法生成提交消息。请先暂存要提交的文件。"

        # Get actual diff content (limited)
        diff_content, _, _ = _git_run(["diff", "--cached"], project_dir)
        if not diff_content.strip():
            diff_content, _, _ = _git_run(["diff"], project_dir)

        # Truncate diff to avoid excessive token usage
        if len(diff_content) > 4000:
            diff_content = diff_content[:4000] + "\n... (diff truncated)"

        # Generate commit message using LLM
        try:
            from . import providers
            prov_cfg = (config or {}).get("main") or {}
            if prov_cfg and prov_cfg.get("api_key"):
                sys_prompt = (
                    "You are a commit message generator. Generate a concise commit message "
                    "following the Conventional Commits specification (type: description). "
                    "Types: feat, fix, refactor, docs, style, test, chore, perf, ci, build. "
                    "Rules: "
                    "(1) One line only, under 72 chars. "
                    "(2) Use present tense. "
                    "(3) No period at the end. "
                    "(4) Output ONLY the commit message, nothing else. "
                    "(5) Analyze the diff to determine the most accurate type and description."
                )
                user_msg = f"Generate a commit message for these changes:\n\nDiff stat:\n{diff_out}\n\nDiff:\n{diff_content}"
                messages = [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_msg},
                ]
                parts = []
                for ev in providers.chat(prov_cfg, messages, max_tokens=80, temperature=0.3):
                    if ev.get("type") == "text":
                        parts.append(ev["text"])
                generated = "".join(parts).strip()
                # Clean up: take first line, remove quotes
                if generated:
                    generated = generated.split("\n")[0].strip().strip('"').strip("'")
                    if len(generated) > 10:
                        msg = generated
                        if emit:
                            emit({"type": "notice", "text": f"💬 自动生成提交消息：{msg}"})
        except Exception:
            pass

        # Fallback if generation failed
        if not msg or msg.lower() == "auto":
            # Basic heuristic from diff stat
            files_changed = diff_out.count("\n") + 1 if diff_out.strip() else 0
            msg = f"chore: update {files_changed} files"

    if not msg.strip():
        return "[GitCommit] 错误：提交消息不能为空"

    out, err, rc = _git_run(["commit", "-m", msg], project_dir)
    if rc != 0:
        return f"[GitCommit] 提交失败: {err}"
    return f"[GitCommit] ✅ 提交成功: {msg}\n{out[:300]}"


def _code_review(project_dir, scope="diff", file="", depth="standard", config=None, emit=None):
    """CodeReview tool: perform AI-powered code review.

    Scopes:
      - diff: review unstaged + staged changes in the git repo
      - file: review a single specific file
      - all: review all project files (discouraged for large projects)

    Depths: quick / standard / deep
    """
    from . import providers as _providers

    prov_cfg = (config or {}).get("main") or {}
    if not prov_cfg.get("api_key"):
        return "[CodeReview] ⚠️ 未配置主模型 API Key，无法进行 AI 代码审查"

    # Collect code to review
    code_to_review = ""
    files_count = 0

    if scope == "diff":
        # Get both staged and unstaged diffs
        diff_staged, _, _ = _git_run(["diff", "--cached"], project_dir)
        diff_unstaged, _, _ = _git_run(["diff"], project_dir)
        all_diff = ""
        if diff_staged.strip():
            all_diff += "=== 已暂存变更 (staged) ===\n" + diff_staged + "\n\n"
        if diff_unstaged.strip():
            all_diff += "=== 未暂存变更 (unstaged) ===\n" + diff_unstaged + "\n\n"
        if not all_diff.strip():
            return "[CodeReview] ⚠️ 没有检测到代码变更。请先修改代码后再审查，或使用 scope=file 审查指定文件。"
        code_to_review = all_diff
        # Count files changed
        files_count = all_diff.count("diff --git ")
        if len(code_to_review) > 12000:
            code_to_review = code_to_review[:12000] + "\n\n... (diff 过长，已截断，优先审查前面的文件)"

    elif scope == "file":
        if not file:
            return "[CodeReview] 错误：scope=file 时必须提供 file 参数"
        fp = os.path.join(project_dir, file)
        if not os.path.isfile(fp):
            return f"[CodeReview] 错误：文件不存在: {file}"
        try:
            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                code_to_review = f.read()
        except Exception as e:
            return f"[CodeReview] 读取失败: {e}"
        files_count = 1
        if len(code_to_review) > 10000:
            code_to_review = code_to_review[:10000] + "\n... (文件过长，已截断)"

    elif scope == "all":
        # Collect all source files (limited)
        from .ignore import load_ignore
        is_ignored = load_ignore(project_dir)
        parts = []
        max_files = 30
        max_chars = 15000
        for root, dirs, fnames in os.walk(project_dir):
            rel_root = os.path.relpath(root, project_dir)
            if rel_root != "." and is_ignored(rel_root.replace("\\", "/")):
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if not is_ignored(
                os.path.relpath(os.path.join(root, d), project_dir).replace("\\", "/"))]
            for fn in sorted(fnames):
                if files_count >= max_files or len("".join(parts)) >= max_chars:
                    break
                fp = os.path.join(root, fn)
                rel = os.path.relpath(fp, project_dir).replace("\\", "/")
                if is_ignored(rel):
                    continue
                ext = os.path.splitext(fn)[1].lower()
                if ext not in {'.py', '.js', '.ts', '.tsx', '.jsx', '.java', '.go', '.rs', '.cpp', '.c', '.h', '.rb', '.php', '.vue', '.svelte'}:
                    continue
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read()
                    if len(content) > 1500:
                        content = content[:1500] + "\n... (truncated)"
                    parts.append(f"\n{'='*50}\n📄 {rel}\n{'='*50}\n{content}")
                    files_count += 1
                except Exception:
                    continue
            if files_count >= max_files or len("".join(parts)) >= max_chars:
                break
        if not parts:
            return "[CodeReview] ⚠️ 未找到可审查的源代码文件"
        code_to_review = "\n".join(parts)

    # Build review prompt based on depth
    depth_configs = {
        "quick": {
            "max_issues": 5,
            "categories": "bugs, security, critical performance",
            "detail_level": "brief",
            "max_tokens": 2048,
        },
        "standard": {
            "max_issues": 10,
            "categories": "bugs, security, performance, code style, maintainability",
            "detail_level": "moderate",
            "max_tokens": 3000,
        },
        "deep": {
            "max_issues": 20,
            "categories": "bugs, security vulnerabilities, performance bottlenecks, code smells, architectural issues, error handling, edge cases, test coverage, readability, maintainability, best practices",
            "detail_level": "detailed with code examples",
            "max_tokens": 4096,
        },
    }
    dc = depth_configs.get(depth, depth_configs["standard"])

    system_prompt = f"""You are an expert senior software engineer performing a code review.
Analyze the code for the following issues: {dc['categories']}.

Output format (STRICTLY follow this structure):

## 代码审查报告

### 概览
- 审查文件数: X
- 发现问题数: X
- 整体评分: X/10 (10=perfect)
- 总体评价: one sentence summary

### 问题列表
For each issue, use this format:

**[严重程度] 问题标题**
- 位置：文件:行号
- 类别：bug / security / performance / style / maintainability / other
- 描述：what is wrong and why
- 建议：how to fix it

Severity levels (use these exact labels):
- 🔴 严重 - critical bugs, security vulnerabilities, data loss risks
- 🟠 重要 - significant bugs, performance issues, bad practices
- 🟡 一般 - minor issues, style inconsistencies, readability improvements
- 🟢 建议 - nice-to-have improvements, best practices

### 改进建议总结
Top 3 most impactful improvements to make.

Rules:
1. Be specific and actionable. Reference actual code when possible.
2. Prioritize by severity: critical bugs first, then style last.
3. Don't make up issues — only report real problems.
4. Focus on {dc['max_issues']} most important issues maximum.
5. Detail level: {dc['detail_level']}.
6. Respond in Chinese.
"""

    user_prompt = f"""请审查以下代码：

审查范围：{scope}
审查深度：{depth}
涉及文件数：约 {files_count} 个

--- 待审查的代码 ---
{code_to_review}
--- 代码结束 ---

请按照规定格式输出审查报告。"""

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    if emit:
        emit({"type": "notice", "text": f"🔍 正在进行代码审查（{depth}），约 {files_count} 个文件..."})

    try:
        parts = []
        err_parts = []
        for ev in _providers.chat(prov_cfg, messages, max_tokens=dc["max_tokens"], temperature=0.3):
            t = ev.get("type")
            if t == "text":
                parts.append(ev.get("text") or "")
            elif t == "error":
                # 审查模型可能通过 error 事件上报失败（如触发安全策略、超时、鉴权失败），
                # 之前被静默吞掉、只看到空正文。这里收集起来，给出明确原因。
                err_parts.append(str(ev.get("text") or ev.get("message") or ev))
        result = "".join(parts).strip()
        if err_parts and not result:
            return "[CodeReview] 审查失败: " + "; ".join(err_parts)[:500]
        if not result:
            # 正文为空通常是推理模型把 max_tokens 预算耗在思维链上、没剩空间给正文。
            # 给出可执行的原因，而不是模糊的"未生成结果"。
            return (f"[CodeReview] 审查失败：模型未返回正文内容"
                    f"（可能 max_tokens 被思维链占满，或返回被截断）。"
                    f"可改用 standard/deep 深度，或换非推理模型重试。")
        return f"[CodeReview] 审查完成（{depth} 深度，{files_count} 个文件）：\n\n{result}"
    except Exception as e:
        return f"[CodeReview] 审查失败: {type(e).__name__}: {e}"


def _detect_test_command(project_dir):
    """Auto-detect the test command based on project files.

    Checks for common test framework config files and returns
    the most likely test command.
    """
    # Python
    if os.path.isfile(os.path.join(project_dir, "pytest.ini")):
        return "pytest -v"
    if os.path.isfile(os.path.join(project_dir, "setup.py")) or os.path.isfile(os.path.join(project_dir, "pyproject.toml")):
        return "pytest -v"
    if os.path.isdir(os.path.join(project_dir, "tests")):
        # Check if there are test_*.py files
        for fn in os.listdir(os.path.join(project_dir, "tests")):
            if fn.startswith("test_") and fn.endswith(".py"):
                return "pytest -v"
    # JavaScript / TypeScript
    pkg_path = os.path.join(project_dir, "package.json")
    if os.path.isfile(pkg_path):
        try:
            import json as _json
            with open(pkg_path, "r", encoding="utf-8") as f:
                pkg = _json.load(f)
            scripts = pkg.get("scripts", {})
            if "test" in scripts:
                return "npm test"
            if "test:unit" in scripts:
                return "npm run test:unit"
            # Check for jest/vitest in devDependencies
            deps = {**pkg.get("devDependencies", {}), **pkg.get("dependencies", {})}
            if "jest" in deps:
                return "npx jest"
            if "vitest" in deps:
                return "npx vitest run"
        except Exception:
            pass
    # Go
    if os.path.isfile(os.path.join(project_dir, "go.mod")):
        return "go test ./... -v"
    # Rust
    if os.path.isfile(os.path.join(project_dir, "Cargo.toml")):
        return "cargo test"
    # Java
    if os.path.isfile(os.path.join(project_dir, "pom.xml")):
        return "mvn test"
    if os.path.isfile(os.path.join(project_dir, "build.gradle")) or os.path.isfile(os.path.join(project_dir, "build.gradle.kts")):
        return "gradle test"
    return None


def _load_project_test_config(project_dir):
    """Load test configuration from .agentstudio/test_config.json."""
    config_path = os.path.join(project_dir, ".agentstudio", "test_config.json")
    if os.path.isfile(config_path):
        try:
            import json as _json
            with open(config_path, "r", encoding="utf-8") as f:
                return _json.load(f)
        except Exception:
            pass
    return {}


def _save_project_test_config(project_dir, cfg):
    """Save test configuration to .agentstudio/test_config.json."""
    config_dir = os.path.join(project_dir, ".agentstudio")
    os.makedirs(config_dir, exist_ok=True)
    config_path = os.path.join(config_dir, "test_config.json")
    try:
        import json as _json
        with open(config_path, "w", encoding="utf-8") as f:
            _json.dump(cfg, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def _run_tests(project_dir, test_cmd="", timeout=120, pattern="", config=None, emit=None):
    """RunTests tool: run the project test suite and report results.

    Priority for test command: explicit test_cmd > project config > auto-detect.
    """
    # Resolve test command
    cmd = test_cmd.strip()
    cmd_source = "explicit"

    if not cmd:
        # Try project config
        proj_cfg = _load_project_test_config(project_dir)
        cmd = (proj_cfg.get("test_command") or "").strip()
        cmd_source = "project_config"

    if not cmd:
        # Auto-detect
        detected = _detect_test_command(project_dir)
        if detected:
            cmd = detected
            cmd_source = "auto_detect"
            # Save to project config for next time
            _save_project_test_config(project_dir, {"test_command": cmd, "auto_detected": True})

    if not cmd:
        return ("[RunTests] ⚠️ 未找到测试命令。请在项目配置中设置 test_command，"
                "或在调用时通过 test_cmd 参数指定。\n"
                "常见测试命令：\n"
                "  - Python: pytest -v\n"
                "  - JS/TS: npm test / npx jest / npx vitest run\n"
                "  - Go: go test ./... -v\n"
                "  - Rust: cargo test")

    # Append pattern filter if provided
    full_cmd = cmd
    if pattern.strip():
        # Simple heuristic: append pattern to common test runners
        if "pytest" in cmd:
            full_cmd = f"{cmd} -k {pattern}"
        elif "jest" in cmd or "vitest" in cmd:
            full_cmd = f"{cmd} --testNamePattern \"{pattern}\""
        else:
            full_cmd = f"{cmd} {pattern}"

    if emit:
        source_labels = {
            "explicit": "指定命令",
            "project_config": "项目配置",
            "auto_detect": "自动检测",
        }
        emit({"type": "notice", "text": f"🧪 运行测试（{source_labels.get(cmd_source, cmd_source)}）：{full_cmd}"})

    # Run the test command
    import subprocess
    try:
        proc = subprocess.Popen(
            full_cmd,
            shell=True,
            cwd=project_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=1,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )

        import time
        all_output = b""
        start = time.time()
        while True:
            if time.time() - start > timeout:
                proc.terminate()
                try: proc.kill()
                except Exception: pass
                captured = _smart_decode(all_output).strip()
                return (f"[RunTests] ⏰ 测试超时（>{timeout}s）被终止\n\n"
                        f"--- 超时前输出 ---\n{captured[:4000]}\n--- 输出结束 ---")
            raw = proc.stdout.readline()
            if raw:
                all_output += raw
                line = _smart_decode(raw).rstrip("\n\r")
                if line.strip() and emit:
                    emit({"type": "bash_output", "tool_id": "runtests", "line": line})
                if len(all_output) > 20000:
                    break
            elif proc.poll() is not None:
                # Drain remaining
                try:
                    rest = proc.stdout.read()
                    if rest:
                        all_output += rest
                        if emit:
                            for l in _smart_decode(rest).split("\n"):
                                if l.strip():
                                    emit({"type": "bash_output", "tool_id": "runtests", "line": l.rstrip()})
                except Exception:
                    pass
                break
            else:
                time.sleep(0.05)

        output = _smart_decode(all_output)
        exit_code = proc.returncode
        passed = exit_code == 0

        # Parse result summary
        summary = ""
        output_lower = output.lower()
        # pytest format
        import re as _re_mod
        pytest_match = _re_mod.search(r'(\d+)\s+passed', output_lower)
        failed_match = _re_mod.search(r'(\d+)\s+failed', output_lower)
        error_match = _re_mod.search(r'(\d+)\s+error', output_lower)

        if passed:
            status_emoji = "✅"
            status_text = "通过"
        else:
            status_emoji = "❌"
            status_text = "失败"

        stats_parts = []
        if pytest_match:
            stats_parts.append(f"{pytest_match.group(1)} passed")
        if failed_match:
            stats_parts.append(f"{failed_match.group(1)} failed")
        if error_match:
            stats_parts.append(f"{error_match.group(1)} errors")
        stats = ", ".join(stats_parts) if stats_parts else f"exit code {exit_code}"

        if passed:
            result = f"[RunTests] {status_emoji} 测试全部{status_text}！（{stats}）"
        else:
            # Find failed test names and error messages
            failed_tests = []
            for line in output.split("\n"):
                stripped = line.strip()
                # pytest FAILED lines
                if stripped.startswith("FAILED") or "FAIL " in stripped[:20]:
                    failed_tests.append(stripped[:200])
                # jest fail pattern
                if "✕" in stripped or "✗" in stripped:
                    failed_tests.append(stripped[:200])

            if len(output) > 6000:
                output_display = output[:4000] + "\n\n... (输出过长，仅显示前 4000 字符)\n... 失败摘要如下：\n"
                if failed_tests:
                    output_display += "\n".join(failed_tests[:10])
            else:
                output_display = output

            result = (f"[RunTests] {status_emoji} 测试{status_text}（{stats}）\n\n"
                      f"--- 测试输出 ---\n{output_display}\n--- 输出结束 ---\n\n"
                      f"请分析上述失败原因，修复代码后重新运行测试。")

        return result

    except Exception as e:
        return f"[RunTests] 错误: {type(e).__name__}: {e}"


def _subagent(project_dir, task, focus_files=None, mode="standard", extra_context="",
              config=None, emit=None, abort_check=None):
    """SubAgent tool: delegate a sub-task to an independent child agent.

    The sub-agent runs a mini agent loop with its own context and tool access.
    It returns a summary of what it accomplished when done.
    """
    from . import context as _ctx
    from . import providers as _prov

    focus_files = focus_files or []

    if not task.strip():
        return "[SubAgent] 错误：任务描述不能为空"

    # Mode configs
    mode_configs = {
        "fast": {"max_turns": 5, "temperature": 0.3, "label": "快速"},
        "standard": {"max_turns": 12, "temperature": 0.7, "label": "标准"},
        "deep": {"max_turns": 25, "temperature": 0.7, "label": "深度"},
    }
    mc = mode_configs.get(mode, mode_configs["standard"])

    if emit:
        file_info = f"，关注 {len(focus_files)} 个文件" if focus_files else ""
        emit({"type": "notice", "text": f"🧩 子 Agent 启动（{mc['label']}模式）{file_info}：{task[:60]}..."})
        emit({"type": "subagent_start", "task": task, "mode": mode})

    # Build the system prompt for the sub-agent
    sys_prompt_base = _ctx.build_system_prompt(project_dir, config)
    sub_agent_role = (
        f"\n\n══════════════════════════════════════════════\n"
        f"【子 Agent 模式】\n"
        f"══════════════════════════════════════════════\n\n"
        f"你是一个子 Agent，正在执行主 Agent 委派给你的子任务。\n"
        f"你的职责：专注完成以下任务，完成后给出简洁的结果总结。\n"
        f"工作模式：{mc['label']}（最多 {mc['max_turns']} 轮）\n\n"
        f"任务描述：\n{task}\n"
    )

    if extra_context:
        sub_agent_role += f"\n额外上下文：\n{extra_context}\n"

    if focus_files:
        sub_agent_role += f"\n重点关注文件：\n"
        for f in focus_files:
            sub_agent_role += f"  - {f}\n"
        # Pre-load focus file contents
        sub_agent_role += "\n已预加载的文件内容：\n"
        for f in focus_files:
            fp = os.path.join(project_dir, f)
            if os.path.isfile(fp):
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace") as fobj:
                        content = fobj.read()
                    if len(content) > 3000:
                        content = content[:3000] + "\n... (truncated)"
                    sub_agent_role += f"\n--- {f} ---\n{content}\n--- end ---\n"
                except Exception:
                    pass

    sub_agent_role += (
        "\n完成任务后，请输出你的最终结果，包含：\n"
        "1. 做了什么（修改了哪些文件、实现了什么功能）\n"
        "2. 结果摘要（关键代码片段或测试结果）\n"
        "3. 注意事项（如果有的话）\n"
    )

    system_msg = {"role": "system", "content": sys_prompt_base + sub_agent_role}

    # Get tool schemas (built-in + MCP tools)
    tool_schemas = get_all_tool_schemas(project_dir, config)
    prov_cfg = (config or {}).get("main") or {}

    messages = [system_msg]
    user_msg = {"role": "user", "content": "请开始执行任务。完成后给出最终结果总结。"}
    messages.append(user_msg)

    # Mini agent loop
    turn = 0
    max_turns = mc["max_turns"]
    final_output = ""

    try:
        while turn < max_turns:
            if abort_check and abort_check():
                final_output = "[子 Agent 被中断]"
                break

            turn += 1
            if emit:
                emit({"type": "subagent_turn", "turn": turn, "max_turns": max_turns})

            # Call LLM with tools
            response_parts = []
            tool_calls = []
            finish_reason = None

            for ev in _prov.chat(
                prov_cfg, messages,
                tools=tool_schemas,
                max_tokens=2000,
                temperature=mc["temperature"],
            ):
                if ev.get("type") == "text":
                    response_parts.append(ev["text"])
                elif ev.get("type") == "tool_calls":
                    # ★ providers.chat 的事件键是 calls（与主循环一致），不是 tool_calls；
                    #   读错键导致 SubAgent 的子 agent 永远拿不到工具调用、只会空谈
                    tool_calls = ev.get("calls", [])
                elif ev.get("type") == "done":
                    finish_reason = ev.get("reason")

            assistant_content = "".join(response_parts).strip()

            if tool_calls:
                # Execute tool calls
                tool_results = []
                for tc in tool_calls:
                    # providers 的 calls 形状: {id, function:{name, arguments:JSON串}}
                    fn = tc.get("function") or {}
                    tc_id = tc.get("id", "") or f"call_{uuid.uuid4().hex[:8]}"
                    tc_name = fn.get("name", "")
                    try:
                        tc_args = json.loads(fn.get("arguments") or "{}")
                    except Exception:
                        tc_args = {}

                    # Build context for tool execution
                    tool_ctx = {
                        "project_dir": project_dir,
                        "config": config,
                        "emit": None,  # Don't emit sub-agent tool events to main UI
                        "abort_check": abort_check,
                        "tool_id": tc_id,
                        "subagent": True,
                    }

                    result, _ = execute(tc_name, tc_args, tool_ctx)

                    tool_results.append({
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": result,
                    })

                # Add assistant message with tool calls（归一化成 API 标准形状）
                messages.append({
                    "role": "assistant",
                    "content": assistant_content or None,
                    "tool_calls": [
                        {"id": tc.get("id", "") or f"call_{uuid.uuid4().hex[:8]}",
                         "type": "function",
                         "function": tc.get("function") or {"name": "", "arguments": "{}"}}
                        for tc in tool_calls
                    ],
                })
                # Add tool results
                messages.extend(tool_results)

            elif assistant_content:
                # Final answer from sub-agent
                final_output = assistant_content
                break

            else:
                final_output = "（子 Agent 未产生输出）"
                break

        if turn >= max_turns and not final_output:
            final_output = f"[子 Agent 已达最大轮次 {max_turns}，任务可能未完成]"

    except Exception as e:
        final_output = f"[子 Agent 错误] {type(e).__name__}: {e}"

    if emit:
        emit({"type": "subagent_end", "turns": turn, "status": "completed" if turn < max_turns else "max_turns"})

    # Return formatted result
    return (
        f"[SubAgent] 子任务完成（{mc['label']}模式 · {turn}/{max_turns} 轮）\n\n"
        f"📋 任务：{task[:80]}{'...' if len(task) > 80 else ''}\n\n"
        f"📝 结果：\n{final_output}"
    )

"""
第二轮详细调试：看看模型到底在做什么
"""
import sys
import json
import time
sys.path.insert(0, '.')

from agent import providers
from agent.tools.registry import TOOL_SCHEMAS

core_tool_names = ["Read", "Glob", "Grep", "Bash", "Edit", "Write", "SearchCodebase", "Memory", "TodoWrite"]
core_tools = [t for t in TOOL_SCHEMAS if t['function']['name'] in core_tool_names]

cfg = {
    'provider': 'openai-compatible',
    'api_key': 'ollama',
    'base_url': 'http://localhost:11434/v1',
    'model': 'qwen3:8b',
}

# 完整消息链（模拟第一轮 Read 调用 + 结果）
messages = [
    {
        "role": "system",
        "content": """你是一个编程助手。你可以使用工具完成任务。

重要规则：
- 调用工具后，用户会把工具结果发给你
- 拿到工具结果后，直接回答用户问题，不要再调用工具
- 答案要简洁"""
    },
    {
        "role": "user",
        "content": "用 3 句话总结 AgentStudio 这个项目。先读 README.md 文件。"
    },
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [{
            "id": "call_test_1",
            "type": "function",
            "function": {
                "name": "Read",
                "arguments": '{"path": "README.md"}'
            }
        }]
    },
    {
        "role": "tool",
        "tool_call_id": "call_test_1",
        "content": """# AgentStudio

一个本地运行的 AI 编程助手，支持多模型、多工具调用。

## 功能特性
- 智能代码补全和重构
- 多模型支持（DeepSeek, Anthropic, Qwen 等）
- 语义代码搜索
- 子任务代理（SubAgent）
- 自动代码审查
- 自定义工具扩展

## 架构
基于 Python 构建，采用 Agent + Tools 架构，支持流式输出。
"""
    }
]

print("⏳ 第二轮对话（拿到 Read 结果后应该直接总结）...")
start = time.time()
full_text = ""
tool_calls = []
thinking = ""

for chunk in providers.chat(cfg, messages, tools=core_tools, max_tokens=800, temperature=0.7):
    t = chunk.get('type')
    if t == 'text':
        full_text += chunk['text']
    elif t == 'thinking':
        thinking += chunk['text']
    elif t == 'tool_calls':
        tool_calls = chunk['calls']
    elif t == 'usage':
        usage = chunk['usage']

elapsed = time.time() - start

print(f"\n📊 结果:")
print(f"  用时: {elapsed:.1f} 秒")
print(f"  思考过程前200字: {thinking[:200]}...")
print(f"  文本回复: {repr(full_text[:200])}")
print(f"  工具调用数: {len(tool_calls)}")
for tc in tool_calls:
    print(f"    - {tc['function']['name']}: {tc['function']['arguments'][:100]}")

if not tool_calls and len(full_text) > 50:
    print("\n✅ 正常：拿到工具结果后直接回答了")
    print(f"\n回复内容:\n{full_text}")
elif tool_calls:
    print("\n❌ 异常：拿到工具结果后还在调用工具")
    print("可能原因：模型不理解 tool role 的消息格式")
else:
    print("\n❓ 异常：既没有工具调用也没有正常回复")

"""
真实测试：本地 qwen3:8b 跑一个带工具调用的完整对话
模拟子 Agent 第一轮：读取 README 并总结
"""
import sys
import json
import time
sys.path.insert(0, '.')

from agent import providers
from agent.tools.registry import TOOL_SCHEMAS

# 加载真实工具 schema
all_tools = TOOL_SCHEMAS
print(f"加载工具: {len(all_tools)} 个")

# 只取前 10 个核心工具（模拟懒加载后的核心工具集）
core_tool_names = ["Read", "Glob", "Grep", "Bash", "Edit", "Write", "SearchCodebase", "Memory", "TodoWrite"]
core_tools = [t for t in all_tools if t['function']['name'] in core_tool_names]
print(f"核心工具: {[t['function']['name'] for t in core_tools]}")

# 本地模型配置
cfg = {
    'provider': 'openai-compatible',
    'api_key': 'ollama',
    'base_url': 'http://localhost:11434/v1',
    'model': 'qwen3:8b',
}

# 模拟子 Agent 的系统提示 + 用户任务
messages = [
    {
        "role": "system",
        "content": """你是一个编程助手子任务执行者。你的任务是独立完成用户交给你的子任务。

你可以使用工具来完成任务。先思考，再调用工具。
工具结果会在下一条消息中返回。
完成任务后，直接输出最终结果，不需要再调用工具。

规则：
- 解释不超过 2 句话，代码为主
- 输出简洁，不要客套话
- 读取文件用 Read 工具
"""
    },
    {
        "role": "user",
        "content": """任务：读取项目根目录下的 README.md 文件，然后用 3 句话总结这个项目是做什么的。

项目目录：C:\\Users\\ZXY\\Desktop\\AgentStudio

请先调用 Read 工具读取文件，再给出总结。"""
    }
]

print(f"\n{'='*60}")
print(f"🚀 开始测试：qwen3:8b 工具调用")
print(f"{'='*60}\n")

# 第一轮：模型应该调用 Read 工具
start = time.time()
full_text = ""
tool_calls = []
usage = None

print("⏳ 第一轮对话（模型应该调用 Read 工具）...")
for chunk in providers.chat(cfg, messages, tools=core_tools, max_tokens=1000, temperature=0.7):
    t = chunk.get('type')
    if t == 'text':
        full_text += chunk['text']
    elif t == 'thinking':
        pass  # 跳过思考过程
    elif t == 'tool_calls':
        tool_calls = chunk['calls']
    elif t == 'usage':
        usage = chunk['usage']

elapsed1 = time.time() - start

print(f"\n📊 第一轮结果:")
print(f"  用时: {elapsed1:.1f} 秒")
print(f"  文本回复: {repr(full_text[:100])}")
print(f"  工具调用数: {len(tool_calls)}")
for tc in tool_calls:
    print(f"    - {tc['function']['name']}({tc['function']['arguments'][:80]})")
if usage:
    print(f"  Token 用量: 输入 {usage['prompt_tokens']} + 输出 {usage['completion_tokens']} = {usage['total_tokens']}")

if not tool_calls:
    print("\n❌ 模型没有调用工具！直接回答了。")
    print(f"完整回复: {full_text[:300]}")
    sys.exit(1)

# 第二轮：把 Read 工具的结果（模拟）返回给模型，让它总结
print(f"\n{'='*60}")
print(f"🔄 第二轮对话（注入 Read 结果，让模型总结）")
print(f"{'='*60}\n")

# 模拟 Read 返回的内容
fake_read_result = """# AgentStudio

一个本地运行的 AI 编程助手，支持多模型、多工具调用。

## 功能特性

- 智能代码补全和重构
- 多模型支持（DeepSeek, Anthropic, Qwen 等）
- 语义代码搜索
- 子任务代理（SubAgent）
- 自动代码审查
- 自定义工具扩展

## 快速开始

1. 安装依赖
2. 配置 API Key
3. 启动服务

## 架构

基于 Python 构建，采用 Agent + Tools 架构，支持流式输出。
"""

# 构造工具调用的 assistant 消息 + tool 结果消息
assistant_msg = {
    "role": "assistant",
    "content": full_text,
    "tool_calls": [
        {
            "id": tc["id"],
            "type": "function",
            "function": {
                "name": tc["function"]["name"],
                "arguments": tc["function"]["arguments"]
            }
        } for tc in tool_calls
    ]
}

tool_msg = {
    "role": "tool",
    "tool_call_id": tool_calls[0]["id"],
    "content": fake_read_result
}

messages.append(assistant_msg)
messages.append(tool_msg)

start = time.time()
full_text2 = ""
tool_calls2 = []
usage2 = None

print("⏳ 第二轮对话（模型应该输出总结）...")
for chunk in providers.chat(cfg, messages, tools=core_tools, max_tokens=500, temperature=0.7):
    t = chunk.get('type')
    if t == 'text':
        full_text2 += chunk['text']
    elif t == 'tool_calls':
        tool_calls2 = chunk['calls']
    elif t == 'usage':
        usage2 = chunk['usage']

elapsed2 = time.time() - start

print(f"\n📊 第二轮结果:")
print(f"  用时: {elapsed2:.1f} 秒")
print(f"  工具调用: {len(tool_calls2)} 个")
print(f"  回复质量:")
print(f"{'-'*40}")
print(full_text2)
print(f"{'-'*40}")
if usage2:
    print(f"  Token 用量: 输入 {usage2['prompt_tokens']} + 输出 {usage2['completion_tokens']} = {usage2['total_tokens']}")

print(f"\n{'='*60}")
print(f"✅ 测试完成！总用时: {elapsed1 + elapsed2:.1f} 秒")
print(f"{'='*60}")
print(f"\n📝 评估:")
print(f"  1. 工具调用是否正确: {'✅ 是' if tool_calls else '❌ 否'}")
print(f"  2. 工具参数是否正确: {'✅ 是' if tool_calls and 'README' in tool_calls[0]['function']['arguments'] else '❌ 否'}")
print(f"  3. 第二轮是否正确使用工具结果: {'✅ 是' if len(full_text2) > 50 and not tool_calls2 else '❌ 否'}")
print(f"  4. 输出质量（人工判断）: 请你看上面的回复自行评估")
print(f"  5. 速度: 第一轮 {elapsed1:.1f}s + 第二轮 {elapsed2:.1f}s = {elapsed1+elapsed2:.1f}s")

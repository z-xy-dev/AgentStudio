"""
多轮工具调用测试：模拟一个"搜索关键词 + 读取文件 + 给出答案"的任务
更接近真实子 Agent 的使用场景
"""
import sys
import json
import time
sys.path.insert(0, '.')

from agent import providers
from agent.tools.registry import TOOL_SCHEMAS

core_tool_names = ["Read", "Glob", "Grep", "Bash", "Edit", "Write", "SearchCodebase", "Memory"]
core_tools = [t for t in TOOL_SCHEMAS if t['function']['name'] in core_tool_names]

cfg = {
    'provider': 'openai-compatible',
    'api_key': 'ollama',
    'base_url': 'http://localhost:11434/v1',
    'model': 'qwen3:8b',
}

messages = [
    {
        "role": "system",
        "content": """你是一个编程助手。你可以使用工具完成任务。

规则：
- 调用工具后，用户会返回工具结果
- 根据工具结果决定下一步：继续调用工具或给出最终答案
- 确定答案后直接回复，不要再调用工具
- 回答简洁，用列表或段落"""
    },
    {
        "role": "user",
        "content": "帮我找一下项目里 context_window_ratio 这个参数是在哪里定义的，以及它的默认值是多少。"
    }
]

print(f"🚀 多轮工具调用测试")
print(f"任务: 查找 context_window_ratio 的定义位置和默认值\n")

total_time = 0
for turn in range(1, 6):
    print(f"\n--- 第 {turn} 轮 ---")
    start = time.time()
    full_text = ""
    tool_calls = []
    thinking_len = 0

    for chunk in providers.chat(cfg, messages, tools=core_tools, max_tokens=1000, temperature=0.7):
        t = chunk.get('type')
        if t == 'text':
            full_text += chunk['text']
        elif t == 'thinking':
            thinking_len += len(chunk['text'])
        elif t == 'tool_calls':
            tool_calls = chunk['calls']

    elapsed = time.time() - start
    total_time += elapsed

    print(f"  用时: {elapsed:.1f}s, 思考: {thinking_len}字")

    if tool_calls:
        print(f"  工具调用: {len(tool_calls)} 个")
        for tc in tool_calls:
            args = tc['function']['arguments'][:120]
            print(f"    → {tc['function']['name']}({args})")

        # 模拟工具返回（伪造一个 Grep 结果）
        # 先加 assistant 消息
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
        messages.append(assistant_msg)

        # 伪造工具结果
        tool_name = tool_calls[0]['function']['name']
        if tool_name == 'Grep':
            fake_result = """agent/loop.py:312:DEFAULT_CONTEXT_RATIO = 0.55
agent/loop.py:315:  context_window_ratio: 0.55
agent/context.py:28:  ratio = config.get('context_window_ratio', 0.6)
"""
        elif tool_name == 'Read':
            fake_result = """# 上下文预算配置
DEFAULT_CONTEXT_RATIO = 0.55

def build_context_budget(config, model_name=None):
    ratio = config.get('context_window_ratio', DEFAULT_CONTEXT_RATIO)
    window = get_model_context_window(config, model_name)
    return int(window * ratio)
"""
        elif tool_name == 'SearchCodebase':
            fake_result = """## 相关文件

### agent/loop.py (相关度: 0.92)
DEFAULT_CONTEXT_RATIO = 0.55
context_window_ratio 控制上下文预算占总窗口的比例。

### agent/context.py (相关度: 0.87)
ratio = config.get('context_window_ratio', 0.6)
"""
        else:
            fake_result = f"（{tool_name} 的模拟结果）"

        tool_msg = {
            "role": "tool",
            "tool_call_id": tool_calls[0]["id"],
            "content": fake_result
        }
        messages.append(tool_msg)
        print(f"  ← 已注入模拟结果 ({len(fake_result)} 字)")
    else:
        print(f"  最终回答:")
        print(f"  {'~'*40}")
        for line in full_text.strip().split('\n'):
            print(f"  {line}")
        print(f"  {'~'*40}")
        break

print(f"\n{'='*50}")
print(f"🏁 测试完成，共 {turn} 轮，总用时 {total_time:.1f}s")
print(f"{'='*50}")

"""
调试：看看 thinking 输出了多少，为什么 text 是空的
"""
import sys
import json
import time
sys.path.insert(0, '.')

from agent import providers
from agent.tools.registry import TOOL_SCHEMAS

core_tools = [t for t in TOOL_SCHEMAS if t['function']['name'] in ["Read", "Edit", "Write", "Glob", "Grep", "Bash"]]

cfg = {
    'provider': 'openai-compatible',
    'api_key': 'ollama',
    'base_url': 'http://localhost:11434/v1',
    'model': 'qwen3:8b',
}

messages = [
    {"role": "user", "content": "用 Python 写一个 hello world 程序。用 Write 工具写入 test.py"}
]

print("测试 1: 带 tools 的简单任务\n")
start = time.time()
full_text = ""
tool_calls = []
thinking = ""
chunk_count = 0

for chunk in providers.chat(cfg, messages, tools=core_tools, max_tokens=500, temperature=0.7):
    chunk_count += 1
    t = chunk.get('type')
    if t == 'text':
        full_text += chunk['text']
    elif t == 'thinking':
        thinking += chunk['text']
    elif t == 'tool_calls':
        tool_calls = chunk['calls']

elapsed = time.time() - start

print(f"  用时: {elapsed:.1f}s, chunk数: {chunk_count}")
print(f"  thinking 长度: {len(thinking)}")
print(f"  thinking 前100字: {thinking[:100]}")
print(f"  text 长度: {len(full_text)}")
print(f"  text 内容: {repr(full_text[:100])}")
print(f"  工具调用数: {len(tool_calls)}")

# 测试 2: 不带 tools，直接对话
print(f"\n\n测试 2: 不带 tools，直接对话\n")
messages2 = [{"role": "user", "content": "用 Python 写一个 hello world 程序"}]

start = time.time()
full_text2 = ""
thinking2 = ""
chunk_count2 = 0

for chunk in providers.chat(cfg, messages2, max_tokens=500, temperature=0.7):
    chunk_count2 += 1
    t = chunk.get('type')
    if t == 'text':
        full_text2 += chunk['text']
    elif t == 'thinking':
        thinking2 += chunk['text']

elapsed2 = time.time() - start

print(f"  用时: {elapsed2:.1f}s, chunk数: {chunk_count2}")
print(f"  thinking 长度: {len(thinking2)}")
print(f"  text 长度: {len(full_text2)}")
print(f"  text 前150字: {full_text2[:150]}")

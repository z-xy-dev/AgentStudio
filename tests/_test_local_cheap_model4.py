"""
代码生成测试：模拟子 Agent 写一个 Python 函数
"""
import sys
import json
import time
sys.path.insert(0, '.')

from agent import providers
from agent.tools.registry import TOOL_SCHEMAS

core_tool_names = ["Read", "Glob", "Grep", "Bash", "Edit", "Write", "Memory"]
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
        "content": """你是一个编程助手。用 Python 写代码。

规则：
- 代码正确、可运行
- 包含 docstring 和必要的注释
- 直接给出代码和简要说明
- 不要多余的客套话"""
    },
    {
        "role": "user",
        "content": """写一个 Python 函数 `count_words_in_file(file_path, min_length=3)`，功能：
1. 读取文本文件
2. 统计每个单词出现的次数（不区分大小写）
3. 只统计长度 >= min_length 的单词
4. 返回按出现次数降序排列的 (word, count) 列表
5. 处理文件不存在的情况，返回空列表

写好后用 Edit 工具写入到 C:\\Users\\ZXY\\Desktop\\AgentStudio\\word_counter.py"""
    }
]

print(f"🚀 代码生成测试")
print(f"任务: 写一个单词统计函数并写入文件\n")

start = time.time()
full_text = ""
tool_calls = []

for chunk in providers.chat(cfg, messages, tools=core_tools, max_tokens=2000, temperature=0.7):
    t = chunk.get('type')
    if t == 'text':
        full_text += chunk['text']
    elif t == 'tool_calls':
        tool_calls = chunk['calls']

elapsed = time.time() - start

print(f"⏱️  用时: {elapsed:.1f}s")
print(f"工具调用: {len(tool_calls)} 个")
for tc in tool_calls:
    args_str = tc['function']['arguments']
    try:
        args = json.loads(args_str)
        print(f"  → {tc['function']['name']}")
        for k, v in args.items():
            if isinstance(v, str) and len(v) > 100:
                print(f"    {k}: {v[:100]}... ({len(v)}字)")
            else:
                print(f"    {k}: {v}")
    except:
        print(f"  → {tc['function']['name']}: {args_str[:150]}")

print(f"\n文本回复:")
print(f"{'~'*40}")
print(full_text[:500] if full_text else "(空)")
print(f"{'~'*40}")

# 质量评估
print(f"\n📝 质量评估:")
if tool_calls:
    tc = tool_calls[0]
    name = tc['function']['name']
    args_str = tc['function']['arguments']
    try:
        args = json.loads(args_str)
        if name == 'Edit':
            content = args.get('new_str', '') or args.get('content', '')
            has_def = 'def count_words_in_file' in content
            has_docstring = '"""' in content or "'''" in content
            has_lower = '.lower()' in content
            has_sorted = 'sorted' in content
            has_error_handling = 'try' in content or 'except' in content or 'os.path' in content
            print(f"  函数定义: {'✅' if has_def else '❌'}")
            print(f"  有 docstring: {'✅' if has_docstring else '❌'}")
            print(f"  不区分大小写: {'✅' if has_lower else '❌'}")
            print(f"  排序: {'✅' if has_sorted else '❌'}")
            print(f"  错误处理: {'✅' if has_error_handling else '❌'}")
            print(f"  代码长度: {len(content)} 字符")
    except:
        print(f"  参数解析失败")
else:
    print(f"  ❌ 没有调用工具，直接回答了（子 Agent 场景下可能有问题）")

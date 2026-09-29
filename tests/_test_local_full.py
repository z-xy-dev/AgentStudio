"""
完整测试：qwen3:8b 作为 cheap_model 的真实表现
用大 max_tokens 避免 thinking 占满配额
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

def run_chat(messages, tools=None, max_tokens=2000, label=""):
    start = time.time()
    full_text = ""
    tool_calls = []
    thinking_len = 0
    usage = None

    for chunk in providers.chat(cfg, messages, tools=tools, max_tokens=max_tokens, temperature=0.7):
        t = chunk.get('type')
        if t == 'text':
            full_text += chunk['text']
        elif t == 'thinking':
            thinking_len += len(chunk['text'])
        elif t == 'tool_calls':
            tool_calls = chunk['calls']
        elif t == 'usage':
            usage = chunk['usage']

    elapsed = time.time() - start
    return {
        'label': label,
        'elapsed': elapsed,
        'text': full_text,
        'tool_calls': tool_calls,
        'thinking_len': thinking_len,
        'usage': usage,
    }

print("=" * 60)
print("🧪 qwen3:8b 本地模型综合测试")
print("=" * 60)

# 测试 1: 简单问答
print("\n📝 测试 1: 简单问答")
r1 = run_chat(
    [{"role": "user", "content": "用一句话解释什么是 REST API"}],
    max_tokens=500,
    label="简单问答"
)
print(f"  用时: {r1['elapsed']:.1f}s")
print(f"  回答: {r1['text'][:100]}")
print(f"  质量: {'✅' if len(r1['text']) > 20 else '❌'}")

# 测试 2: 工具调用（读取文件）
print("\n🔧 测试 2: 工具调用 - Read")
msgs2 = [
    {"role": "system", "content": "你是编程助手，可以调用工具。需要信息时调用工具，不要猜测。"},
    {"role": "user", "content": "读取 README.md 文件，看看项目名是什么。"}
]
r2 = run_chat(msgs2, tools=core_tools, max_tokens=1500, label="工具调用-Read")
print(f"  用时: {r2['elapsed']:.1f}s")
print(f"  工具调用: {len(r2['tool_calls'])} 个")
for tc in r2['tool_calls']:
    print(f"    → {tc['function']['name']}: {tc['function']['arguments'][:80]}")
print(f"  质量: {'✅' if r2['tool_calls'] and r2['tool_calls'][0]['function']['name'] == 'Read' else '❌'}")

# 测试 3: 带工具结果的总结
print("\n📊 测试 3: 工具结果处理 + 总结")
# 构造包含工具结果的消息链
msgs3 = [
    {"role": "system", "content": "你是编程助手。拿到工具结果后直接回答用户问题。"},
    {"role": "user", "content": "读一下 README，告诉我项目有哪些功能。"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "tc_1", "type": "function", "function": {"name": "Read", "arguments": '{"path": "README.md"}'}}
    ]},
    {"role": "tool", "tool_call_id": "tc_1", "content": """# AgentStudio

AI 编程助手。

## 功能
- 智能代码补全
- 多模型支持
- 语义搜索
- 子任务代理
- 自动代码审查
- 自定义工具
"""}
]
r3 = run_chat(msgs3, tools=core_tools, max_tokens=1000, label="工具结果处理")
print(f"  用时: {r3['elapsed']:.1f}s")
print(f"  又调用工具: {len(r3['tool_calls'])} 个")
print(f"  回复长度: {len(r3['text'])} 字")
print(f"  回复: {r3['text'][:120]}")
print(f"  质量: {'✅' if len(r3['text']) > 50 and not r3['tool_calls'] else '❌'}")

# 测试 4: 代码生成 + Write 工具
print("\n💻 测试 4: 代码生成 + Write 工具")
msgs4 = [
    {"role": "system", "content": "你是编程助手。写代码时用 Write 工具写入文件。"},
    {"role": "user", "content": "写一个 Python 函数 fib(n) 返回第 n 个斐波那契数，用 Write 写到 fib.py"}
]
r4 = run_chat(msgs4, tools=core_tools, max_tokens=2500, label="代码生成+Write")
print(f"  用时: {r4['elapsed']:.1f}s")
print(f"  工具调用: {len(r4['tool_calls'])} 个")
for tc in r4['tool_calls']:
    args = tc['function']['arguments']
    try:
        a = json.loads(args)
        content = a.get('content', a.get('file_content', ''))
        print(f"    → {tc['function']['name']}: file={a.get('file_path', a.get('path', '?'))}, content={len(content)}字")
        has_fib = 'def fib' in content
        has_return = 'return' in content
        print(f"      有函数定义: {'✅' if has_fib else '❌'}, 有 return: {'✅' if has_return else '❌'}")
    except:
        print(f"    → {tc['function']['name']}: {args[:80]}")
print(f"  文本: {r4['text'][:80]}")
tc_ok = bool(r4['tool_calls']) and r4['tool_calls'][0]['function']['name'] in ('Write', 'Edit')
print(f"  质量: {'✅' if tc_ok else '❌'}")

# 汇总
print("\n" + "=" * 60)
print("📋 测试汇总")
print("=" * 60)
tests = [r1, r2, r3, r4]
for t in tests:
    status = "✅" if (t['tool_calls'] or len(t['text']) > 20) else "❌"
    print(f"  {status} {t['label']}: {t['elapsed']:.1f}s")

total_time = sum(t['elapsed'] for t in tests)
print(f"\n总用时: {total_time:.1f}s")
print(f"平均每轮: {total_time/len(tests):.1f}s")

"""
对比测试：qwen3:8b vs qwen2.5-coder:7b
同样的 4 个测试，看速度和质量差异
"""
import sys
import json
import time
sys.path.insert(0, '.')

from agent import providers
from agent.tools.registry import TOOL_SCHEMAS

core_tool_names = ["Read", "Glob", "Grep", "Bash", "Edit", "Write", "SearchCodebase", "Memory", "TodoWrite"]
core_tools = [t for t in TOOL_SCHEMAS if t['function']['name'] in core_tool_names]

def make_cfg(model):
    return {
        'provider': 'openai-compatible',
        'api_key': 'ollama',
        'base_url': 'http://localhost:11434/v1',
        'model': model,
    }

def run_test(cfg, label, messages, tools=None, max_tokens=1500):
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

models = [
    ("qwen3:8b", make_cfg("qwen3:8b")),
    ("qwen2.5-coder:7b", make_cfg("qwen2.5-coder:7b")),
]

results = {}

for model_name, cfg in models:
    print(f"\n{'='*60}")
    print(f"🤖 {model_name}")
    print(f"{'='*60}")
    model_results = {}

    # 测试 1: 简单问答
    print(f"\n  1️⃣  简单问答...", end=" ", flush=True)
    r = run_test(cfg, "简单问答",
        [{"role": "user", "content": "用一句话解释什么是 REST API"}],
        max_tokens=300
    )
    model_results['simple_qa'] = r
    print(f"{r['elapsed']:.1f}s | thinking={r['thinking_len']}字 | {r['text'][:40]}")

    # 测试 2: 工具调用 Read
    print(f"  2️⃣  工具调用(Read)...", end=" ", flush=True)
    r = run_test(cfg, "工具调用",
        [
            {"role": "system", "content": "你是编程助手，可以调用工具。需要信息时调用工具。"},
            {"role": "user", "content": "读取 README.md 文件，看看项目名。"}
        ],
        tools=core_tools,
        max_tokens=1000
    )
    model_results['tool_call'] = r
    tc_name = r['tool_calls'][0]['function']['name'] if r['tool_calls'] else '无'
    print(f"{r['elapsed']:.1f}s | thinking={r['thinking_len']}字 | 工具={tc_name}")

    # 测试 3: 工具结果总结
    print(f"  3️⃣  工具结果总结...", end=" ", flush=True)
    r = run_test(cfg, "结果总结",
        [
            {"role": "system", "content": "你是编程助手。拿到工具结果后直接回答。"},
            {"role": "user", "content": "读一下 README，告诉我项目功能。"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "tc1", "type": "function", "function": {"name": "Read", "arguments": '{"path":"README.md"}'}}
            ]},
            {"role": "tool", "tool_call_id": "tc1", "content": """# AgentStudio
AI 编程助手。
## 功能
- 智能代码补全
- 多模型支持
- 语义搜索
- 子任务代理
- 自动代码审查
- 自定义工具
"""}
        ],
        tools=core_tools,
        max_tokens=800
    )
    model_results['result_summary'] = r
    print(f"{r['elapsed']:.1f}s | thinking={r['thinking_len']}字 | {len(r['text'])}字")

    # 测试 4: 代码生成 + Write
    print(f"  4️⃣  代码生成(Write)...", end=" ", flush=True)
    r = run_test(cfg, "代码生成",
        [
            {"role": "system", "content": "你是编程助手。写代码用 Write 工具写入文件。"},
            {"role": "user", "content": "写一个 Python 函数 fib(n) 返回第 n 个斐波那契数，用 Write 写到 fib.py"}
        ],
        tools=core_tools,
        max_tokens=2000
    )
    model_results['code_gen'] = r
    tc_name = r['tool_calls'][0]['function']['name'] if r['tool_calls'] else '无'
    code_len = 0
    if r['tool_calls']:
        try:
            args = json.loads(r['tool_calls'][0]['function']['arguments'])
            code_len = len(args.get('content', args.get('file_content', '')))
        except:
            pass
    print(f"{r['elapsed']:.1f}s | thinking={r['thinking_len']}字 | 工具={tc_name} | 代码={code_len}字")

    results[model_name] = model_results

# 对比汇总
print(f"\n\n{'='*60}")
print(f"📊 对比汇总")
print(f"{'='*60}")
print(f"{'测试项':<18} {'qwen3:8b':>14} {'qwen2.5-coder:7b':>18} {'胜负':>8}")
print(f"{'-'*60}")

tests = [
    ("简单问答", "simple_qa"),
    ("工具调用", "tool_call"),
    ("结果总结", "result_summary"),
    ("代码生成", "code_gen"),
]

q3_total = 0
q25_total = 0
for label, key in tests:
    t1 = results["qwen3:8b"][key]['elapsed']
    t2 = results["qwen2.5-coder:7b"][key]['elapsed']
    q3_total += t1
    q25_total += t2
    faster = "qwen2.5" if t2 < t1 else "qwen3"
    diff = abs(t1 - t2) / max(t1, t2) * 100
    print(f"{label:<18} {t1:>10.1f}s {t2:>14.1f}s {faster:>8} ({diff:.0f}%)")

print(f"{'-'*60}")
print(f"{'总计':<18} {q3_total:>10.1f}s {q25_total:>14.1f}s {'qwen2.5' if q25_total < q3_total else 'qwen3':>8}")
print(f"\n速度比: qwen2.5-coder 比 qwen3 快 {abs(q3_total-q25_total)/q3_total*100:.0f}%")

# 代码质量对比
print(f"\n💻 代码质量对比（fib 函数）")
for model_name, cfg in models:
    r = results[model_name]['code_gen']
    if r['tool_calls']:
        try:
            args = json.loads(r['tool_calls'][0]['function']['arguments'])
            content = args.get('content', args.get('file_content', ''))
            print(f"\n  {model_name}:")
            print(f"  {'-'*40}")
            for line in content.strip().split('\n')[:12]:
                print(f"  {line}")
            if len(content.split('\n')) > 12:
                print(f"  ... 共 {len(content.split(chr(10)))} 行")
        except:
            print(f"  {model_name}: 参数解析失败")
    else:
        print(f"  {model_name}: 未调用工具")

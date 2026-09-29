"""测试 qwen3 thinking 模式"""
import requests, time, json

headers = {'Authorization': 'Bearer ollama', 'Content-Type': 'application/json'}

# 测试 1: 加大 max_tokens
print("=== 测试 1: 加大 max_tokens ===")
r = requests.post(
    'http://localhost:11434/v1/chat/completions',
    json={
        'model': 'qwen3:8b',
        'messages': [{'role': 'user', 'content': '2+2等于几？直接说答案'}],
        'stream': False,
        'max_tokens': 500,
    },
    headers=headers, timeout=30
)
data = r.json()
msg = data['choices'][0]['message']
print(f"  thinking: {len(msg.get('reasoning', ''))}字")
print(f"  回答: {len(msg.get('content', ''))}字 - {msg.get('content', '')[:50]}")
print(f"  finish_reason: {data['choices'][0].get('finish_reason')}")

# 测试 2: Ollama 原生 API
print("\n=== 测试 2: Ollama 原生 API ===")
r2 = requests.post(
    'http://localhost:11434/api/chat',
    json={
        'model': 'qwen3:8b',
        'messages': [{'role': 'user', 'content': '2+2等于几？直接说答案'}],
        'stream': False,
        'options': {
            'num_predict': 100,
        }
    },
    timeout=30
)
data2 = r2.json()
msg2 = data2.get('message', {})
print(f"  thinking: {len(msg2.get('thinking', ''))}字")
print(f"  回答: {len(msg2.get('content', ''))}字 - {msg2.get('content', '')[:50]}")

# 测试 3: Ollama 原生 - 试试关闭 thinking
print("\n=== 测试 3: Ollama 原生 - 各种参数 ===")
test_params = [
    ("默认", {}),
    ("num_ctx=2048", {"num_ctx": 2048}),
]

for name, opts in test_params:
    start = time.time()
    r = requests.post(
        'http://localhost:11434/api/chat',
        json={
            'model': 'qwen3:8b',
            'messages': [{'role': 'user', 'content': '2+2等于几？直接说答案'}],
            'stream': False,
            'options': {'num_predict': 100, **opts}
        },
        timeout=30
    )
    elapsed = time.time() - start
    data = r.json()
    msg = data.get('message', {})
    thinking_len = len(msg.get('thinking', ''))
    content_len = len(msg.get('content', ''))
    print(f"  {name}: {elapsed:.1f}s, thinking={thinking_len}字, 回答={content_len}字")

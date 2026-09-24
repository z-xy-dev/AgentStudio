"""并发边界扫描：找没加锁的共享状态读写（webapp/ + agent/）"""
import os
import re
import sys

ROOT = r"C:/Users/ZXY/Desktop/AgentStudio"

# 共享状态模块（state.py / runstate.py / embeddings.py / ...）
SHARED_FILES = [
    "webapp/state.py",
    "webapp/routes_chat.py",
    "webapp/routes_notify.py",
    "webapp/routes_automation.py",
    "agent/runstate.py",
    "agent/embeddings.py",
    "agent/embedding_ledger.py",
    "agent/usage_store.py",
    "agent/tool_archive.py",
    "agent/observability.py",
    "agent/harness.py",
    "agent/substate.py",
    "agent/workflow.py",
    "agent/repomap.py",
    "agent/billing.py",
    "agent/fs_access.py",
    "agent/wechat_bridge.py",
    "agent/wechat_session.py",
    "agent/wechat_backend.py",
    "agent/mcp_client.py",
]

# 全局变量名（共享状态标识）
GLOBAL_NAMES = [
    "ACTIVE_TURNS", "BG_TURNS", "ABORT", "INJECT", "PENDING", "NOTIFY_QUEUES",
    "NOTIFY_LOCK", "PLAN_APPROVAL", "S", "_ACTIVE", "TOOL_CALLS",
    "_build_lock", "_BACKEND_LOCK", "_lock", "_LOCK", "_TOK_POOL_LOCK",
    "_SYM_CACHE_LOCK", "_SECRET_VALUE_LOCK", "_seen_lock", "_rate_lock",
    "_PENDING_LOCK", "BG_TASKS", "_RUNS", "_usage_lock", "_TOK_POOL",
    "_tool_call_counter", "_cache", "_stats", "_data", "_state",
]


def scan():
    issues = []
    for rel in SHARED_FILES:
        fp = os.path.join(ROOT, rel)
        if not os.path.exists(fp):
            continue
        with open(fp, 'r', encoding='utf-8') as f:
            content = f.read()
        lines = content.split('\n')

        # 简化：找 GLOBAL_NAMES 的索引/赋值，且前后 5 行没有 with _LOCK 或 threading.Lock
        for i, line in enumerate(lines):
            for name in GLOBAL_NAMES:
                # 匹配：NAME[...] 或 NAME.attr = 或 NAME.append 等写操作
                if re.search(rf'\b{re.escape(name)}\s*[\[\.]', line) and '=' in line:
                    # 排除 dict.get / dict.items 等读
                    if re.search(rf'\b{re.escape(name)}\.(get|items|values|keys|copy)\s*\(', line):
                        continue
                    # 检查前后 5 行
                    nearby = '\n'.join(lines[max(0, i-5):min(len(lines), i+5)])
                    has_lock = ('_LOCK' in nearby.upper().replace('NOTIFY_LOCK', 'X')
                                or 'threading.Lock' in nearby or 'with _' in nearby)
                    if not has_lock:
                        # 排除显然不是锁的（如 docstring 注释）
                        stripped = line.strip()
                        if stripped.startswith('#') or stripped.startswith('"""'):
                            continue
                        issues.append((rel, i+1, name, stripped[:120]))
    return issues


issues = scan()
print(f"扫描 {len(SHARED_FILES)} 个文件，发现 {len(issues)} 处潜在未保护读写")
for rel, ln, name, line in issues[:30]:
    print(f"  {rel}:{ln}  [{name}]  {line}")
print(f"\n（注：这是粗扫，会包含注释和良性代码，需要人工 review）")
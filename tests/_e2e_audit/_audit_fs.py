"""审计所有 agent/webapp 读盘操作是否走闸门"""
import re
import os
import sys

sys.path.insert(0, '.')

files = []
for root in ['agent', 'webapp']:
    for r, _, fs in os.walk(root):
        for f in fs:
            if f.endswith('.py'):
                files.append(os.path.join(r, f))

print(f'扫描 {len(files)} 个模块')

# 敏感关键词 - 直接对照 fs_access.py 的 DENY_NAMES
SENS = [
    r'\.env',
    r'\.ssh',
    r'id_rsa',
    r'id_ed25519',
    r'authorized_keys',
    r'\.aws/credentials',
    r'\.netrc',
    r'config\.json',  # 配置里可能含 key
    r'\.git/config',
    r'\.gitignore',
    r'password',
    r'secret',
]

# 收集所有文件读操作
hits = []
for fp in files:
    try:
        with open(fp, 'r', encoding='utf-8') as f:
            content = f.read()
    except Exception:
        continue
    for i, line in enumerate(content.splitlines(), 1):
        # 排除注释
        stripped = line.strip()
        if stripped.startswith('#'):
            continue
        for pat in SENS:
            if re.search(pat, line, re.IGNORECASE):
                # 文件读操作特征
                is_read = bool(re.search(r'\bopen\s*\(|\.read_text|\.read_bytes|json\.load\(|Path\(', line))
                is_write = bool(re.search(r'\bopen\s*\(.*["\']w["\']', line))
                if not is_read and not is_write:
                    continue
                hits.append((fp, i, is_read, line.strip()[:140]))

print(f'\n找到 {len(hits)} 个敏感文件路径操作')
for h in hits[:50]:
    op = 'READ' if h[2] else 'WRITE'
    print(f'  [{op}] {h[0]}:{h[1]}\n    {h[3]}')
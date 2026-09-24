"""前端 JS 静态扫描 — 找高风险模式（XSS / eval / 错误吞掉 / 状态异常）"""
import os
import re
import sys

JS_DIR = sys.argv[1] if len(sys.argv) > 1 else r"C:/Users/ZXY/Desktop/AgentStudio/static/js"

suspicious_patterns = [
    # XSS 风险：innerHTML / outerHTML / insertAdjacentHTML 拼接用户输入
    (r'innerHTML\s*=\s*[^;]*\$', 'innerHTML 含模板字符串插值'),
    (r'innerHTML\s*=\s*[^;]*\+\s*[a-z]', 'innerHTML 含字符串拼接'),
    (r'insertAdjacentHTML\s*\(', 'insertAdjacentHTML'),
    # eval / Function 构造器
    (r'\beval\s*\(', 'eval() 调用'),
    (r'new\s+Function\s*\(', 'new Function()'),
    # 错误吞掉：catch {} 没做处理
    (r'catch\s*\([^)]*\)\s*\{\s*\}', 'catch {} 静默吞错'),
    (r'catch\s*\([^)]*\)\s*\{[^}]{0,40}\}', 'catch 仅做小操作'),
    # setTimeout 字符串（误用）
    (r'setTimeout\s*\(\s*["\']', 'setTimeout 字符串参数'),
    # 直接写入脚本
    (r'document\.write\s*\(', 'document.write'),
]

files = []
for r,_, fn in os.walk(JS_DIR):
    for f in fn:
        if f.endswith('.js'):
            files.append(os.path.join(r, f))

print(f"扫描 {len(files)} 个 JS 文件\n")

# 按类别收集
findings = {}
for fp in files:
    with open(fp, 'r', encoding='utf-8') as f:
        content = f.read()
    rel = os.path.relpath(fp, JS_DIR)
    for pat, desc in suspicious_patterns:
        matches = list(re.finditer(pat, content, re.MULTILINE))
        for m in matches:
            line_no = content[:m.start()].count('\n') + 1
            line = content.splitlines()[line_no - 1].strip()[:100]
            findings.setdefault(desc, []).append((rel, line_no, line))

# 输出 top findings
total = sum(len(v) for v in findings.values())
print(f"命中 {total} 条\n")
for desc, items in sorted(findings.items(), key=lambda x: -len(x[1])):
    print(f"=== {desc} ({len(items)} 处) ===")
    for fp, ln, line in items[:5]:
        print(f"  {fp}:{ln}  {line}")
    if len(items) > 5:
        print(f"  ... +{len(items) - 5} more")
    print()
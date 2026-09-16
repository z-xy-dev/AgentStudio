// 内置代码编辑器 / Cmd+K 文件快速打开 —— 纯函数回归测试
// 从 static/js/app.js 抽取真实函数源码运行（不是副本）。
// 运行： NODE_PATH=<含 jsdom 的 node_modules 目录> \
//        node _test_editor.js
'use strict';
const fs = require('fs');
const path = require('path');

const APP = path.join(__dirname, '..', 'static', 'js', 'app.js');
const src = fs.readFileSync(APP, 'utf8');

function extractFn(name) {
  const re = new RegExp('(^|\\n)function ' + name + '\\s*\\(');
  const m = re.exec(src);
  if (!m) throw new Error('函数未找到: ' + name);
  const start = m.index + (m[1] ? 1 : 0);
  let i = src.indexOf('{', src.indexOf('(', start));
  let depth = 0, inStr = null, inLine = false, inBlock = false, j = i;
  for (; j < src.length; j += 1) {
    const c = src[j], n = src[j + 1];
    if (inLine) { if (c === '\n') inLine = false; continue; }
    if (inBlock) { if (c === '*' && n === '/') { inBlock = false; j += 1; } continue; }
    if (inStr) { if (c === '\\') { j += 1; continue; } if (c === inStr) inStr = null; continue; }
    if (c === '/' && n === '/') { inLine = true; j += 1; continue; }
    if (c === '/' && n === '*') { inBlock = true; j += 1; continue; }
    if (c === '"' || c === "'" || c === '`') { inStr = c; continue; }
    if (c === '{') depth += 1;
    else if (c === '}') { depth -= 1; if (depth === 0) { j += 1; break; } }
  }
  return src.slice(start, j);
}

const FNS = ['langFromExt', 'flattenTree'];
const fnsSrc = FNS.map(extractFn).join('\n\n');
const factory = new Function(fnsSrc + '\n\nreturn { ' + FNS.join(', ') + ' };');
const { langFromExt, flattenTree } = factory();

let pass = 0, fail = 0;
const out = [];
function ok(name, cond, extra) {
  if (cond) { pass += 1; out.push('  ✅ ' + name); }
  else { fail += 1; out.push('  ❌ ' + name + (extra ? '  → ' + extra : '')); }
}

// ==================== A. langFromExt 语言推断 ====================
out.push('\n[A] 扩展名 → CodeMirror 语言');
{
  const cases = {
    'a.js': 'javascript', 'a.jsx': 'javascript', 'a.mjs': 'javascript', 'a.cjs': 'javascript',
    'a.ts': 'typescript', 'a.tsx': 'typescript',
    'a.py': 'python', 'a.pyw': 'python',
    'a.html': 'html', 'a.htm': 'html',
    'a.css': 'css', 'a.scss': 'css', 'a.less': 'css',
    'a.json': 'json',
    'a.md': 'markdown', 'a.markdown': 'markdown',
    'a.sql': 'sql',
    'a.c': 'cpp', 'a.h': 'cpp', 'a.cc': 'cpp', 'a.cpp': 'cpp', 'a.cxx': 'cpp', 'a.hpp': 'cpp',
  };
  let allOk = true, firstBad = '';
  Object.keys(cases).forEach(k => {
    const got = langFromExt(k);
    if (got !== cases[k]) { allOk = false; firstBad = k + '→' + got + '(期望' + cases[k] + ')'; }
  });
  ok('A1 常见扩展名推断正确', allOk, firstBad);

  ok('A2 未知扩展名 → null', langFromExt('notes.txt') === null);
  ok('A3 无扩展名 → null', langFromExt('Makefile') === null);
  ok('A4 大小写不敏感（.PY）', langFromExt('X.PY') === 'python');
  ok('A5 点文件无扩展 → null', langFromExt('.env') === null);
}

// ==================== B. flattenTree 文件树扁平化 ====================
out.push('\n[B] 文件树扁平化（Cmd+K 快速打开）');
{
  const tree = [
    { path: 'src', name: 'src', dir: true, children: [
      { path: 'src/a.js', name: 'a.js', dir: false },
      { path: 'src/sub', name: 'sub', dir: true, children: [
        { path: 'src/sub/b.py', name: 'b.py', dir: false },
      ] },
    ] },
    { path: 'README.md', name: 'README.md', dir: false },
  ];
  const flat = flattenTree(tree);
  const paths = flat.map(n => n.path);
  ok('B1 所有节点（含目录）都被摊平', paths.length === 5, 'len=' + paths.length);
  ok('B2 嵌套文件被包含', paths.includes('src/sub/b.py'));
  ok('B3 顶层文件被包含', paths.includes('README.md'));
  ok('B4 目录节点被保留（供后续过滤 dir 用）', flat.some(n => n.dir && n.path === 'src'));

  const filesOnly = flat.filter(n => !n.dir).map(n => n.path);
  ok('B5 过滤 dir 后得到纯文件列表', filesOnly.length === 3 && filesOnly.includes('src/a.js'));
  ok('B6 空树不报错', flattenTree([]).length === 0);
  ok('B7 无 children 的节点安全', flattenTree([{ path: 'x', name: 'x', dir: false }]).length === 1);
}

console.log('内置代码编辑器 / Cmd+K 文件快速打开 —— 回归测试');
out.forEach((l) => console.log(l));
console.log(`\n结果: ${pass} 通过 / ${fail} 失败`);
process.exit(fail ? 1 : 0);

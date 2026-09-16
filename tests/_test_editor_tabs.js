// 内置编辑器多标签（v24）+ AI 改选区 —— 纯函数回归测试
// 从 static/js/app.js 抽取真实函数源码运行（不是副本）。
// 运行： NODE_PATH=<含 jsdom 的 node_modules 目录> node _test_editor_tabs.js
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

const FNS = ['tabIdForPath', 'tabsOpenOrActivate', 'tabsCloseOne', 'buildAiEditPrompt'];
const fnsSrc = FNS.map(extractFn).join('\n\n');
const factory = new Function(fnsSrc + '\n\nreturn { ' + FNS.join(', ') + ' };');
const { tabIdForPath, tabsOpenOrActivate, tabsCloseOne, buildAiEditPrompt } = factory();

let pass = 0, fail = 0;
const out = [];
function ok(name, cond, extra) {
  if (cond) { pass += 1; out.push('  ✅ ' + name); }
  else { fail += 1; out.push('  ❌ ' + name + (extra ? '  → ' + extra : '')); }
}

// ==================== A. tabIdForPath ====================
out.push('\n[A] 标签 id 生成');
ok('A1 带路径前缀', tabIdForPath('src/a.js') === 'tab:src/a.js');
ok('A2 稳定（同输入同输出）', tabIdForPath('x') === tabIdForPath('x'));

// ==================== B. tabsOpenOrActivate ====================
out.push('\n[B] 打开 / 激活标签（纯函数）');
{
  const r1 = tabsOpenOrActivate([], 'src/a.js', 'PROJ');
  ok('B1 首个标签 isNew=true', r1.isNew === true, 'isNew=' + r1.isNew);
  ok('B2 首个标签 activeId 正确', r1.activeId === 'tab:src/a.js', r1.activeId);
  ok('B3 标签数为 1', r1.tabs.length === 1, 'len=' + r1.tabs.length);
  const t0 = r1.tabs[0];
  ok('B4 标签携带 path/projectDir', t0.path === 'src/a.js' && t0.projectDir === 'PROJ');

  // 重新打开同一路径：应只激活、不新增、保留已存内容
  t0.content = 'hello world';
  t0.dirty = true;
  const r2 = tabsOpenOrActivate(r1.tabs, 'src/a.js', 'PROJ');
  ok('B5 同名路径不再新增', r2.isNew === false && r2.tabs.length === 1, 'len=' + r2.tabs.length);
  ok('B6 重新打开保留内存正文', r2.tabs[0].content === 'hello world');
  ok('B7 重新打开保留 dirty 标记', r2.tabs[0].dirty === true);
  ok('B8 激活 id 不变', r2.activeId === 'tab:src/a.js');

  // 打开第二个不同路径
  const r3 = tabsOpenOrActivate(r2.tabs, 'src/b.py', 'PROJ');
  ok('B9 第二个标签 isNew=true', r3.isNew === true);
  ok('B10 标签数增到 2', r3.tabs.length === 2, 'len=' + r3.tabs.length);
  ok('B11 激活切到新标签', r3.activeId === 'tab:src/b.py', r3.activeId);
  ok('B12 不同路径 id 不同', tabIdForPath('src/a.js') !== tabIdForPath('src/b.py'));
  ok('B13 旧标签内容未被新开覆盖', r3.tabs[0].content === 'hello world');
}

// ==================== C. tabsCloseOne ====================
out.push('\n[C] 关闭标签（纯函数）');
{
  let tabs = [];
  ['a.js', 'b.js', 'c.js'].forEach(p => { tabs = tabsOpenOrActivate(tabs, p, 'PROJ').tabs; });
  ok('C0 准备 3 个标签', tabs.length === 3);

  // 关闭非激活标签（关 c，激活在 a）
  const r1 = tabsCloseOne(tabs, 'tab:a.js', 'tab:c.js');
  ok('C1 关闭非激活：激活不变', r1.activeId === 'tab:a.js', r1.activeId);
  ok('C2 关闭非激活：标签数 -1', r1.tabs.length === 2, 'len=' + r1.tabs.length);
  ok('C3 关闭非激活：被关的已移除', !r1.tabs.some(t => t.id === 'tab:c.js'));

  // 关闭中间的激活标签（b 在索引1），激活应回退到前一个（a）
  const mid = tabsCloseOne(tabs, 'tab:b.js', 'tab:b.js');
  ok('C4 关闭激活(中间)：回退到前一个', mid.activeId === 'tab:a.js', mid.activeId);
  ok('C5 关闭激活(中间)：标签数 -1', mid.tabs.length === 2, 'len=' + mid.tabs.length);

  // 关闭第一个（索引0）激活标签，激活应到新的第一个
  const first = tabsCloseOne(tabs, 'tab:a.js', 'tab:a.js');
  ok('C6 关闭激活(首)：激活到新首', first.activeId === 'tab:b.js', first.activeId);

  // 关闭最后一个剩余标签 → 清空
  let solo = tabsOpenOrActivate([], 'only.js', 'PROJ');
  const last = tabsCloseOne(solo.tabs, solo.activeId, solo.activeId);
  ok('C7 关闭最后一个 → activeId=null', last.activeId === null);
  ok('C8 关闭最后一个 → 标签空', last.tabs.length === 0);

  // 关闭不存在的 id → 原样返回
  const noop = tabsCloseOne(tabs, 'tab:a.js', 'tab:ghost.js');
  ok('C9 关闭不存在 id → 不变', noop.tabs.length === 3 && noop.activeId === 'tab:a.js');
}

// ==================== D. buildAiEditPrompt ====================
out.push('\n[D] AI 改选区提示词构造（纯函数）');
{
  const p = buildAiEditPrompt('src/a.js', 'const x = 1;');
  ok('D1 以 /fix 开头', p.startsWith('/fix'), p.slice(0, 8));
  ok('D2 含文件路径', p.includes('src/a.js'));
  ok('D3 含选区代码片段', p.includes('const x = 1;'));
  ok('D4 选区别在 ``` 围栏内', p.includes('```\nconst x = 1;\n```'));
  ok('D5 含「修改要求」引导语', p.includes('修改要求'));
  // 特殊字符不应破坏结构
  const p2 = buildAiEditPrompt('a.js', 'if (a < b && b > c) { /* "x" */ }');
  ok('D6 含特殊字符的选区仍完整保留', p2.includes('if (a < b && b > c) { /* "x" */ }'));
}

console.log('内置编辑器多标签（v24）+ AI 改选区 —— 回归测试');
out.forEach((l) => console.log(l));
console.log(`\n结果: ${pass} 通过 / ${fail} 失败`);
process.exit(fail ? 1 : 0);

// 「打开文件」卡片内嵌思考流 —— 回归测试
// 从 static/js/app.js 抽取真实函数源码运行（不是副本），改了真代码测试自动跟上。
// 运行： NODE_PATH=<含 jsdom 的 node_modules 目录> \
//        node _test_file_chips.js
'use strict';
const fs = require('fs');
const path = require('path');

const APP = path.join(__dirname, '..', 'static', 'js', 'app.js');
const src = fs.readFileSync(APP, 'utf8');

// ---------- 抽取真实函数 ----------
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

const FNS = ['normalizePath', 'fileRank', 'setFileEntry', 'updateFilesFromTool',
  'renderFileChips', 'buildNarrationFlow', 'buildInner'];
const fnsSrc = FNS.map(extractFn).join('\n\n');
// app.js 里的模块级 const 抽不到，这里补齐（必须与 app.js 保持一致）
const PRELUDE = [
  'const FILE_KIND_RANK = { search: 0, read: 1, exec: 2, edit: 3 };',
  'const FC_ICON = { read: "\u{1F4C4}", edit: "\u{270F}️", exec: "\u{1F5A5}️", search: "\u{1F50D}" };',
].join('\n');

let pass = 0, fail = 0;
const out = [];
function ok(name, cond, extra) {
  if (cond) { pass += 1; out.push('  ✅ ' + name); }
  else { fail += 1; out.push('  ❌ ' + name + (extra ? '  → ' + extra : '')); }
}

// ---------- 依赖桩 ----------
function escapeHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
// buildInner 的所有子渲染器都打成可定位的标记，用来断言"文件卡片出现在哪个位置"
const STUBS = {
  renderBubbleStatusBar: () => '[bar]',
  renderBigThinking: () => '[bigthink]',
  renderThinkingBlock: () => '[think]',
  renderActivityList: () => '[acts]',
  renderTool: (t) => '[tool:' + (t && t.tool_id) + ']',
  renderInlineDiffs: () => '[diffs]',
  renderInlineLint: () => '[lint]',
  renderInlineTodos: () => '[todos]',
  renderMarkdown: (c) => '[md:' + String(c || '').slice(0, 8) + ']',
  renderImages: () => '[imgs]',
};

const factory = new Function(
  'escapeHtml', 'renderBubbleStatusBar', 'renderBigThinking', 'renderThinkingBlock',
  'renderActivityList', 'renderTool', 'renderInlineDiffs', 'renderInlineLint',
  'renderInlineTodos', 'renderMarkdown', 'renderImages',
  PRELUDE + '\n' + fnsSrc + '\n\nreturn { '
  + FNS.concat(['escapeHtml']).join(', ') + ' };');
const api = factory(escapeHtml, STUBS.renderBubbleStatusBar, STUBS.renderBigThinking,
  STUBS.renderThinkingBlock, STUBS.renderActivityList, STUBS.renderTool,
  STUBS.renderInlineDiffs, STUBS.renderInlineLint, STUBS.renderInlineTodos,
  STUBS.renderMarkdown, STUBS.renderImages);
const { setFileEntry, updateFilesFromTool, renderFileChips, buildNarrationFlow, buildInner } = api;

// ==================== A. setFileEntry 的 toolId 归属 ====================
out.push('\n[A] 文件条目归属：只记第一次打开它的工具调用');
{
  const files = {};
  setFileEntry(files, 'a.py', 'read', 'done', null, null, null, 't1');
  ok('A1 新建时记下 toolId', files['a.py'].toolId === 't1', 'toolId=' + files['a.py'].toolId);

  setFileEntry(files, 'a.py', 'edit', 'done', '3→5', '+2', null, 't9');
  ok('A2 read→edit 升级后 kind 变 edit', files['a.py'].kind === 'edit');
  ok('A2 ★升级不改归属（卡片不会从"第一次读到"跳到"最后改到"）',
    files['a.py'].toolId === 't1', 'toolId=' + files['a.py'].toolId);

  setFileEntry(files, 'a.py', 'read', 'done', null, null, null, 't9');
  ok('A3 低等级不覆盖高等级（edit 不会被 read 打回）', files['a.py'].kind === 'edit');

  const f2 = {};
  setFileEntry(f2, 'b.py', 'search', 'done', null, null, null, 't1');
  setFileEntry(f2, 'b.py', 'exec', 'done', null, null, null, 't7');
  ok('A4 search→exec 覆盖升级时仍保留原归属', f2['b.py'].toolId === 't1',
    'toolId=' + f2['b.py'].toolId);

  const f3 = {};
  setFileEntry(f3, 'c.py', 'read', 'done', null, null, null);
  ok('A5 不传 toolId 时归属为 null（走兜底组）', f3['c.py'].toolId === null);
}

// ==================== B. updateFilesFromTool 打标 ====================
out.push('\n[B] 工具事件解析时带上 tool_id');
{
  const m = { files: {} };
  updateFilesFromTool(m, { name: 'Read', input: { path: 'src/app.py' }, status: 'done', output: '' }, null, 'tid-1');
  ok('B1 Read 事件 → 条目带 toolId', m.files['src/app.py'].toolId === 'tid-1');
  ok('B1 路径已规范化（反斜杠转正斜杠）', 'src/app.py' in m.files);

  const m2 = { files: {} };
  updateFilesFromTool(m2, {
    name: 'Grep', input: { pattern: 'foo' }, status: 'done',
    output: 'x/y.py:12: foo\nz/w.py:3: foo',
  }, null, 'tid-2');
  const keys = Object.keys(m2.files);
  ok('B2 Grep 多命中 → 全部记到同一 toolId',
    keys.length === 2 && keys.every((k) => m2.files[k].toolId === 'tid-2'),
    JSON.stringify(keys));

  const m3 = { files: {} };
  updateFilesFromTool(m3, { name: 'Bash', input: { command: 'echo hi > out.txt' }, status: 'done', output: '' }, null, 'tid-3');
  ok('B3 Bash 重定向目标也被记录', m3.files['out.txt'] && m3.files['out.txt'].toolId === 'tid-3');

  // B4/B5：终端输出里"随便一个词"不该被当成文件（否则面板/卡片会被噪音刷满）
  const m4 = { files: {} };
  updateFilesFromTool(m4, {
    name: 'Bash', input: { command: 'netstat -ano | findstr LISTENING' }, status: 'done',
    output: [
      '200 /api/health',
      'Unexpected token in src/App.tsx',
      '/bank /chat /practice',
      'src/App.tsx:12: error TS1005',
      'dist/assets/index-DZh2QBF2.css  12345',
    ].join('\n'),
  }, null, 'tid-4');
  const k4 = Object.keys(m4.files);
  ok('B4 带扩展名/目录分隔符的真实路径被保留',
    k4.includes('src/App.tsx') && k4.includes('dist/assets/index-DZh2QBF2.css'),
    JSON.stringify(k4));
  ok('B5 纯词噪音（200 / Unexpected）与路由名（/bank）都没有被当成文件',
    !k4.includes('200') && !k4.includes('Unexpected') && !k4.includes('bank') && !k4.includes('chat'),
    JSON.stringify(k4));

  // B5b: 带 ANSI 颜色码的输出行（vite build）要剥掉控制字符再当路径；diff 行首标记不算路径
  const m4b = { files: {} };
  updateFilesFromTool(m4b, {
    name: 'Bash', input: { command: 'npx vite build' }, status: 'done',
    output: [
      '\u001b[2mdist/\u001b[22m\u001b[36massets/PersonaHub-xHvX2K8l.js\u001b[39m   12.3 kB',
      '+/* styles */',
      '-/* old */',
    ].join('\n'),
  }, null, 'tid-4b');
  const k4b = Object.keys(m4b.files);
  ok('B5b ANSI 颜色码被剥掉、文件名干净',
    k4b.includes('dist/assets/PersonaHub-xHvX2K8l.js')
    && !k4b.some((k) => k.indexOf('\u001b') >= 0), JSON.stringify(k4b));
  ok('B5c diff 行首标记（+/* · -/*）没有被当成文件',
    !k4b.some((k) => k.startsWith('+') || k.startsWith('-')), JSON.stringify(k4b));

  // B6：`rm -rf path` 的第一个参数是 flag，不是文件
  const m5 = { files: {} };
  updateFilesFromTool(m5, {
    name: 'Bash', input: { command: 'rm -rf build' }, status: 'done', output: '',
  }, null, 'tid-5');
  ok('B6 选项不被当成文件名', !Object.keys(m5.files).includes('-rf'),
    JSON.stringify(Object.keys(m5.files)));
}

// ==================== C. renderFileChips 渲染 ====================
out.push('\n[C] 文件卡片渲染');
{
  const files = {};
  setFileEntry(files, 'a.py', 'read', 'done', null, null, null, 't1');
  setFileEntry(files, 'b.py', 'read', 'done', null, null, null, 't2');
  setFileEntry(files, 'a.py', 'edit', 'done', '3→5', '+2', null, 't2');
  setFileEntry(files, 'z.py', 'read', 'done', null, null, null, null);

  const c1 = renderFileChips(files, 't1', null);
  ok('C1 只渲染属于该工具的卡片', c1.includes('a.py') && !c1.includes('b.py'));
  const c2 = renderFileChips(files, 't2', null);
  ok('C2 另一工具的卡片里是 b.py（a.py 归属仍在 t1）',
    c2.includes('b.py') && !c2.includes('>a.py<'));
  const c0 = renderFileChips(files, null, null);
  ok('C3 无归属的文件走兜底组', c0.includes('z.py'));

  const files2 = {};
  setFileEntry(files2, 'x/y/one.py', 'read', 'done', null, null, null, 't1');
  setFileEntry(files2, 'x/y/two.py', 'read', 'done', null, null, null, 't1');
  const c = renderFileChips(files2, 't1', null);
  ok('C4 同组内保持"打开顺序"（先 one 后 two）',
    c.indexOf('one.py') < c.indexOf('two.py'));

  const files3 = {};
  setFileEntry(files3, 'e.py', 'edit', 'done', '3→5', '+2', null, 't1');
  ok('C5 编辑过的文件显示 +2', renderFileChips(files3, 't1', null).includes('>+2<'));
  ok('C5 编辑卡片可点击（带 data-file-chip）',
    renderFileChips(files3, 't1', null).includes('is-clickable'));

  const files4 = {};
  setFileEntry(files4, '<script>alert(1)</script>.py', 'read', 'done', null, null, null, 't1');
  const c4 = renderFileChips(files4, 't1', null);
  ok('C6 恶意文件名被转义（不引入 XSS）',
    !c4.includes('<script>') && c4.includes('&lt;script&gt;'));

  ok('C7 files 为空 → 返回空串（不渲染空壳）', renderFileChips({}, 't1', null) === '');
  ok('C8 files 为 undefined → 返回空串', renderFileChips(undefined, 't1', null) === '');
}

// ==================== D. buildInner 中的位置 ====================
out.push('\n[D] 卡片确实嵌在思考流里，而不是堆在末尾');
{
  const msg = {
    role: 'assistant', _ts: 123, _phase: 'done', content: '正文',
    thinking: '', tools: [
      { tool_id: 't1', name: 'Read', status: 'done', input: {}, output: '' },
      { tool_id: 't2', name: 'Read', status: 'done', input: {}, output: '' },
    ],
    files: {},
  };
  setFileEntry(msg.files, 'a.py', 'read', 'done', null, null, null, 't1');
  setFileEntry(msg.files, 'b.py', 'read', 'done', null, null, null, 't2');
  const html = buildInner(msg);
  const iT1 = html.indexOf('[tool:t1]');
  const iT2 = html.indexOf('[tool:t2]');
  const iA = html.indexOf('a.py');
  const iB = html.indexOf('b.py');
  const iMd = html.indexOf('[md:');
  ok('D1 a.py 紧跟在 t1 之后', iT1 < iA && iA < iT2, `t1=${iT1} a=${iA} t2=${iT2}`);
  ok('D2 b.py 紧跟在 t2 之后', iT2 < iB && iB < iMd, `t2=${iT2} b=${iB} md=${iMd}`);
  ok('D3 文件卡片在正文之前（不是统一堆在回答末尾）', iA < iMd && iB < iMd);

  // running 中的工具：卡片不渲染，但它已打开的文件要显示
  const msg2 = {
    role: 'assistant', _ts: 124, _phase: 'working', content: '',
    thinking: '', tools: [{ tool_id: 'r1', name: 'Read', status: 'running', input: {}, output: '' }],
    files: {},
  };
  setFileEntry(msg2.files, 'c.py', 'read', 'running', null, null, null, 'r1');
  const h2 = buildInner(msg2);
  ok('D4 running 工具不渲染卡片', !h2.includes('[tool:r1]'));
  ok('D4 但它已打开的文件仍显示', h2.includes('c.py'));

  // 只有文件、没有工具（旧会话数据）
  const msg3 = { role: 'assistant', _ts: 125, _phase: 'done', content: 'ok', thinking: '', tools: [], files: {} };
  setFileEntry(msg3.files, 'old.py', 'read', 'done', null, null, null, null);
  ok('D5 无工具但有文件时兜底渲染', buildInner(msg3).includes('old.py'));

  // 无文件时不产生空壳
  const msg4 = { role: 'assistant', _ts: 126, _phase: 'done', content: 'ok', thinking: '', tools: [], files: {} };
  ok('D6 没有文件时输出里不出现 file-chips', !buildInner(msg4).includes('file-chips'));
}

console.log('「打开文件」卡片内嵌思考流 —— 回归测试');
out.forEach((l) => console.log(l));
console.log(`\n结果: ${pass} 通过 / ${fail} 失败`);
process.exit(fail ? 1 : 0);

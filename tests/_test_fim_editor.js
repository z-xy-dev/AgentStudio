// 编辑器 ghost 补全 FIM 化回归测试：fetchEditorGhost 必须带上光标后文（suffix）
// 方法同 _test_render_reuse.js：抽取 static/js/app.js 真实函数源码 + 桩运行。
// 语义注意：CM6 的 sel.empty === true 表示"光标（无选区）"——只有此时才预测。
// 运行： node tests/_test_fim_editor.js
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

const fnsSrc = extractFn('fetchEditorGhost');

let pass = 0, fail = 0;
const out = [];
function ok(name, cond, extra) {
  if (cond) { pass += 1; out.push('  ✅ ' + name); }
  else { fail += 1; out.push('  ❌ ' + name + (extra ? '  → ' + extra : '')); }
}

// 运行一次 fetchEditorGhost，捕获请求。selEmpty=true 表示光标（无选区）。
function runOnce({ doc, head, selEmpty = true, tabComplete = true, completion = 'GHOST' }) {
  const calls = [];
  const cmView = {
    state: {
      doc: { length: doc.length, sliceString: (a, b) => doc.slice(a, b) },
      selection: { main: { empty: selEmpty, head } },
      field: () => ({ text: '', pos: 0 }),
    },
    dispatch: () => {},
  };
  const factory = new Function(
    'cmView', 'state', '_edGhostKit', 'fetch',
    `let _edGhostSeq = 0; let _edGhostTimer = null;
     ${fnsSrc}
     return { fetchEditorGhost };`
  );
  const { fetchEditorGhost } = factory(cmView, { tabComplete },
    { effect: { of: (v) => ({ __ghost: v }) }, field: {} },
    (url, opts) => {
      calls.push({ url, opts });
      return Promise.resolve({ json: () => Promise.resolve({ completion }) });
    });
  fetchEditorGhost();
  return calls;
}

const DOC = 'def add(a, b):\n    re\n\nprint(add(1, 2))\n# end of file';
const HEAD = DOC.indexOf('    re') + 7;   // 光标停在 "re" 之后（函数体中间）

out.push('\n[F] 编辑器 ghost 请求体（FIM 化）');
{
  const calls = runOnce({ doc: DOC, head: HEAD });
  ok('F1 只发一次请求', calls.length === 1, 'calls=' + calls.length);
  if (calls.length === 1) {
    ok('F2 请求路径是 /api/complete', calls[0].url === '/api/complete', calls[0].url);
    const body = JSON.parse(calls[0].opts.body);
    ok('F3 text 是光标前文', body.text === DOC.slice(0, HEAD), JSON.stringify(body.text));
    ok('F4 suffix 是光标后文（FIM 关键）', body.suffix === DOC.slice(HEAD), JSON.stringify(body.suffix));
  }
  ok('F5 后文超 2000 字符截断', (() => {
    const head = 30;
    const longDoc = 'x'.repeat(head) + 'y'.repeat(5000);
    const c2 = runOnce({ doc: longDoc, head });
    return c2.length === 1 && JSON.parse(c2[0].opts.body).suffix.length === 2000;
  })());
}

out.push('\n[F] 不该发请求的场景');
{
  const doc = 'aaaaaaaabbbbccccdddd';
  ok('F6 光标太短（<8）不请求', runOnce({ doc, head: 5 }).length === 0);
  ok('F7 有选区（empty=false）不请求',
    runOnce({ doc, head: 10, selEmpty: false }).length === 0);
  ok('F8 tab_complete 关闭不请求',
    runOnce({ doc, head: 10, tabComplete: false }).length === 0);
}

out.push('\n[F] 源码级断言');
ok('F9 fetchEditorGhost 源码里有 suffix 上行', /suffix/.test(fnsSrc));
ok('F10 请求体同时带 text 与 suffix',
  /text: before, suffix: after/.test(fnsSrc));

// ---------- 输出 ----------
console.log('编辑器 ghost FIM 化回归测试（源码抽取 + 桩）');
out.forEach((l) => console.log(l));
console.log(`\n结果: ${pass} 通过 / ${fail} 失败`);
process.exit(fail ? 1 : 0);

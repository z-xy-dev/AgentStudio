// 长会话窗口化渲染回归测试（_histPage / _histCount / _loadMoreHistory）
// 方法同 _test_render_reuse.js：从 static/js/app.js 抽取真实函数源码 + 最小 DOM 桩。
// 运行： node tests/_test_windowing.js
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

const FNS = ['_rowKey', '_rowMatches', '_makeRow', '_appendMessageRow', 'clearMessages',
  '_buildFallbackRow', 'renderAll', '_loadMoreHistory'];
const fnsSrc = FNS.map(extractFn).join('\n\n');
const PRELUDE = 'const _rowOf = new WeakMap();\nconst _renderStats = { recycle: 0, rebuild: 0 };\n';

const factory = new Function(
  'document', 'el', 'state', 'buildRow', 'scrollBottom', 'console', 'window',
  'escapeHtml', 'formatTime', 'modelLabel',
  PRELUDE + fnsSrc + '\n\nreturn { _rowOf, _renderStats, renderAll, _appendMessageRow, clearMessages, _loadMoreHistory };'
);

// ---------- 最小 DOM 桩（同 _test_render_reuse.js，精简版） ----------
let classCount = 0;
class N {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.parentNode = null;
    this.className = ''; this.textContent = ''; this.dataset = {}; this.hidden = false;
    this._html = ''; this._q = new Map(); this.__root = false;
    this.scrollTop = 0;
    const set = new Set();
    this.classList = {
      add: (...a) => a.forEach((x) => set.add(x)),
      remove: (...a) => a.forEach((x) => set.delete(x)),
      contains: (x) => set.has(x),
    };
  }
  get isConnected() { let p = this; while (p) { if (p.__root) return true; p = p.parentNode; } return false; }
  get firstElementChild() { return this.children[0] || null; }
  get nextElementSibling() {
    if (!this.parentNode) return null;
    const i = this.parentNode.children.indexOf(this);
    return i < 0 ? null : (this.parentNode.children[i + 1] || null);
  }
  // 滚动容器高度桩：每行算 10px（_loadMoreHistory 靠它补 scrollTop）
  get scrollHeight() { return this.children.length * 10; }
  set innerHTML(v) { if (v === '') { this.children.forEach((c) => { c.parentNode = null; }); this.children = []; } this._html = v; }
  get innerHTML() { return this._html; }
  appendChild(c) {
    if (c.parentNode) c.parentNode.removeChild(c);
    c.parentNode = this; this.children.push(c); return c;
  }
  insertBefore(c, ref) {
    if (ref == null) return this.appendChild(c);
    const i = this.children.indexOf(ref);
    if (i < 0) throw new Error('insertBefore: 参照节点不是子节点');
    if (c === ref) return c;
    if (c.parentNode) c.parentNode.removeChild(c);
    const j = this.children.indexOf(ref);
    c.parentNode = this; this.children.splice(j, 0, c); return c;
  }
  removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) { this.children.splice(i, 1); c.parentNode = null; } return c; }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  _match(sel) { return sel.startsWith('.') && this.className.split(/\s+/).includes(sel.slice(1)); }
  _find(sel) {
    for (const c of this.children) { if (c._match(sel)) return c; const r = c._find(sel); if (r) return r; }
    return null;
  }
  querySelector(sel) {
    const hit = this._find(sel);
    if (hit) return hit;
    if (!this._q.has(sel)) {
      const stub = new N('div');
      stub.className = sel.startsWith('.') ? sel.slice(1) : '';
      this._q.set(sel, stub);
    }
    return this._q.get(sel);
  }
}

const root = new N('div'); root.__root = true;
const welcome = new N('div'); welcome.className = 'welcome-screen';
root.appendChild(welcome);
const loader = new N('div'); loader.className = 'history-loader'; loader.hidden = true;
root.appendChild(loader);
const doc = {
  getElementById: (id) => (id === 'welcomeScreen' ? welcome : (id === 'historyLoader' ? loader : null)),
  createElement: (t) => new N(t),
};
const el = { messages: root };
const state = { messages: [], streaming: false, activeMsg: null, activeRow: null, activeBubble: null };
let buildCount = 0;
function buildRow(m) {
  buildCount += 1;
  const row = new N('div');
  row.className = 'msg-row ' + (m.role || 'assistant');
  row.__msg = m;
  return row;
}
const api = factory(doc, el, state, buildRow, () => {}, console, {},
  (s) => String(s), () => 'T', (id) => id);
const { renderAll, _appendMessageRow, clearMessages, _loadMoreHistory } = api;

// ---------- 断言 ----------
let pass = 0, fail = 0;
const out = [];
function ok(name, cond, extra) {
  if (cond) { pass += 1; out.push('  ✅ ' + name); }
  else { fail += 1; out.push('  ❌ ' + name + (extra ? '  → ' + extra : '')); }
}
function msgRows() { return root.children.filter((c) => c !== welcome && c !== loader); }

// 构造 200 条消息
for (let i = 0; i < 200; i += 1) {
  state.messages.push({ role: i % 2 ? 'assistant' : 'user', content: 'm' + i, _ts: i, _phase: 'done' });
}

// —— W1 首屏只渲染最近一页 ——
renderAll();
ok('W1 首屏只建一页(80)行而不是 200 行', msgRows().length === 80, 'rows=' + msgRows().length);
ok('W1 渲染的是最近 80 条（最后一条在内）',
  msgRows()[msgRows().length - 1].__msg.content === 'm199'
  && msgRows()[0].__msg.content === 'm120');
ok('W1 有更早历史时 loader 可见', loader.hidden === false);
ok('W1 loader 计数正确（200-80=120）',
  loader.querySelector('.hl-text').textContent.includes('120'), loader.querySelector('.hl-text').textContent);

// —— W2 上滚补一页 ——
const prevTop = root.scrollTop;
_loadMoreHistory();
ok('W2 补页后行数 160', msgRows().length === 160, 'rows=' + msgRows().length);
ok('W2 loader 计数剩 40', loader.querySelector('.hl-text').textContent.includes('40'),
  loader.querySelector('.hl-text').textContent);
ok('W2 补页后按高度差补回 scrollTop（视图不跳）', root.scrollTop > prevTop,
  `scrollTop ${prevTop} -> ${root.scrollTop}`);

// —— W3 滚到头 loader 消失 ——
_loadMoreHistory(); _loadMoreHistory();
ok('W3 全部加载完行数 200', msgRows().length === 200, 'rows=' + msgRows().length);
ok('W3 全部加载完 loader 隐藏', loader.hidden === true);
ok('W3 再触发 _loadMoreHistory 返回 false 且不重复建行',
  _loadMoreHistory() === false && msgRows().length === 200 && buildCount === 200);

// —— W4 clearMessages 重置窗口计数 ——
clearMessages();
ok('W4 clearMessages 后 _histCount 归零', state._histCount === 0, 'count=' + state._histCount);
renderAll();
ok('W4 重置后再渲染又只出一页(80)', msgRows().length === 80, 'rows=' + msgRows().length);

// —— W5 流式追加：窗口计数同步 +1 ——
const before = msgRows().length;
const mNew = { role: 'assistant', content: 'new', _ts: 999, _phase: 'thinking' };
state.messages.push(mNew);
_appendMessageRow(mNew);
ok('W5 追加一行后 DOM 行数 +1', msgRows().length === before + 1);
api._renderStats.rebuild = 0; api._renderStats.recycle = 0;
renderAll();
ok('W5 renderAll 后行数不变（计数同步，无重建风暴）',
  msgRows().length === before + 1 && api._renderStats.rebuild === 0,
  'rows=' + msgRows().length + ' rebuild=' + api._renderStats.rebuild);

// —— W6 隐藏行（role:tool 原始结果）不计入 loader 计数 ——
clearMessages();
for (let i = 0; i < 100; i += 1) {
  state.messages.push({ role: 'user', content: 'u' + i, _ts: i, _phase: 'done' });
  if (i % 10 === 0) state.messages.push({ role: 'tool', content: 'raw', _hidden: true, _ts: i });
}
renderAll();
// 首屏 80 条 = 最近 80 个对象；被藏起来的 _hidden 行里在上方的有若干个，
// loader 计数应按"未渲染且非 hidden"计算 = 120? 100条user+10条tool=110 总数，
// 未渲染 30 条对象中 hidden 的有 2 条(前20个user里 i=0,10) → 28
const total = state.messages.length;
const shown = state._histCount;
const hiddenAbove = state.messages.slice(0, total - shown).filter((m) => m._hidden).length;
const expect = total - shown - hiddenAbove;
ok('W6 loader 计数排除隐藏行',
  loader.querySelector('.hl-text').textContent.includes(String(expect)),
  'expect=' + expect + ' got=' + loader.querySelector('.hl-text').textContent);

// ---------- 输出 ----------
console.log('长会话窗口化渲染回归测试（源码抽取 + DOM 桩）');
out.forEach((l) => console.log(l));
console.log(`\n结果: ${pass} 通过 / ${fail} 失败`);
process.exit(fail ? 1 : 0);

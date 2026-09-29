// 长会话渲染优化回归测试
// 直接从 static/js/app.js 抽取真实函数源码，在最小 DOM 桩上运行 —— 测的是真代码，不是副本。
// 运行： node tests/_test_render_reuse.js   （可在任意目录执行，路径由 __dirname 推导）
'use strict';
const fs = require('fs');
const path = require('path');
const http = require('http');

const { getAppSource } = require('./_appsrc.js');
const src = getAppSource();

// ---------- 1. 从源码里精确抽取函数（花括号配对，跳过字符串/注释） ----------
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
  // ★ 窗口化按"可见行"计数后依赖这两个纯函数，抽取漏了会在沙箱里 ReferenceError
  '_visibleCount', '_windowStart',
  '_buildFallbackRow', 'renderAll', 'createMsgActions'];
const fnsSrc = FNS.map(extractFn).join('\n\n');
const PRELUDE = 'const _rowOf = new WeakMap();\nconst _renderStats = { recycle: 0, rebuild: 0 };\n';

const WANT = FNS.concat(['_rowOf', '_renderStats']);
const factory = new Function(
  'document', 'el', 'state', 'buildRow', 'scrollBottom', 'console', 'window',
  'regenerateMessage', 'forkConversation', 'navigator', 'showToast',
  'escapeHtml', 'formatTime', 'modelLabel',
  PRELUDE + fnsSrc + '\n\nreturn { ' + WANT.join(', ') + ' };'
);

// ---------- 2. 最小 DOM 桩 ----------
let classCount = 0;
class N {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.parentNode = null;
    this.className = ''; this.textContent = ''; this.dataset = {}; this.hidden = false;
    this._html = ''; this._q = new Map(); this.__root = false;
    const set = new Set();
    this.classList = {
      add: (...a) => a.forEach((x) => set.add(x)),
      remove: (...a) => a.forEach((x) => set.delete(x)),
      contains: (x) => set.has(x),
      toggle: (x) => (set.has(x) ? set.delete(x) : set.add(x)),
    };
    this._cls = set;
  }
  get isConnected() { let p = this; while (p) { if (p.__root) return true; p = p.parentNode; } return false; }
  get firstElementChild() { return this.children[0] || null; }
  get nextElementSibling() {
    if (!this.parentNode) return null;
    const i = this.parentNode.children.indexOf(this);
    return i < 0 ? null : (this.parentNode.children[i + 1] || null);
  }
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
  _match(sel) {
    if (sel.startsWith('.')) return this.className.split(/\s+/).includes(sel.slice(1));
    const m = /^\[data-act="(.+)"\]$/.exec(sel);
    if (m) return this.dataset.act === m[1];
    return false;
  }
  _find(sel) {
    for (const c of this.children) { if (c._match(sel)) return c; const r = c._find(sel); if (r) return r; }
    return null;
  }
  querySelector(sel) {
    const hit = this._find(sel);
    if (hit) return hit;
    if (!this._q.has(sel)) {           // 未渲染到树的元素（如 innerHTML 生成的按钮）用占位节点
      const stub = new N('div');
      const m = /^\[data-act="(.+)"\]$/.exec(sel);
      if (m) stub.dataset.act = m[1];
      stub.className = sel.startsWith('.') ? sel.slice(1) : '';
      this._q.set(sel, stub);
    }
    return this._q.get(sel);
  }
  get childCount() { return this.children.length; }
}

function makeDom() {
  const root = new N('div'); root.__root = true;
  const welcome = new N('div'); welcome.className = 'welcome-screen';
  root.appendChild(welcome);
  const doc = {
    getElementById: (id) => (id === 'welcomeScreen' ? welcome : null),
    createElement: (t) => new N(t),
    createDocumentFragment: () => new N('fragment'),
    querySelectorAll: () => [],
  };
  return { root, welcome, doc };
}

// ---------- 3. 被测对象 ----------
const dom = makeDom();
const el = { messages: dom.root };
const state = { messages: [], streaming: false, activeMsg: null, activeRow: null, activeBubble: null };
let buildCount = 0;
function buildRow(m) {
  buildCount += 1;
  const row = new N('div');
  row.className = 'msg-row ' + (m.role || 'assistant');
  const bubble = new N('div'); bubble.className = 'msg-bubble';
  const content = new N('div'); content.className = 'bubble-content';
  bubble.appendChild(content); row.appendChild(bubble);
  row.__msg = m;
  return row;
}
const noop = () => {};
let lastRegen = -1, lastFork = -1;
const api = factory(dom.doc, el, state, buildRow, noop, console, {},
  (i) => { lastRegen = i; }, (i) => { lastFork = i; },
  { clipboard: { writeText: () => Promise.resolve() } }, noop,
  (s) => String(s), () => 'T', (id) => id);

const { _rowOf, _renderStats, renderAll, _appendMessageRow, clearMessages, createMsgActions } = api;

// ---------- 4. 断言 ----------
let pass = 0, fail = 0;
const out = [];
function ok(name, cond, extra) {
  if (cond) { pass += 1; out.push('  ✅ ' + name); }
  else { fail += 1; out.push('  ❌ ' + name + (extra ? '  → ' + extra : '')); }
}
function kids() { return dom.root.children; }
function msgRows() { return kids().filter((c) => c !== dom.welcome); }

// —— T1 追加：不重建已有行 ——
const m1 = { role: 'user', content: 'a', _ts: 1 };
const m2 = { role: 'assistant', content: 'b', _ts: 2, _phase: 'done' };
const m3 = { role: 'user', content: 'c', _ts: 3 };
state.messages.push(m1, m2, m3);
renderAll();
ok('T1 首次渲染：3 行全部新建', buildCount === 3 && _renderStats.rebuild === 3, `build=${buildCount}`);
const row1Before = _rowOf.get(m1), row2Before = _rowOf.get(m2);
ok('T1 欢迎屏常驻在 children[0]', kids()[0] === dom.welcome, 'kids[0]=' + kids()[0].className);

_renderStats.recycle = 0; _renderStats.rebuild = 0;
const m4 = { role: 'user', content: 'd', _ts: 4 };
state.messages.push(m4);
_appendMessageRow(m4);
ok('T1 追加走 _appendMessageRow，只新建 1 行', buildCount === 4, `build=${buildCount}`);

_renderStats.recycle = 0; _renderStats.rebuild = 0;
renderAll();
ok('T1 追加后再 renderAll：4 行全部复用，0 重建',
  _renderStats.rebuild === 0 && _renderStats.recycle === 4, `rebuild=${_renderStats.rebuild} recycle=${_renderStats.recycle}`);
ok('T1 复用的是同一批 DOM 节点（对象身份不变）',
  _rowOf.get(m1) === row1Before && _rowOf.get(m2) === row2Before);
ok('T1 顺序 = welcome + 4 条消息', kids().length === 5 && msgRows().length === 4, 'children=' + kids().length);
ok('T1 未变化的行没被移动（仍在原下标）', kids()[1] === row1Before && kids()[2] === row2Before);

// —— T2 只重建真正变化的那一行 ——
_renderStats.recycle = 0; _renderStats.rebuild = 0;
m2.content = 'b-changed';
renderAll();
ok('T2 改 1 条消息内容 → 只重建 1 行', _renderStats.rebuild === 1 && _renderStats.recycle === 3,
  `rebuild=${_renderStats.rebuild} recycle=${_renderStats.recycle}`);
ok('T2 重建后行对象换新，其余行保持原对象',
  _rowOf.get(m2) !== row2Before && _rowOf.get(m1) === row1Before);
ok('T2 buildCount 只 +1', buildCount === 5, 'build=' + buildCount);

// —— T3 删除消息：顺序正确、无多余行 ——
const row3Keep = _rowOf.get(m3), row4Keep = _rowOf.get(m4);
_renderStats.recycle = 0; _renderStats.rebuild = 0;
state.messages.splice(1, 1);          // 删掉 m2
renderAll();
ok('T3 删除后不留残行', msgRows().length === 3, 'rows=' + msgRows().length);
ok('T3 其余行仍复用（0 重建）', _renderStats.rebuild === 0, `rebuild=${_renderStats.rebuild}`);
ok('T3 顺序正确 m1,m3,m4', kids()[1] === row1Before && kids()[2] === row3Keep && kids()[3] === row4Keep);
ok('T3 welcome 仍在首位', kids()[0] === dom.welcome);

// —— T4 索引修正：welcome 常驻时活跃行定位 ——
state.streaming = true;
state.activeMsg = m4;
renderAll();
ok('T4 activeRow 精确定位到最后一条消息的行（旧实现会偏移 1）',
  state.activeRow === _rowOf.get(m4), 'activeRow===m4行? ' + (state.activeRow === _rowOf.get(m4)));
ok('T4 activeBubble 指向该行的内容区',
  !!state.activeBubble && state.activeBubble.className.includes('bubble-content'));
ok('T4 旧实现会拿到 children[idx] 即上一条消息',
  state.activeRow !== row1Before && state.activeRow !== row3Keep);
state.streaming = false; state.activeMsg = null;

// —— T5 瞬态行（余额拦截提示等）会被清理 ——
const transient = buildRow({ role: 'assistant', content: '⛔', tools: [], thinking: '', images: [] });
el.messages.appendChild(transient);
ok('T5 瞬态行已挂上', msgRows().length === 4);
renderAll();
ok('T5 renderAll 后瞬态行被移除', msgRows().length === 3 && !kids().includes(transient));

// —— T6 todos 勾选变化能被判据捕捉 ——
const mt = { role: 'assistant', content: 'x', _ts: 9, _todos: [{ done: false, text: 'a' }] };
state.messages.push(mt); renderAll();
const rowT = _rowOf.get(mt);
_renderStats.recycle = 0; _renderStats.rebuild = 0;
renderAll();
ok('T6 todos 未变 → 复用', _renderStats.rebuild === 0 && _rowOf.get(mt) === rowT);
_renderStats.recycle = 0; _renderStats.rebuild = 0;
mt._todos[0].done = true;             // 条数不变，只翻转 done
renderAll();
ok('T6 仅翻转 done（条数不变）也判定为变化', _renderStats.rebuild === 1,
  `rebuild=${_renderStats.rebuild}`);

// —— T7 操作按钮索引惰性求值（行复用后不能指向错误消息） ——
const mi = state.messages.length;
const mBtn = { role: 'assistant', content: 'y', _ts: 11, _phase: 'done' };
state.messages.push(mBtn); renderAll();
const actions = createMsgActions(mBtn);
ok('T7 createMsgActions 不再在构建期求值索引（源码无 const msgIndex = ...indexOf）',
  !/const msgIndex = state\.messages\.indexOf/.test(fnsSrc));
// 在它前面插入一条消息，使索引整体后移
state.messages.unshift({ role: 'user', content: 'z', _ts: 12 });
actions.querySelector('[data-act="regen"]').onclick();
ok('T7 插入消息后点击"重新生成"，索引为当前真实下标',
  lastRegen === state.messages.indexOf(mBtn), `lastRegen=${lastRegen} 期望=${state.messages.indexOf(mBtn)}`);
actions.querySelector('[data-act="fork"]').onclick();
ok('T7 分叉同理', lastFork === state.messages.indexOf(mBtn));

// —— T8 clearMessages 行为不变 ——
clearMessages();
ok('T8 clearMessages 清空所有行、保留欢迎屏',
  kids().length === 1 && kids()[0] === dom.welcome);

// ---------- 5. 输出 ----------
console.log('长会话渲染优化回归测试（源码抽取 + DOM 桩）');
out.forEach((l) => console.log(l));
console.log(`\n结果: ${pass} 通过 / ${fail} 失败`);
process.exit(fail ? 1 : 0);

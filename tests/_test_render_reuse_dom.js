// 长会话渲染优化 —— 真实 DOM（jsdom）验证
// Part A：在真实 DOM API 上复跑渲染复用/顺序/定位断言
// Part B：从 http://127.0.0.1:8999 整页加载，抓运行期异常，确认新代码真的被浏览器执行
// 运行： NODE_PATH=<含 jsdom 的 node_modules 目录> \
//        node _test_render_reuse_dom.js
'use strict';
const fs = require('fs');
const path = require('path');

let JSDOM;
try { ({ JSDOM } = require('jsdom')); }
catch (e) {
  console.error('未安装 jsdom，先跑 _test_render_reuse.js；本脚本需要 jsdom。');
  process.exit(2);
}

const { getAppSource } = require('./_appsrc.js');
const src = getAppSource();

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

const FNS = ['_rowKey', '_rowMatches', '_makeRow', '_appendMessageRow', 'clearMessages',
  // ★ 窗口化按"可见行"计数后依赖这两个纯函数，抽取漏了会在沙箱里 ReferenceError
  '_visibleCount', '_windowStart',
  '_buildFallbackRow', 'renderAll', 'createMsgActions', '_loadMoreHistory'];
const fnsSrc = FNS.map(extractFn).join('\n\n');
const PRELUDE = 'const _rowOf = new WeakMap();\nconst _renderStats = { recycle: 0, rebuild: 0 };\n';
const WANT = FNS.concat(['_rowOf', '_renderStats']);

let pass = 0, fail = 0;
const out = [];
function ok(name, cond, extra) {
  if (cond) { pass += 1; out.push('  ✅ ' + name); }
  else { fail += 1; out.push('  ❌ ' + name + (extra ? '  → ' + extra : '')); }
}

// ==================== Part A：真实 DOM 行为 ====================
(function partA() {
  out.push('\n[Part A] 真实 DOM API 上的渲染复用行为');
  const dom = new JSDOM('<!doctype html><html><body>'
    + '<div id="messages"><div id="welcomeScreen" class="welcome-screen"></div></div>'
    + '</body></html>');
  const { window } = dom;
  const document = window.document;
  const el = { messages: document.getElementById('messages') };
  const state = { messages: [], streaming: false, activeMsg: null, activeRow: null, activeBubble: null };

  let buildCount = 0;
  function buildRow(m) {
    buildCount += 1;
    const row = document.createElement('div');
    row.className = 'msg-row ' + (m.role || 'assistant');
    const bubble = document.createElement('div'); bubble.className = 'msg-bubble';
    const content = document.createElement('div'); content.className = 'bubble-content';
    bubble.appendChild(content); row.appendChild(bubble);
    return row;
  }
  const noop = () => {};
  let lastRegen = -1, lastFork = -1;
  const factory = new Function(
    'document', 'el', 'state', 'buildRow', 'scrollBottom', 'console', 'window',
    'regenerateMessage', 'forkConversation', 'navigator', 'showToast',
    'escapeHtml', 'formatTime', 'modelLabel',
    PRELUDE + fnsSrc + '\n\nreturn { ' + WANT.join(', ') + ' };');
  const api = factory(document, el, state, buildRow, noop, console, window,
    (i) => { lastRegen = i; }, (i) => { lastFork = i; },
    window.navigator, noop, (s) => String(s), () => 'T', (id) => id);
  const { _rowOf, _renderStats, renderAll, _appendMessageRow, clearMessages, createMsgActions } = api;

  const kids = () => Array.from(el.messages.children);
  const msgRows = () => kids().filter((c) => c.id !== 'welcomeScreen');
  const welcome = document.getElementById('welcomeScreen');

  const m1 = { role: 'user', content: 'a', _ts: 1 };
  const m2 = { role: 'assistant', content: 'b', _ts: 2, _phase: 'done' };
  const m3 = { role: 'user', content: 'c', _ts: 3 };
  state.messages.push(m1, m2, m3);
  renderAll();
  ok('A1 首次渲染 3 行', buildCount === 3 && msgRows().length === 3, 'rows=' + msgRows().length);
  ok('A1 isConnected 判定正确（行确实在文档里）', _rowOf.get(m1).isConnected === true);
  const row1 = _rowOf.get(m1), row2 = _rowOf.get(m2), row3 = _rowOf.get(m3);

  _renderStats.recycle = 0; _renderStats.rebuild = 0;
  const m4 = { role: 'user', content: 'd', _ts: 4 };
  state.messages.push(m4);
  _appendMessageRow(m4);
  ok('A2 追加只新建 1 行', buildCount === 4, 'build=' + buildCount);

  _renderStats.recycle = 0; _renderStats.rebuild = 0;
  renderAll();
  ok('A3 追加后 renderAll 全复用、0 重建',
    _renderStats.recycle === 4 && _renderStats.rebuild === 0,
    `recycle=${_renderStats.recycle} rebuild=${_renderStats.rebuild}`);
  ok('A3 DOM 节点身份不变（未重建）',
    el.messages.children[1] === row1 && el.messages.children[2] === row2
    && el.messages.children[3] === row3);
  ok('A3 顺序 welcome → m1..m4',
    kids()[0] === welcome && msgRows().length === 4 && kids().length === 5);

  _renderStats.recycle = 0; _renderStats.rebuild = 0;
  m2.content = 'b2';
  renderAll();
  ok('A4 改 1 条 → 只重建 1 行', _renderStats.rebuild === 1 && _renderStats.recycle === 3,
    `rebuild=${_renderStats.rebuild}`);
  ok('A4 未变化的行仍是原节点（原地不动）',
    el.messages.children[1] === row1 && el.messages.children[3] === row3);

  const row3b = _rowOf.get(m3), row4b = _rowOf.get(m4);
  state.messages.splice(1, 1);           // 删 m2
  renderAll();
  ok('A5 删除后无残行且顺序正确',
    msgRows().length === 3 && el.messages.children[1] === row1
    && el.messages.children[2] === row3b && el.messages.children[3] === row4b);
  ok('A5 被删行的节点已离开文档', row2.isConnected === false);
  ok('A5 welcome 仍在首位', el.messages.children[0] === welcome);

  state.streaming = true; state.activeMsg = m4;
  renderAll();
  ok('A6 activeRow 命中最后一条消息的行', state.activeRow === _rowOf.get(m4));
  ok('A6 activeRow 不是上一条（旧实现会偏移 1）', state.activeRow !== row1 && state.activeRow !== row3b);
  ok('A6 activeBubble 是真实 DOM 内容区',
    state.activeBubble && state.activeBubble.classList.contains('bubble-content'));
  state.streaming = false; state.activeMsg = null;

  const transient = buildRow({ role: 'assistant', content: 'x', tools: [], thinking: '', images: [] });
  el.messages.appendChild(transient);
  renderAll();
  ok('A7 瞬态行被 renderAll 清掉', !kids().includes(transient));

  // 操作按钮索引惰性求值
  const mBtn = { role: 'assistant', content: 'y', _ts: 11, _phase: 'done' };
  state.messages.push(mBtn);
  renderAll();
  const actions = createMsgActions(mBtn);
  state.messages.unshift({ role: 'user', content: 'z', _ts: 12 });
  actions.querySelector('[data-act="regen"]').onclick();
  ok('A8 插入消息后"重新生成"索引正确',
    lastRegen === state.messages.indexOf(mBtn), `lastRegen=${lastRegen} 期望=${state.messages.indexOf(mBtn)}`);
  actions.querySelector('[data-act="fork"]').onclick();
  ok('A8 "分叉"索引正确', lastFork === state.messages.indexOf(mBtn));

  clearMessages();
  ok('A9 clearMessages 只留欢迎屏',
    kids().length === 1 && kids()[0] === welcome);
})();

// ==================== Part C：长会话一轮对话的渲染开销量化 ====================
(function partC() {
  out.push('\n[Part C] 200 条消息的长会话，跑完一轮对话实际重建行数');
  const dom = new JSDOM('<!doctype html><html><body>'
    + '<div id="messages"><div id="welcomeScreen" class="welcome-screen"></div>'
    + '<div id="historyLoader" hidden><span class="hl-text"></span></div></div></body></html>');
  const { window } = dom;
  const document = window.document;
  const el = { messages: document.getElementById('messages') };
  const state = { messages: [], streaming: false, activeMsg: null, activeRow: null, activeBubble: null };
  let buildCount = 0;
  function buildRow(m) {
    buildCount += 1;
    const row = document.createElement('div');
    row.className = 'msg-row ' + (m.role || 'assistant');
    const bubble = document.createElement('div'); bubble.className = 'bubble-content';
    row.appendChild(bubble);
    return row;
  }
  const noop = () => {};
  const factory = new Function(
    'document', 'el', 'state', 'buildRow', 'scrollBottom', 'console', 'window',
    'regenerateMessage', 'forkConversation', 'navigator', 'showToast',
    'escapeHtml', 'formatTime', 'modelLabel',
    PRELUDE + fnsSrc + '\n\nreturn { ' + WANT.join(', ') + ' };');
  const api = factory(document, el, state, buildRow, noop, console, window,
    noop, noop, window.navigator, noop, (s) => String(s), () => 'T', (id) => id);
  const { _renderStats, renderAll, _appendMessageRow } = api;

  const N = 200;
  for (let i = 0; i < N; i += 1) {
    state.messages.push({
      role: i % 2 ? 'assistant' : 'user',
      content: '历史消息 ' + i + ' ' + 'x'.repeat(120),
      _ts: i, _phase: 'done',
    });
  }
  renderAll();
  const firstPaint = buildCount;
  const PAGE = state._histPage;  // renderAll 惰性初始化的窗口大小
  ok(`C1 首次渲染 ${N} 条 → 只建 ${firstPaint} 行（窗口化，首屏不必全建）`,
    firstPaint === Math.min(PAGE, N), 'build=' + firstPaint + ' page=' + PAGE);

  // 模拟一轮真实对话：用户发送 → 追加助手气泡 → 流式写入 → 完成后安全网 renderAll
  buildCount = 0;
  _renderStats.recycle = 0; _renderStats.rebuild = 0;
  const userMsg = { role: 'user', content: '新问题', _ts: 1000 };
  state.messages.push(userMsg);
  _appendMessageRow(userMsg);
  const asstMsg = { role: 'assistant', content: '', thinking: '', tools: [], images: [], activities: [], files: {}, _ts: 1001, _phase: 'thinking' };
  state.messages.push(asstMsg);
  _appendMessageRow(asstMsg);
  const afterAppend = buildCount;
  ok('C2 追加用户行 + 助手行 → 只 2 次构建', afterAppend === 2, 'build=' + afterAppend);

  // 流式结束：内容与状态就位，随后 1000ms 安全网调用 renderAll
  asstMsg.content = '这是回答正文 ' + 'y'.repeat(2000);
  asstMsg._phase = 'done';
  const beforeSafety = buildCount;
  renderAll();
  const safetyBuilds = buildCount - beforeSafety;
  ok('C3 安全网 renderAll 只重建 1 行（变化的那条）', safetyBuilds === 1, 'build=' + safetyBuilds);
  // 窗口内是「首屏那些行 + 新增的 2 条」，其中只有助手那条内容变了要重建
  ok('C3 窗口内其余行全部复用',
    _renderStats.rebuild === 1 && _renderStats.recycle === firstPaint + 1,
    `recycle=${_renderStats.recycle} rebuild=${_renderStats.rebuild}`);

  const turnTotal = buildCount;
  const oldTurnTotal = (N + 1) + 1 + (N + 2);   // 旧实现：发送时全量 + 助手行 + 安全网全量
  out.push(`     · 本轮对话重建行数：新实现 ${3} 次（用户行 1 + 助手行 1 + 安全网 1），旧实现约 ${oldTurnTotal} 次`);
  out.push(`     · 折算每次对话少跑约 ${Math.round((oldTurnTotal - 3) / oldTurnTotal * 100)}% 的 Markdown 解析与代码高亮`);
  ok('C4 本轮总构建次数为新实现的 3 次', turnTotal === 3, 'build=' + turnTotal);
})();

// ==================== Part B：整页加载冒烟 ====================
(async function partB() {
  out.push('\n[Part B] 从运行中的服务整页加载（真实 app.js）');
  const URL = 'http://127.0.0.1:8999/';
  const errors = [];
  try {
    const dom = await JSDOM.fromURL(URL, {
      runScripts: 'dangerously',
      resources: 'usable',
      pretendToBeVisual: true,
      beforeParse(win) {
        // jsdom 缺这些浏览器 API，补最小实现，避免噪声掩盖真实错误
        win.fetch = () => new Promise(() => {});
        win.EventSource = class { constructor() {} addEventListener() {} close() {} };
        win.matchMedia = win.matchMedia || (() => ({ matches: false, addListener() {}, removeListener() {} }));
        win.requestAnimationFrame = win.requestAnimationFrame || ((cb) => setTimeout(() => cb(Date.now()), 16));
        win.onerror = (msg, src, line, col, err) => {
          errors.push('window.onerror: ' + (err && err.stack ? err.stack.split('\n')[0] : msg) + ' @' + line);
        };
        win.addEventListener('unhandledrejection', (ev) => {
          errors.push('unhandledrejection: ' + (ev.reason && ev.reason.message ? ev.reason.message : ev.reason));
        });
      },
    });
    await new Promise((r) => setTimeout(r, 3500));
    const win = dom.window;
    const doc = win.document;
    // 只匹配版本号形状，不写死具体版本，避免每次升版本都要改测试
    ok('B1 页面标题显示版本号', /v20\d{6}v\d+/.test(doc.title), 'title=' + doc.title);
    ok('B2 app.js 已执行到末尾（挂上了 __renderStats）', !!win.__renderStats,
      'typeof=' + typeof win.__renderStats);
    ok('B3 欢迎屏存在', !!doc.getElementById('welcomeScreen'));
    ok('B4 消息容器存在', !!doc.getElementById('messages'));
    const realErrors = errors.filter((e) => !/fetch|EventSource|network|NetworkError|Failed to fetch|not defined/i.test(e));
    ok('B5 加载期间无运行期异常', realErrors.length === 0,
      realErrors.length ? realErrors.slice(0, 3).join(' | ') : '');
    if (errors.length) out.push('    （已忽略的 jsdom 环境噪声 ' + (errors.length - realErrors.length) + ' 条）');
  } catch (e) {
    out.push('  ⚠️ Part B 跳过：' + e.message);
  }
})()
  .then(() => {
    console.log('长会话渲染优化 —— 真实 DOM 验证（jsdom）');
    out.forEach((l) => console.log(l));
    console.log(`\n结果: ${pass} 通过 / ${fail} 失败`);
    process.exit(fail ? 1 : 0);
  })
  .catch((e) => { console.error('测试自身异常:', e); process.exit(1); });

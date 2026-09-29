'use strict';
function buildRow(msg) {
  const row = document.createElement('div');
  row.className = 'msg-row ' + (msg.role === 'user' ? 'user' : (msg.role === 'queued' ? 'queued' : 'assistant'));
  // 隐藏行（如 role:'tool' 的原始结果）：保留行对象但完全不占位。
  // 这样 _rowOf 映射、行复用判据都不用动，风险最小。
  // （_histCount 窗口计数只算可见行，隐藏行不计 —— 见 renderAll / _visibleCount）
  if (msg._hidden) { row.style.display = 'none'; return row; }
  if (msg.role === 'queued') {
    const bubble = document.createElement('div');
    bubble.className = 'msg-bubble queued-bubble';
    row.appendChild(bubble);
    const content = document.createElement('div');
    content.className = 'bubble-content';
    bubble.appendChild(content);
    content.innerHTML = `<div class="queued-badge">⏳ 排队中 · 第 ${msg.queue_pos} 位</div><div class="queued-text">${escapeHtml(msg.content || '')}</div>`;
    return row;
  }
  if (msg.role === 'user') {
    const bubble = document.createElement('div');
    // ★ 插话（追加对话）：仍是用户发的，但语义是"运行中补充的信息"，
    //   用独立配色 + 标记，避免和"重新提问"混淆。
    bubble.className = 'msg-bubble' + (msg._injected ? ' interjection-bubble' : '')
      + (msg._injectFailed ? ' inject-failed' : '');
    row.appendChild(bubble);
    if (msg._injected) {
      const tag = document.createElement('div');
      tag.className = 'interjection-tag';
      // 三态，别把"没送出去"渲染成"送出去了"：
      //   刚发出还没回执 → 发送中；收到 inject_ack → 确认已交给 AI；失败 → 明确失败。
      tag.textContent = msg._injectFailed
        ? '⚠️ 插话未送达（这一轮可能已结束）'
        : (msg._pending ? '📤 插话发送中…' : '📥 插话（已交给 AI，任务执行中补充）');
      bubble.appendChild(tag);
    }
    const content = document.createElement('div');
    // ★ 2026-09-24 修复：user 消息也走 renderMarkdown，里面的代码块 / 表格 /
    //   列表 / 标题需要 .msg-content 这层祖先才能命中 CSS（之前只有 .bubble-content
    //   时 .msg-content .md-* 一条都不生效，导致 user 消息的 markdown 元素全没样式）。
    content.className = 'bubble-content msg-content';
    bubble.appendChild(content);
    content.innerHTML = renderMarkdown(msg.content || '') + renderImages(msg.images || msg._images || []);
    if (msg._ts) {
      const ts = document.createElement('div');
      ts.className = 'msg-timestamp';
      ts.textContent = formatTime(msg._ts);
      row.appendChild(ts);
    }
  } else {
    // 助手消息：气泡（主内容）+ 右侧"打开的文件"面板，横向布局
    const layout = document.createElement('div');
    layout.className = 'asst-layout';
    const bubble = document.createElement('div');
    bubble.className = 'msg-bubble';
    const content = document.createElement('div');
    content.className = 'bubble-content';
    bubble.appendChild(content);
    content.innerHTML = buildInner(msg);
    layout.appendChild(bubble);
    // ★ 不再在气泡旁挂「📂 打开的文件」汇总面板：文件卡片已改为按打开顺序
    //   内嵌进思考流（见 buildInner 里的 renderFileChips），跟在打开它的那次工具调用后面。
    row.appendChild(layout);
    // ★ 消息头部：模型徽章（左）+ 操作按钮（右），始终可见不滚动丢失
    const isDone = msg._phase === 'done' || msg._phase === 'stopped' || msg._phase === 'exhausted' || msg._phase === 'error'
      || (!msg._phase && !!msg.content);
    // 顶部只保留模型徽章（_quiet：同一轮的中间几条不重复显示徽章）
    if (msg.model_id && !msg._quiet) {
      const header = document.createElement('div');
      header.className = 'msg-header';
      const badge = document.createElement('div');
      badge.className = 'msg-model';
      badge.textContent = '🤖 ' + modelLabel(msg.model_id);
      header.appendChild(badge);
      bubble.insertBefore(header, content);
    }
    // ★ 操作按钮置于气泡底部：读完长回复不必再翻回顶部
    if (isDone && msg.content) {
      bubble.appendChild(createMsgActions(msg));
    }
    if (msg._ts) {
      const ts = document.createElement('div');
      ts.className = 'msg-timestamp';
      ts.textContent = formatTime(msg._ts);
      row.appendChild(ts);
    }
  }
  return row;
}

// ===================== 增量渲染支撑（长会话优化） =====================
// 背景：过去 renderAll() 每次都是清空 + 全量重建，n 条消息就要重跑 n 次
// Markdown 解析与代码高亮；且每轮对话至少触发两次（发送时一次、回答完成后
// 安全网又一次）。会话一长就明显卡顿。
// 现在：维护「消息对象 -> DOM 行元素」的稳定映射，renderAll 只重建"渲染输入
// 确实变了"的行，其余原样复用（连节点都不换位置，只是移动）。
const _rowOf = new WeakMap();          // 消息对象 -> 行元素（WeakMap 不阻止 GC）
const _renderStats = { recycle: 0, rebuild: 0 };
try { window.__renderStats = _renderStats; } catch (e) { /* ignore */ }

// 复用判据：覆盖 buildRow / buildInner 实际读取的全部字段。
// 字符串按引用/值比较（未改动时是同一引用，V8 走指针比较，O(1)），数组按长度
// 比较，todo 额外带 done 标记串以捕捉"勾选状态变了但条数没变"。
function _rowKey(m) {
  const imgs = m.images || m._images || [];
  const todos = m._todos || [];
  return [
    m.role || '', m._phase || '', m.model_id || '', m._ts || 0, m.queue_pos || 0,
    // 插话标记必须进复用判据：同一批消息重新加载时 `_injected` 从落盘字段还原，
    // 不进判据的话旧行会被复用，气泡上的「插话」标记就补不上。
    // _pending / _injectFailed 同理 —— 标签文字会变（发送中→已送达→失败），
    // 漏掉它们行就被复用，用户会一直看到"插话发送中…"。
    m._injected ? 1 : 0, m._pending ? 1 : 0, m._injectFailed ? 1 : 0,
    m.content || '', m.thinking || '',
    (m.tools || []).length, (m.activities || []).length, imgs.length,
    // 文件要连 kind+status 一起比：同一个文件从 read 升级成 edit 时条数不变，
    // 只比数量会让行被复用、卡片上的图标和 +N/-N 不更新。
    m.files ? Object.keys(m.files).map((k) => (m.files[k].kind || '') + (m.files[k].status || '')).join('|') : '',
    todos.length, todos.map((t) => (t && t.done ? 1 : 0)).join(''),
    (m._notices || []).length, (m._diffs || []).length, (m._lintResults || []).length,
    m._turnUsage ? 1 : 0,
  ];
}

function _rowMatches(row, m) {
  const k = row && row.__k;
  if (!k) return false;
  const n = _rowKey(m);
  if (k.length !== n.length) return false;
  for (let i = 0; i < k.length; i += 1) { if (k[i] !== n[i]) return false; }
  return true;
}

// 创建并登记一行。所有"往 el.messages 塞消息行"的地方统一走这里，保证映射不缺失。
function _makeRow(m) {
  const row = buildRow(m);
  row.__k = _rowKey(m);
  _rowOf.set(m, row);
  return row;
}

// 追加"一条新消息"的行（不需要全量重建）
function _appendMessageRow(m) {
  const welcome = document.getElementById('welcomeScreen');
  const row = _makeRow(m);
  el.messages.appendChild(row);
  if (welcome) welcome.hidden = true;
  // 新消息必须算进窗口，否则下一次 renderAll 会把它裁掉
  // ★ 只增"可见行"的计数：被同轮合并掉的尾巴（_hidden）不占视觉高度，
  //   计进窗口会白白挤掉更早的真气泡（见 renderAll 的窗口化说明）。
  if (state._histCount && !m._hidden) state._histCount += 1;
  return row;
}

// 前 n 条里"会真正渲染成一行"的消息数（_hidden 的不算）。
// 窗口化必须按这个口径切，否则一轮合并出的长气泡会被挤出首屏。
function _visibleCount(n) {
  let c = 0;
  const lim = Math.min(n, state.messages.length);
  for (let i = 0; i < lim; i += 1) {
    const m = state.messages[i];
    if (m && !m._hidden) c += 1;
  }
  return c;
}

// 从末尾往前数够 count 个"可见行"，返回窗口起始下标。
function _windowStart(count) {
  let start = state.messages.length;
  let seen = 0;
  while (start > 0 && seen < count) {
    start -= 1;
    if (state.messages[start] && !state.messages[start]._hidden) seen += 1;
  }
  return start;
}

function formatTime(ts) {
  if (!ts) return '';
  const d = new Date(ts);
  const now = new Date();
  const isToday = d.toDateString() === now.toDateString();
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  if (isToday) return hh + ':' + mm;
  const M = String(d.getMonth() + 1).padStart(2, '0');
  const D = String(d.getDate()).padStart(2, '0');
  return M + '/' + D + ' ' + hh + ':' + mm;
}

function regenerateMessage(msgIndex) {
  if (msgIndex < 0 || msgIndex >= state.messages.length) return;
  const msg = state.messages[msgIndex];
  if (msg.role !== 'assistant') return;
  let userMsg = null;
  for (let i = msgIndex - 1; i >= 0; i--) {
    if (state.messages[i].role === 'user') { userMsg = state.messages[i]; break; }
  }
  if (!userMsg) return;
  state.messages.splice(msgIndex, 1);
  renderAll();
  const text = userMsg.content || '';
  const myGen = ++_streamGen;
  state.streaming = true;
  _lastRenderedContent = '';
  state.aborting = false;
  state.turnId = null;   // 新一轮开始：旧 turn 作废，等 conv_created 下发新的
  el.btnSend.disabled = true;
  el.btnAbort.hidden = false;
  el.btnAbort.disabled = false;
  el.btnAbort.innerHTML = '<span class="abort-icon"></span>停止';
  const asstMsg = { role: 'assistant', content: '', thinking: '', tools: [], images: [], activities: [], files: {}, _ts: Date.now(), _phase: 'thinking' };
  asstMsg.model_id = el.modelSelect.value;
  state.messages.push(asstMsg);
  state.activeMsg = asstMsg;
  const row = _appendMessageRow(asstMsg);
  state.activeRow = row;
  state.activeBubble = row.querySelector('.bubble-content');
  scrollBottom();
  showThinkingPlaceholder();
  setStatus('🤔 重新生成中…', 'thinking');
  (async () => {
    const sendText = await ensureEnglish(text);
    const payload = { conversation_id: state.convId, message: sendText, images: [], project_dir: state.projectDir, model_id: el.modelSelect.value };
    const ctrl = new AbortController();
    state.abortCtrl = ctrl;
    try {
      const resp = await fetch('/api/chat/agent', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload), signal: ctrl.signal });
      if (!resp.ok) { handleEvent({ type: 'error', message: 'HTTP ' + resp.status }); if (myGen === _streamGen) finishStream(); return; }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';
      let idleTimer = null;
      const resetIdle = () => { if (idleTimer) clearTimeout(idleTimer); idleTimer = setTimeout(() => { if (state.streaming && myGen === _streamGen) finishStream(); }, 60000); };
      resetIdle();
      state._streamEnded = false;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        if (!state.streaming) break;
        resetIdle();
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf('\n\n')) >= 0) {
          const chunk = buf.slice(0, idx); buf = buf.slice(idx + 2);
          chunk.split('\n').filter((l) => l.startsWith('data:')).forEach((l) => {
            const json = l.slice(5).trim();
            if (!json) return;
            try { handleEvent(JSON.parse(json)); } catch (e) { }
          });
        }
      }
    } catch (e) {
      if (e.name !== 'AbortError') handleEvent({ type: 'error', message: e.message });
    }
    if (myGen === _streamGen && !state._streamEnded) finishStream();
  })();
}

function forkConversation(msgIndex) {
  // 首次使用弹一次说明（放函数体内，勿移到文件顶层——测试抽取器会执行顶层语句）
  if (!localStorage.getItem('forkIntroShown')) {
    const go = confirm('🌿 分叉对话 = 给对话开一个分支\n\n'
      + '会把这条回复之前的全部内容复制成一个新会话，原对话保持不变。\n'
      + '适合：想换个方案试试、或担心后面的改动走偏时先存档，试完随时回原对话。\n\n'
      + '确认分叉？（此说明只显示一次）');
    if (!go) return;
    try { localStorage.setItem('forkIntroShown', '1'); } catch (e) {}
  }
  const forkedMsgs = state.messages.slice(0, msgIndex + 1).map(m => ({ ...m }));
  const title = '分叉: ' + (el.convTitle.textContent || '对话').slice(0, 20);
  fetch('/api/conversations', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_dir: state.projectDir, message: title }) })
    .then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); }).then(data => {
      fetch('/api/conversations/' + data.id, { method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages: forkedMsgs, title }) })
        .then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
        .then(() => { showToast('已分叉对话', 'ok'); loadConversation(data.id); })
        // 修复: 内层 fetch 添加错误处理
        .catch((e) => { console.error('分叉保存失败:', e); showToast('分叉失败', 'error'); });
    }).catch(() => showToast('分叉失败', 'error'));
}

function showToast(text, kind) {
  kind = kind || 'info';
  // 防抖：相同内容 1 秒内不重复弹
  const now = Date.now();
  if (showToast._last && showToast._last.text === text && now - showToast._last.time < 1000) return;
  showToast._last = { text, time: now };
  let container = document.getElementById('toastContainer');
  if (!container) {
    container = document.createElement('div');
    container.id = 'toastContainer';
    container.className = 'toast-container';
    document.body.appendChild(container);
  }
  const toast = document.createElement('div');
  toast.className = 'toast toast-' + kind;
  toast.textContent = text;
  container.appendChild(toast);
  setTimeout(() => { toast.classList.add('toast-out'); setTimeout(() => toast.remove(), 300); }, 2500);
}

// ★ 内嵌文件卡片：按 agent 实际打开文件的顺序，跟在「打开它的那次工具调用」后面，
//   而不是最后统一堆在回答末尾——这样用户能顺着思考过程看到"先读了 a、再读了 b、然后改了 a"。
//   toolId 匹配 setFileEntry 记下的首次归属；传 null 渲染"没有归属"的那批（旧会话数据兜底）。
const FC_ICON = { read: '📄', edit: '✏️', exec: '🖥️', search: '🔍' };
function renderFileChips(files, toolId, msg) {
  if (!files) return '';
  const msgTs = (msg && msg._ts) ? msg._ts : '';
  const want = toolId || null;
  const keys = Object.keys(files).filter((k) => (files[k].toolId || null) === want);
  if (!keys.length) return '';
  let h = '<div class="file-chips">';
  for (let i = 0; i < keys.length; i += 1) {
    const k = keys[i];
    const f = files[k];
    const icon = FC_ICON[f.kind] || '📄';
    let badge = '';
    if (f.kind === 'edit' && f.lineDiff) {
      const n = parseInt(f.lineDiff, 10);
      if (n > 0) badge = '<span class="fc-add">+' + n + '</span>';
      else if (n < 0) badge = '<span class="fc-del">' + n + '</span>';
      else badge = '<span class="fc-same">0</span>';
    } else if (f.kind === 'edit' && f.status === 'done') {
      badge = '<span class="fc-done">✓</span>';
    }
    if (f.status === 'running') badge = '<span class="fc-spin"></span>' + badge;
    else if (f.status === 'denied') badge += '<span class="fc-denied">⛔</span>';
    const clickable = !!(f.diffId || f.kind === 'read' || f.kind === 'edit' || f.kind === 'exec');
    h += '<div class="file-chip fc-' + escapeHtml(f.kind || 'read') + (clickable ? ' is-clickable' : '') + '"'
      + ' data-file-chip="' + escapeHtml(k) + '"'
      + ' data-msg-ts="' + escapeHtml(String(msgTs)) + '"'
      + (f.diffId ? ' data-diff-id="' + escapeHtml(String(f.diffId)) + '"' : '')
      + ' title="' + escapeHtml(k) + '">'
      + '<span class="fc-icon">' + icon + '</span>'
      + '<span class="fc-name">' + escapeHtml(f.name || f.path || k) + '</span>'
      + (f.dir ? '<span class="fc-dir">' + escapeHtml(f.dir) + '</span>' : '')
      + '<span class="fc-badges">' + badge + '</span>'
      + '</div>';
  }
  return h + '</div>';
}

// 右侧"打开的文件"面板：汇总本轮被读取 / 编辑 / 执行 / 搜索过的文件，便于一眼看到 agent 动过哪些文件
const FP_PREVIEW_COUNT = 6;

function buildFilePanel(files, msg) {
  try { return _buildFilePanelImpl(files, msg); } catch(e) { console.error('buildFilePanel error:', e); return '<div class="file-panel empty"><div class="fp-empty">文件面板渲染失败</div></div>'; }
}
function _buildFilePanelImpl(files, msg) {
  const iconMap = { read: '📄', edit: '✏️', exec: '🖥️', search: '🔍' };
  const keys = Object.keys(files);
  const count = keys.length;
  // 排序：编辑 > 执行 > 读取 > 搜索（最相关的改动排前面），同级按文件名
  const sorted = keys.slice().sort((a, b) => {
    const ra = fileRank(files[a].kind);
    const rb = fileRank(files[b].kind);
    if (rb !== ra) return rb - ra;
    return String(files[a].name || a).localeCompare(String(files[b].name || b));
  });
  const renderItem = (k) => {
    const f = files[k];
    const icon = iconMap[f.kind] || '📄';
    const cls = 'fp-item fp-' + (f.kind || 'read') + (f.status ? ' fp-' + f.status : '');
    const hasDiffStats = f.kind === 'edit' && (f.additions > 0 || f.deletions > 0);
    let diffHtml = '';
    if (hasDiffStats) {
      diffHtml = `<span class="fp-diff-add">+${f.additions}</span><span class="fp-diff-del">-${f.deletions}</span>`;
    } else if (f.kind === 'edit' && f.status === 'done') {
      diffHtml = `<span class="fp-diff-done">✓</span>`;
    }
    const statusIcon = f.status === 'running' ? '<span class="fp-spin"></span>'
      : (f.status === 'denied' ? '⛔' : '');
    const clickable = f.diffId || f.kind === 'read' || f.kind === 'edit' || f.kind === 'exec';
    const cursor = clickable ? 'cursor:pointer;' : '';
    const dir = f.dir ? `<div class="fp-dir">${escapeHtml(f.dir)}</div>` : '';
    return `<div class="${cls}" data-path="${escapeHtml(k)}" ${f.diffId ? 'data-diff-id="' + escapeHtml(f.diffId) + '"' : ''} style="${cursor}">` +
      `<span class="fp-icon">${icon}</span>` +
      `<div class="fp-meta"><div class="fp-name">${escapeHtml(f.name || f.path || k || '(unknown)')}</div>${dir}</div>` +
      `<div class="fp-badges">${diffHtml}${statusIcon ? '<span class="fp-status">' + statusIcon + '</span>' : ''}</div>` +
      `</div>`;
  };
  const emptyCls = count === 0 ? ' empty' : '';
  const emptyHint = count === 0 ? '<div class="fp-empty">暂无文件操作</div>' : '';
  const editCount = sorted.filter((k) => files[k].kind === 'edit').length;
  const editBadge = editCount ? `<span class="fp-count-edit">${editCount} 处修改</span>` : '';
  // 文件多时只预览前几个，其余折叠，避免 100+ 文件把消息撑得极长
  let listHtml = '';
  if (count > FP_PREVIEW_COUNT) {
    const vis = sorted.slice(0, FP_PREVIEW_COUNT).map(renderItem).join('');
    const rest = sorted.slice(FP_PREVIEW_COUNT).map(renderItem).join('');
    const expanded = !!(msg && msg._fpExpanded);
    listHtml = vis
      + '<div class="fp-rest"' + (expanded ? '' : ' hidden') + '>' + rest + '</div>'
      + '<button class="fp-toggle" data-fp-toggle type="button">'
      + (expanded ? '收起 ▲' : '展开其余 ' + (count - FP_PREVIEW_COUNT) + ' 个 ▼') + '</button>';
  } else {
    listHtml = sorted.map(renderItem).join('');
  }
  return `<div class="file-panel${emptyCls}" data-fp-ts="${msg && msg._ts ? msg._ts : ''}">`
    + `<div class="fp-title" data-count="${count}">📂 打开的文件 <span class="fp-count">${count}</span>${editBadge}</div>`
    + listHtml + emptyHint + '</div>';
}

function normalizePath(p) {
  if (!p) return '';
  return String(p).replace(/\\/g, '/').replace(/^[/\\]+/, '').trim();
}

// 文件路径“特异性”等级：搜索 < 读取 < 执行 < 编辑；高等级不覆盖低等级，反之升级
const FILE_KIND_RANK = { search: 0, read: 1, exec: 2, edit: 3 };
function fileRank(k) { return FILE_KIND_RANK[k] || 0; }
// toolId：这个文件是「被哪个工具调用」带进来的，用来把文件卡片内嵌到思考流对应位置。
// ★ 只在首次出现时记一次，后续升级（read→edit）不动它——否则卡片会从"第一次读到"的位置
//   跳到"最后改到"的位置，思考过程的时序就乱了。
function setFileEntry(files, p, kind, status, lineInfo, lineDiff, diffMeta, toolId) {
  const existing = files[p];
  if (existing && fileRank(existing.kind) >= fileRank(kind)) {
    // 仅更新状态 / 行数（Edit 完成后保留行数）
    existing.status = status;
    if (lineInfo) existing.lineInfo = lineInfo;
    if (lineDiff !== undefined) existing.lineDiff = lineDiff;
    if (!existing.toolId && toolId) existing.toolId = toolId;
    if (diffMeta) {
      if (diffMeta.id) existing.diffId = diffMeta.id;
      if (diffMeta.additions !== undefined) existing.additions = diffMeta.additions;
      if (diffMeta.deletions !== undefined) existing.deletions = diffMeta.deletions;
    }
    return;
  }
  const segs = p.split('/');
  const entry = { path: p, name: segs.pop() || p, dir: segs.join('/'), kind: kind, status: status, lineInfo: lineInfo || null, lineDiff: lineDiff || null, diffId: null, additions: null, deletions: null, toolId: (existing && existing.toolId) || toolId || null };
  if (diffMeta) {
    entry.diffId = diffMeta.id || null;
    entry.additions = diffMeta.additions !== undefined ? diffMeta.additions : null;
    entry.deletions = diffMeta.deletions !== undefined ? diffMeta.deletions : null;
  }
  files[p] = entry;
}

// 根据工具事件提取被操作过的文件路径，汇总到右侧文件面板
function updateFilesFromTool(m, ev, a, toolId) {
  const files = m.files || (m.files = {});
  const input = ev.input || {};
  const output = ev.output || '';
  const status = ev.status || 'running';

  // Read / Edit：直接用 input.path
  if ((ev.name === 'Read' || ev.name === 'Edit') && input.path) {
    const p = normalizePath(input.path);
    setFileEntry(files, p, ev.name === 'Edit' ? 'edit' : 'read', status, (a && a.lineInfo) || null, (a && a.lineDiff) || null, null, toolId);
  }

  // Bash：从命令里提取重定向目标 / 常见文件操作路径 / 输出中的路径
  if (ev.name === 'Bash' && input.command) {
    const cmd = input.command;
    const seen = new Set();
    // 重定向：> path / >> path / < path / 2> path 等
    const redir = /(?:^|[\s;|&])(?:\d?>[>]?|<)\s*([^\s;|&<>]+)/g;
    let mm;
    while ((mm = redir.exec(cmd)) !== null) {
      const p = normalizePath(mm[1]);
      // nul / /dev/null 是空设备，不是文件（Windows 命令里 2>nul 极常见）
      if (!p || p === 'nul' || p === 'dev/null' || seen.has(p)) continue;
      seen.add(p);
      setFileEntry(files, p, 'exec', status, null, null, null, toolId);
    }
    // 常见动词后的路径：touch / mkdir / cp / mv / cat / rm / type nul > path 等
    const verb = /(?:^|[\s;|&])(?:touch|mkdir|cp|mv|cat|rm|type)\s+(?:nul\s*>\s*)?([^\s;|&<>]+)/gi;
    while ((mm = verb.exec(cmd)) !== null) {
      const p = normalizePath(mm[1]);
      // 跳过选项（`rm -rf` / `cp -r` 的第一个参数是 flag，不是文件）
      if (!p || p.startsWith('-') || seen.has(p)) continue;
      seen.add(p);
      setFileEntry(files, p, 'exec', status, null, null, null, toolId);
    }
    // Bash 输出中包含的路径（如报错文件、生成文件），最多取 10 条。
    // 只认"长得像路径"的 token：带扩展名（a.css），或自身含目录分隔符（src/a）。
    // 否则终端里随便一个词（`200`、`Unexpected`、路由名 `bank`）都会被当成文件，
    // 把文件面板和思考流里的文件卡片刷满噪音。
    const looksLikePath = (p) => /\.[A-Za-z0-9]{1,6}$/.test(p) || /[\\/]/.test(p);
    // 真实输出里带 ANSI 颜色码（vite build 的 `[2mdist/[22m[36massets/x.js`），
    // 不先剥掉的话文件名里会混进不可见控制字符，面板上显示成乱码。
    const stripAnsi = (s) => String(s).replace(/\x1b\[[0-9;?]*[A-Za-z]/g, '');
    const outLines = String(output).split(/\r?\n/).filter((l) => /[\\/]/.test(l));
    let picked = 0;
    outLines.forEach((l) => {
      if (picked >= 10) return;
      const candidate = normalizePath(stripAnsi(l).split(/[:：\s]/)[0].trim());
      if (!candidate || candidate.length < 3 || seen.has(candidate)) return;
      // diff 的行首标记（`+/*` / `-/*`）不是路径
      if (candidate.startsWith('+') || candidate.startsWith('-')) return;
      if (!looksLikePath(candidate)) return;
      picked += 1;
      seen.add(candidate);
      setFileEntry(files, candidate, 'exec', status, null, null, null, toolId);
    });
  }

  // Glob：输出本身就是文件列表，最多取 30 条
  if (ev.name === 'Glob' && output) {
    const seen = new Set();
    String(output).split(/\r?\n/).filter((l) => l.trim()).slice(0, 30).forEach((l) => {
      const p = normalizePath(l.trim());
      if (!p || seen.has(p)) return;
      seen.add(p);
      setFileEntry(files, p, 'search', status, null, null, null, toolId);
    });
  }

  // Grep：输出形如 path:line: content，提取命中文件路径
  if (ev.name === 'Grep' && output) {
    const seen = new Set();
    String(output).split(/\r?\n/).forEach((l) => {
      const idx = l.indexOf(':');
      if (idx <= 0) return;
      const p = normalizePath(l.slice(0, idx));
      if (!p || seen.has(p)) return;
      seen.add(p);
      setFileEntry(files, p, 'search', status, null, null, null, toolId);
    });
  }
}

// ===================== 刷新后复原工具卡片 =====================
// 后端落盘的是 OpenAI 格式的消息（assistant.tool_calls + 后续 role:'tool' 的结果），
// 不含前端展示用的 tools / files。以前刷新页面后：工具卡片整块消失，而且 51 条
// role:'tool' 消息各自渲染成一个大气泡，把原始工具输出直接摊在对话里。
// 这里在载入会话时复原，并**复用实时路径的 updateFilesFromTool**，保证"刷新后
// 看到的文件卡片"和"当时看到的"完全一致（不重复实现一套文件提取逻辑）。
function rehydrateToolCards(msgs) {
  const results = {};
  for (let i = 0; i < msgs.length; i += 1) {
    const m = msgs[i];
    if (m && m.role === 'tool' && m.tool_call_id) results[m.tool_call_id] = m.content || '';
  }
  for (let i = 0; i < msgs.length; i += 1) {
    const m = msgs[i];
    if (!m) continue;
    // 工具结果本身不再当普通气泡渲染（内容已经在工具卡片的"输出"里）
    if (m.role === 'tool') { m._hidden = true; continue; }
    if (m.role !== 'assistant' || m.tools || !(m.tool_calls || []).length) continue;
    // ★ 已经合并过的头（`_turnHead` 由下面的合并逻辑打标）不再重建 tools ——
    //   否则重复调用会把已归并的卡片再插一遍（实测 4 → 7，卡片重复）。
    //   幂等是硬要求：切会话/重连可能不止一次走到这里。
    if (m._turnHead) continue;
    m.tools = [];
    m.tool_calls.forEach((tc) => {
      const fn = (tc && tc.function) || {};
      let input = fn.arguments;
      if (typeof input === 'string') {
        const raw = input.trim();
        // 空 arguments 是"无参数"，不能落到 _raw 兜底（否则卡片里会多出一段空白原文）
        if (!raw) input = {};
        else {
          try { input = JSON.parse(raw); } catch (e) { input = { _raw: truncate(raw, 2000) }; }
        }
      }
      if (!input || typeof input !== 'object') input = {};
      const output = results[tc.id] || '';
      // 拒绝是唯一能从落盘内容反推出来的终态；其余一律视为已完成
      const status = output.trim() === '[用户拒绝了该操作]' ? 'denied' : 'done';
      m.tools.push({ tool_id: tc.id, name: fn.name || 'tool', input: input, status: status, output: output });
    });
  }
  // 文件卡片按"轮"（两条 user 之间）复原。
  // 实时渲染里一整轮只有一个气泡、共用一份 files；落盘却拆成多条 assistant。
  // 做法：先在整轮范围内累积（与实时完全一致），再把每个文件**只挂到首次打开它的
  // 那条消息**上 —— 否则同一个文件会在 Read / Edit 两条消息上各出现一次。
  let turn = [];
  const flushTurn = () => {
    if (!turn.length) return;
    const acc = {};
    turn.forEach((m) => {
      (m.tools || []).forEach((t) => {
        try {
          // 与实时路径保持一致：Edit 从输出里解析"影响 X→Y 行"，
          // 否则刷新后文件卡片会丢掉 +N/-N 行数角标。
          const act = { tool_id: t.tool_id, name: t.name, input: t.input, status: t.status, output: t.output };
          if (t.name === 'Edit' && t.output) {
            const o = String(t.output);
            const mm = o.match(/影响\s*(\d+)\s*→\s*(\d+)\s*行/);
            const dm = o.match(/行数变化：([+-]?\d+)\s*行/);
            if (mm) { act.lineInfo = mm[1] + '→' + mm[2]; if (dm) act.lineDiff = dm[1]; }
          }
          updateFilesFromTool(
            { files: acc },
            { name: t.name, tool_id: t.tool_id, input: t.input, output: t.output, status: t.status },
            act,
            t.tool_id
          );
        } catch (e) { /* 单个工具出错不影响整条消息 */ }
      });
    });
    // 分发：按"谁开的挂谁那儿"；归属为空（旧会话）的放本轮首条
    const ownerOf = {};
    turn.forEach((m) => {
      (m.tools || []).forEach((t) => { ownerOf[String(t.tool_id)] = m; });
    });
    Object.keys(acc).forEach((p) => {
      const tid = acc[p] && acc[p].toolId;
      const target = (tid && ownerOf[String(tid)]) || turn[0];
      (target.files = target.files || {})[p] = acc[p];
    });
    // 一轮对话落盘时是"多条 assistant"（agent 每轮一条），实时渲染却只用一个气泡。
    // 刷新后若每条都补上模型徽章 + "✓ 回答完成"状态栏，同一轮里会重复好几遍，纯噪音。
    // 同一轮沿用同一个模型（server 按轮写 model_id），所以：徽章只在首条有意义，
    // 完成状态只在末条有意义 —— 中间的标记 _quiet，渲染时跳过这两处。
    for (let k = 1; k < turn.length - 1; k += 1) turn[k]._quiet = true;

    // ★★ 2026-09-30 修（主人截图「完成任务后没文字总结了，就是单纯列出这些东西」）：
    //   上面那段只解决了"徽章/状态栏重复"，**没有解决根本问题** ——
    //   一轮仍然被渲染成 N 个独立气泡。实时渲染里一整轮只有一个 state.activeMsg
    //   （`case 'text'` 往同一个 m.content 累加），所以那时最终总结就在眼前；
    //   刷新后按落盘每条 assistant 各建一行，实测某轮 N=143 个气泡，
    //   2616 字的最终交付说明被顶到 17852px 之外 —— 用户翻不到，
    //   观感就成了"只有一堆工具卡片清单，没有总结"。
    //
    //   现在把一轮合并回**一个**气泡，与实时渲染完全对齐：
    //     · 正文按时间顺序拼接（与实时的 m.content += ev.text 等价）
    //     · 工具按顺序累加（tool_id 全局唯一，不会串）
    //     · narr_break 切分点按"拼接后的绝对位置"重算 —— 实时路径里
    //       narr_break.len 记的就是当时 m.content 的长度，两者语义一致
    //     · 其余展示态字段（_notices/_diffs/_todos/thinking）一并归并
    //   被合并掉的尾巴标记 _hidden，不再单独占一行。
    if (turn.length > 1) {
      const head = turn[0];
      // ★★★ 先把 head 自己的原值**快照**下来，再清空重填。
      //   直接在循环里 `head.content += …` 是错的 —— 第一轮 k=0 时 m === head，
      //   读到的已经是刚被清空的空串，于是**本轮首段正文、首个工具、首个切分点
      //   全部蒸发**（实测"先看一下文件"和 t1 卡片凭空消失，最后总结的头一段也缺）。
      //   典型踩坑形态：就地累积 + 就地清空同一个对象。
      const _snap = {
        content: head.content || '',
        tools: (head.tools || []).slice(),
        narrBreaks: (head._narrBreaks || []).slice(),
        thinking: head.thinking || '',
        notices: (head._notices || []).slice(),
        diffs: (head._diffs || []).slice(),
        todos: (head._todos && head._todos.length) ? head._todos : null,
        files: head.files,
      };
      const mergedNotices = [];
      const mergedDiffs = [];
      let mergedTodos = null;
      head.content = '';
      head.tools = [];
      head._narrBreaks = [];
      head.thinking = '';
      for (let k = 0; k < turn.length; k += 1) {
        // k === 0 用快照，其余用消息自身的当前值
        const m = turn[k];
        const _content = (k === 0) ? _snap.content : (m.content || '');
        const _tools = (k === 0) ? _snap.tools : (Array.isArray(m.tools) ? m.tools : []);
        const _breaks = (k === 0) ? _snap.narrBreaks : (Array.isArray(m._narrBreaks) ? m._narrBreaks : []);
        const _thinking = (k === 0) ? _snap.thinking : (m.thinking || '');
        head.content += _content;
        // ★ narr_break **没有落盘**（落盘字段只有 role/content/tool_calls/…），
        //   所以不能指望 `m._narrBreaks`。但落盘结构本身提供了等价信息：
        //   每条 assistant 就是"当时说的一段话 + 紧接着要调的那些工具"，
        //   这与实时路径 narr_break 记的 (len=当时的 content 长度, tids=工具) 完全同构。
        //   于是就地重建切分点 —— 重建后渲染出的顺序与实时看到的逐字一致。
        const _ownTools = [];
        for (let t = 0; t < _tools.length; t += 1) _ownTools.push(_tools[t].tool_id);
        if (_breaks.length) {
          for (let b = 0; b < _breaks.length; b += 1) head._narrBreaks.push(_breaks[b]);
        } else if (_ownTools.length) {
          head._narrBreaks.push({ len: head.content.length, tids: _ownTools });
        }
        for (let t = 0; t < _tools.length; t += 1) head.tools.push(_tools[t]);
        if (_thinking) head.thinking += _thinking;
        const _notices = (k === 0) ? _snap.notices : (m._notices || []);
        if (_notices.length) mergedNotices.push.apply(mergedNotices, _notices);
        const _diffs = (k === 0) ? _snap.diffs : (m._diffs || []);
        if (_diffs.length) mergedDiffs.push.apply(mergedDiffs, _diffs);
        const _todos = (k === 0) ? _snap.todos : m._todos;
        if (Array.isArray(_todos) && _todos.length) mergedTodos = _todos;
        // 文件卡片：合并到 head（同一轮共用一份，与实时一致）
        if (m.files) head.files = Object.assign(head.files || {}, m.files);
        if (m !== head) {
          m._hidden = true;      // 不再单独渲染成气泡
          delete m.tools;
        }
      }
      if (_snap.files) head.files = Object.assign(head.files || {}, _snap.files);
      // ★ 打标：这个 head 已经完成合并，重复调用时不能再当"未复员的 assistant"
      //   走一遍上面的工具重建（会重复插卡片）。
      head._turnHead = true;
      head._turnSize = turn.length;
      if (mergedNotices.length) head._notices = mergedNotices;
      if (mergedDiffs.length) head._diffs = mergedDiffs;
      if (mergedTodos) head._todos = mergedTodos;
      // 末条的完成态要留在 head 上（否则整轮看不出"已完成"）
      const tail = turn[turn.length - 1];
      if (tail && tail !== head) {
        head._ts = head._ts || tail._ts;
        if (tail._phase) head._phase = tail._phase;
        if (tail._turnUsage) head._turnUsage = tail._turnUsage;
      }
    }
    turn = [];
  };
  for (let i = 0; i < msgs.length; i += 1) {
    const m = msgs[i];
    if (!m) continue;
    if (m.role === 'user' && !m._injected) { flushTurn(); continue; }
    // ★ 插话（追加对话）消息同样以 user 角色落盘，但它不是"新一轮的提问"，
    //   而是**正在跑的那一轮里的补充信息** —— 它由 loop 注入、不重启 agent。
    //   所以这里绝不能让它 flushTurn() 把当前气泡截断：否则刷新后一次插话
    //   会把"一个气泡"劈成两个，实时渲染与刷新后的样子对不上。
    //   `_injected` 由 loadConversation 按落盘的 token 字段还原。
    // ★ 已合并过的 head 直接进 turn 是**幂等漏洞**：二次调用时 turn 里又凑出
    //   多条，合并逻辑把 head 自己的 tools 再累加一遍（实测 4 → 7，卡片重复）。
    //   它是本轮的代表，只该被动地留在原地 —— 不进 turn、不参与再次合并。
    if (m.role === 'assistant' && !m._turnHead) turn.push(m);
  }
  flushTurn();
  return msgs;
}

// 刷新后右侧文件面板要跟实时一致：实时显示的是"当前这一轮"动过的文件
// （`updateFilePanel(state.activeMsg.files)`），所以复原时取最近一轮的并集。
function collectLastTurnFiles(msgs) {
  const out = {};
  for (let i = msgs.length - 1; i >= 0; i -= 1) {
    const m = msgs[i];
    if (!m) continue;
    if (m.role === 'user') break;          // 走到本轮的用户提问就停
    if (m.role === 'assistant' && m.files) Object.assign(out, m.files);
  }
  return out;
}

// 气泡内的实时活动列表（带加载图标）：正在阅读 / 编辑 / 执行 …，完成后显示结果摘要
function renderActivityList(acts) {
  const allDone = acts.length > 0 && acts.every((a) => a.status !== 'running');
  const cls = 'activity-list' + (allDone ? ' all-done' : '');
  return `<div class="${cls}">${acts.map(renderActivityItem).join('')}</div>`;
}
function renderActivityItem(a) {
  const meta = activityMeta(a);
  let statusCls, statusIcon;
  if (a.status === 'running') { statusCls = 'act-running'; statusIcon = '<span class="spin"></span>'; }
  else if (a.status === 'denied') { statusCls = 'act-denied'; statusIcon = '⛔'; }
  else { statusCls = 'act-done'; statusIcon = '✓'; }
  const detail = meta.detail ? `<span class="act-detail">${escapeHtml(meta.detail)}</span>` : '';
  return `<div class="activity-item ${statusCls}">` +
    `<span class="act-icon">${meta.icon}</span>` +
    `<span class="act-text">${escapeHtml(meta.label)}</span>` + detail +
    `<span class="act-status">${statusIcon}</span></div>`;
}
function activityMeta(a) {
  const name = a.name || 'tool';
  const input = a.input || {};
  const running = a.status === 'running';
  let icon = '🔧', label;
  switch (name) {
    case 'Read': icon = '📄'; label = (running ? '正在读取 ' : '已读取 ') + (input.path || '文件'); break;
    case 'Edit': icon = '✏️'; label = (running ? '正在编辑 ' : '已编辑 ') + (input.path || '文件'); break;
    case 'Bash': icon = '⚡'; label = (running ? '正在执行 ' : '已执行 ') + (input.command ? truncate(input.command, 50) : '命令'); break;
    case 'Glob': icon = '🔍'; label = (running ? '正在查找 ' : '已查找 ') + (input.pattern || '文件'); break;
    case 'Grep': icon = '🔍'; label = (running ? '正在搜索 ' : '已搜索 ') + (input.pattern || '代码'); break;
    case 'WebSearch': icon = '🌐'; label = (running ? '正在联网搜索 ' : '已联网搜索 ') + (input.query ? truncate(input.query, 40) : '网络'); break;
    case 'ImageGen': icon = '🎨'; label = (running ? '正在生成图片 ' : '已生成图片 ') + (input.prompt ? truncate(input.prompt, 40) : ''); break;
    default: label = (running ? '正在调用 ' : '已调用 ') + name;
  }
  if (a.status === 'denied') label = '已拒绝：' + (input.path || name);
  let detail = '';
  if (name === 'Edit' && a.lineInfo) {
    if (a.lineDiff) {
      const diffNum = parseInt(a.lineDiff);
      const diffColor = diffNum > 0 ? '#2db55c' : (diffNum < 0 ? '#e74c3c' : 'var(--muted)');
      const diffSign = diffNum > 0 ? '+' : '';
      detail = `<span style="color:${diffColor};font-weight:700;">${diffSign}${diffNum} 行</span>`;
    } else {
      detail = `影响 ${a.lineInfo} 行`;
    }
  }
  return { icon, label, detail };
}

function renderTool(t, msg) {
  // 'error' 以前没登记 → 落到兜底的 ⏳，已结束的工具永远转圈，看着像卡死
  const statusMap = { running: '⏳', done: '✅', denied: '⛔', error: '⚠️' };
  const statusIcon = statusMap[t.status] || '⏳';
  const toolId = 'tool_' + Math.random().toString(36).slice(2, 8);
  const inputStr = t.input ? escapeHtml(fmtInput(t.input)).slice(0, 600) : '';
  const outputStr = (t.status === 'done' && t.output) ? escapeHtml(t.output).slice(0, 1200) : '';
  const summary = t.input ? truncate(fmtInput(t.input).replace(/\n/g, ' '), 50) : '';

  // ★ 人话翻译（2026-09-25 主人要求：不懂技术的用户也要看得懂）
  //   主文案 = 人话（"改「身份管理弹窗」"），真实路径/命令降为副行保留
  //   —— 只翻成人话而抹掉技术细节是另一种信息丢失，技术用户需要能查证。
  let plain = null;
  if (typeof plainToolAction === 'function') {
    try { plain = plainToolAction(t.name, t.input); } catch (e) { plain = null; }
  }
  let stageIcon = '🔧';
  if (plain && plain.icon) {
    stageIcon = plain.icon;                    // 工具自带图标优先（如等待=⏳）
  } else if (typeof plainStage === 'function') {
    try {
      const st = plainStage(t.name);
      if (st && st.icon) stageIcon = st.icon;
    } catch (e) { /* 保持 🔧 */ }
  }
  const titleText = (plain && plain.text) ? plain.text : String(t.name || '');
  const subText = (plain && plain.sub) ? plain.sub : summary;
  // ★ 默认折叠：用户一般只看结果，工具的输入/输出细节想看再点开。
  //   展开状态记录在 msg._toolsExpanded（key 用稳定的 tool_id），流式重渲染不丢失。
  const key = String(t.tool_id || (t.name + '_' + (msg ? (msg.tools || []).indexOf(t) : 0)));
  const expanded = !!((msg && msg._toolsExpanded) || {})[key];
  const collapsedCls = expanded ? '' : ' tool-collapsed';
  const ts = (msg && msg._ts) ? msg._ts : '';
  return `<div class="tool-block tool-${t.status || 'done'}${collapsedCls}" data-tool-id="${toolId}" data-tool-key="${escapeHtml(key)}" data-tool-ts="${escapeHtml(ts)}">
    <div class="tool-header" data-toggle="tool">
      <span class="tool-status-icon">${statusIcon}</span>
      <span class="tool-name">${stageIcon} ${escapeHtml(titleText)}</span>
      ${subText ? '<span class="tool-summary">' + escapeHtml(subText) + '</span>' : ''}
      <span class="tool-chevron">▼</span>
    </div>
    <div class="tool-body">
      ${inputStr ? '<div class="tool-section-label">输入</div><div class="tool-out">' + inputStr + '</div>' : ''}
      ${outputStr ? '<div class="tool-section-label">输出</div><div class="tool-out">' + outputStr + '</div>' : ''}
    </div>
  </div>`;
}

function clearMessages() {
  const welcome = document.getElementById('welcomeScreen');
  const loader = document.getElementById('historyLoader');
  el.messages.innerHTML = '';
  if (welcome) el.messages.appendChild(welcome);
  // innerHTML='' 会把加载提示一起清掉，得放回去，否则再也补不了更早历史
  if (loader) {
    loader.hidden = true;
    el.messages.appendChild(loader);
  }
  // 换会话 / 清空后窗口要重新算，不能沿用上一段历史的条数
  state._histCount = 0;
}

// buildRow 抛异常时的兜底行（纯文本渲染，不依赖 Markdown 管线）
function _buildFallbackRow(m) {
  const row = document.createElement('div');
  row.className = 'msg-row ' + (m.role || 'assistant');
  try {
    const bubble = document.createElement('div');
    bubble.className = 'msg-bubble';
    const header = document.createElement('div');
    header.className = 'msg-header';
    if (m.model_id) {
      const badge = document.createElement('div');
      badge.className = 'msg-model';
      badge.textContent = '🤖 ' + (typeof modelLabel === 'function' ? modelLabel(m.model_id) : m.model_id);
      header.appendChild(badge);
    }
    const isDone = m._phase === 'done' || m._phase === 'stopped' || m._phase === 'error' || (!m._phase && !!m.content);
    if (isDone && m.content) {
      const actions = document.createElement('div');
      actions.className = 'msg-actions';
      actions.innerHTML = '<button class="msg-action-btn" data-act="copy">📋 复制</button><button class="msg-action-btn" data-act="regen">🔄 重新生成</button><button class="msg-action-btn" data-act="fork" title="分叉对话：把这条回复之前的内容复制成一个新会话，原对话保持不变（相当于给对话开分支，随时回来）">🌿 分叉</button>';
      header.appendChild(actions);
    }
    bubble.appendChild(header);
    const contentDiv = document.createElement('div');
    contentDiv.className = 'bubble-content';
    contentDiv.innerHTML = '<div class="msg-content">' + escapeHtml(m.content || '[渲染失败]') + '</div>';
    bubble.appendChild(contentDiv);
    row.appendChild(bubble);
    if (m._ts) {
      const ts = document.createElement('div');
      ts.className = 'msg-timestamp';
      ts.textContent = (typeof formatTime === 'function' ? formatTime(m._ts) : '');
      row.appendChild(ts);
    }
  } catch (e2) {
    row.innerHTML = '<div class="msg-bubble"><div class="bubble-content"><div class="msg-content">'
      + escapeHtml(m.content || '[渲染失败]') + '</div></div></div>';
  }
  return row;
}

/**
 * 渲染全部消息。
 * 与旧实现的区别：不再"清空 + 全量重建"，而是对每条消息做一次复用判定——
 * 渲染输入（内容/状态/工具数/活动数…见 _rowKey）未变的行直接沿用原 DOM 节点，
 * 只有真正变化的行才重新构建。对长会话而言，每轮刷新从 O(n) 重建降到 O(变化数)。
 */
function renderAll(skipScroll) {
  const welcome = document.getElementById('welcomeScreen');
  const rows = [];
  const kept = new Set();

  // ── 长历史窗口化 ──
  // 会话攒到几千条时，首屏一次性构建全部行会把主线程卡住，而用户第一眼
  // 只看得到最近这几屏。这里只渲染最近 N 条，更早的等用户真滚上去再补
  // （见 _loadMoreHistory）。计数挂在 state 上，测试注入时也能覆盖。
  // ★ 窗口按"可见行"计数，绝不按原始条数。
  //   一轮对话在落盘里是几十上百条 assistant（每条=一段话+紧接着的工具），
  //   复原时会被合并回一个气泡、其余标 _hidden。若按原始条数切窗口，
  //   光这一轮就把 80 个额度吃光 —— 装着最终总结的那个气泡被挤出首屏，
  //   用户看到的就是"只剩一堆工具卡片、没有文字总结"。
  const _page = state._histPage || (state._histPage = 80);
  const _total = _visibleCount(state.messages.length);
  if (!state._histCount || state._histCount <= 0) {
    state._histCount = Math.min(_page, _total);
  }
  if (state._histCount > _total) state._histCount = _total;
  const _start = _windowStart(state._histCount);
  const _visible = state.messages.slice(_start);

  _visible.forEach((m) => {
    const tracked = _rowOf.get(m);
    let row = null;
    if (tracked && tracked.isConnected && _rowMatches(tracked, m)) {
      row = tracked;                       // 复用：不重跑 Markdown / 代码高亮
      _renderStats.recycle += 1;
    } else {
      try {
        row = _makeRow(m);
      } catch (e) {
        console.error('buildRow failed for message', m, e);
        row = _buildFallbackRow(m);
      }
      _renderStats.rebuild += 1;
    }
    rows.push(row);
    kept.add(row);
  });

  // 上面还有更早历史时，显示"继续上滚加载"的提示行
  // 计数要扣掉隐藏行（role:'tool' 的原始结果），否则会显示"上面还有 0 条"
  const loader = document.getElementById('historyLoader');
  const _earlier = _start - state.messages.slice(0, _start).filter((m) => m && m._hidden).length;
  const showLoader = !!(loader && _earlier > 0);
  if (loader) {
    if (showLoader) {
      kept.add(loader);
      loader.hidden = false;
      const hlText = loader.querySelector('.hl-text');
      if (hlText) hlText.textContent = '上面还有 ' + _earlier + ' 条，继续上滚加载';
    } else {
      loader.hidden = true;
    }
  }

  // 1) 移除不再需要的旧行（被删除的消息、showBalanceBlock 这类临时行）
  Array.from(el.messages.children).forEach((ch) => {
    if (ch === welcome) return;
    if (!kept.has(ch)) ch.remove();
  });

  // 2) 让各行回到正确顺序。已经在正确位置的行原地不动 —— 不重挂载，
  //    连工具输出/代码块内部的滚动位置都不会丢。
  if (welcome && welcome.parentNode !== el.messages) el.messages.appendChild(welcome);
  if (welcome && el.messages.firstElementChild !== welcome) {
    el.messages.insertBefore(welcome, el.messages.firstElementChild);
  }
  let ref = welcome ? welcome.nextElementSibling : el.messages.firstElementChild;
  // 加载提示固定排在所有消息行之前
  if (showLoader) {
    if (ref !== loader) el.messages.insertBefore(loader, ref);
    ref = loader.nextElementSibling;
  }
  for (let i = 0; i < rows.length; i += 1) {
    const row = rows[i];
    if (row === ref) ref = ref.nextElementSibling;
    else el.messages.insertBefore(row, ref);
  }
  if (welcome) welcome.hidden = state.messages.length > 0;

  // ★ 活跃行定位改为查映射表。
  // 旧实现用 el.messages.children[idx]，而欢迎屏常驻为 children[0]，
  // 索引整体偏移 1 —— 一旦流式中途发生重建，流式内容会被写进上一条消息。
  if (state.streaming && state.activeMsg) {
    const row = _rowOf.get(state.activeMsg);
    state.activeRow = (row && row.isConnected) ? row : null;
    state.activeBubble = state.activeRow ? state.activeRow.querySelector('.bubble-content') : null;
  }

  // 加载更早历史时会自己维护滚动位置，这里不能再把视图拉到底
  if (!skipScroll) scrollBottom();
}

// 滚到接近顶部时补一批更早的历史。
// 关键：补完必须按新增高度把 scrollTop 补回去，否则视图会突然跳到别处，
// 用户刚看的位置就丢了 —— 这是"加载更多"最常见的翻车点。
function _loadMoreHistory() {
  // 与 renderAll 同一口径：窗口计数只算"可见行"
  const total = _visibleCount(state.messages.length);
  const shown = state._histCount || 0;
  if (total - shown <= 0) return false;
  const page = state._histPage || 80;
  const prevH = el.messages ? el.messages.scrollHeight : 0;
  state._histCount = Math.min(total, shown + page);
  renderAll(true);
  if (el.messages) {
    const delta = el.messages.scrollHeight - prevH;
    if (delta > 0) el.messages.scrollTop += delta;
  }
  return true;
}

// ===================== 代码块「应用到文件」 =====================
// 点击 📝 应用 → 在代码块下方展开路径输入条 → 写入项目文件
document.addEventListener('click', (e) => {
  const btn = e.target.closest('.code-apply-btn');
  if (!btn) return;
  const wrap = btn.closest('.code-block-wrapper');
  if (!wrap) return;
  // 再次点击收起
  const exist = wrap.querySelector('.code-apply-bar');
  if (exist) { exist.remove(); return; }
  // 关掉其它已展开的输入条，保持界面干净
  document.querySelectorAll('.code-apply-bar').forEach(b => b.remove());

  const suggest = guessApplyPath(wrap);
  const bar = document.createElement('div');
  bar.className = 'code-apply-bar';
  bar.innerHTML = '<input class="cab-input" type="text" spellcheck="false" placeholder="相对项目路径，如 src/app.js"'
    + ' value="' + escapeHtml(suggest) + '">'
    + '<button class="cab-btn cab-ok" type="button">写入</button>'
    + '<button class="cab-btn cab-cancel" type="button">取消</button>';
  wrap.appendChild(bar);
  const input = bar.querySelector('.cab-input');
  if (input) { input.focus(); if (suggest) input.setSelectionRange(suggest.length, suggest.length); }

  bar.querySelector('.cab-cancel').onclick = () => bar.remove();
  bar.querySelector('.cab-ok').onclick = async () => {
    const path = (input.value || '').trim();
    if (!path) { showToast('请先填写文件路径', 'error'); input.focus(); return; }
    const pre = wrap.querySelector('.code-block');
    const content = pre ? pre.textContent : '';
    const okBtn = bar.querySelector('.cab-ok');
    okBtn.disabled = true;
    okBtn.textContent = '写入中…';
    try {
      const r = await fetch('/api/file/write', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, content, project_dir: state.projectDir, create: true }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok || data.ok === false) {
        showToast(data.error || data.message || '写入失败', 'error');
        okBtn.disabled = false;
        okBtn.textContent = '写入';
        return;
      }
      showToast('已写入 ' + path, 'ok');
      bar.remove();
      // 同步刷新文件树/预览（如果存在刷新函数）
      if (typeof refreshFileTree === 'function') { try { refreshFileTree(); } catch (_) {} }
    } catch (err) {
      showToast('写入失败：' + err, 'error');
      okBtn.disabled = false;
      okBtn.textContent = '写入';
    }
  };
  // 回车 = 写入，Esc = 取消
  input.onkeydown = (ev) => {
    if (ev.key === 'Enter') { ev.preventDefault(); bar.querySelector('.cab-ok').click(); }
    else if (ev.key === 'Escape') { ev.preventDefault(); bar.remove(); }
    ev.stopPropagation();
  };
});

// 推断「应用到文件」的默认路径：优先本消息最近改动的文件，其次最近打开的文件
function guessApplyPath(wrap) {
  const ts = wrap.dataset ? wrap.dataset.msgTs : '';
  const m = ts ? state.messages.find((x) => String(x._ts) === String(ts)) : null;
  if (m) {
    if (m._diffs && m._diffs.length) {
      const last = m._diffs[m._diffs.length - 1];
      if (last && last.file_path) return String(last.file_path);
    }
    if (m.files) {
      const keys = Object.keys(m.files);
      const edited = keys.filter((k) => m.files[k] && m.files[k].kind === 'edit');
      const pick = edited.length ? edited[edited.length - 1] : (keys.length ? keys[keys.length - 1] : '');
      if (pick) return String(pick);
    }
  }
  return '';
}

// Code block copy button event delegation
document.addEventListener('click', (e) => {
  const btn = e.target.closest('.code-copy-btn');
  if (!btn) return;
  const pre = btn.closest('.code-block-wrapper')?.querySelector('.code-block');
  if (!pre) return;
  navigator.clipboard.writeText(pre.textContent).then(() => {
    btn.textContent = '✅';
    setTimeout(() => { btn.textContent = '📋'; }, 1500);
    showToast('代码已复制', 'ok');
  });
});

// 表格复制按钮：把渲染好的表格复制成 TSV（制表符分隔），Excel/WPS 粘贴直接分列
document.addEventListener('click', (e) => {
  const btn = e.target.closest('.md-table-copy-btn');
  if (!btn) return;
  const table = btn.closest('.md-table-wrap')?.querySelector('.md-table');
  if (!table) return;
  const tsv = Array.from(table.querySelectorAll('tr')).map((tr) =>
    Array.from(tr.querySelectorAll('th,td')).map((c) => (c.textContent || '').trim()).join('\t')
  ).join('\n');
  navigator.clipboard.writeText(tsv).then(() => {
    btn.textContent = '✅';
    setTimeout(() => { btn.textContent = '📋'; }, 1500);
    showToast('表格已复制，粘贴到 Excel 可直接分列', 'ok');
  });
});

// ===================== 任务完成提醒（标题闪烁 + 提示音） =====================
// 场景：AI 跑长任务时用户切走了，回来才发现早完成了。
// 仅在页面不可见（document.hidden）时触发；回到页面自动停止并恢复标题。
let _doneBlinkTimer = null;
function startDoneBlink(prefix) {
  if (!document.hidden) return;
  const orig = document.title;
  if (_doneBlinkTimer) clearInterval(_doneBlinkTimer);
  let on = false;
  _doneBlinkTimer = setInterval(() => {
    on = !on;
    document.title = on ? (prefix + ' ' + orig) : orig;
  }, 900);
  const stop = () => {
    if (_doneBlinkTimer) { clearInterval(_doneBlinkTimer); _doneBlinkTimer = null; }
    document.title = orig;
    window.removeEventListener('focus', stop);
    document.removeEventListener('visibilitychange', onVis);
  };
  const onVis = () => { if (!document.hidden) stop(); };
  window.addEventListener('focus', stop);
  document.addEventListener('visibilitychange', onVis);
}
function playDoneBeep(double) {
  // 本地 WebAudio 短音，无任何外部资源；浏览器可能要求用户先交互过才发声，失败静默
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    const ctx = new Ctx();
    const beep = (freq, delay) => {
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.connect(g); g.connect(ctx.destination);
      o.type = 'sine'; o.frequency.value = freq;
      const t0 = ctx.currentTime + delay;
      g.gain.setValueAtTime(0.0001, t0);
      g.gain.exponentialRampToValueAtTime(0.14, t0 + 0.03);
      g.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.32);
      o.start(t0); o.stop(t0 + 0.35);
    };
    beep(880, 0);
    if (double) beep(660, 0.38);
    setTimeout(() => { try { ctx.close(); } catch (e) {} }, 1200);
  } catch (e) { /* ignore */ }
}

// ===================== 发送 / 流式 =====================
function checkBalanceBlock(mid) {
  const b = usageState.balances[mid];
  const thr = usageState.thresholds[mid] || 0;
  if (b && b.supported && b.ok && thr > 0 && Number(b.balance) < Number(thr)) {
    return { balance: Number(b.balance), threshold: Number(thr), currency: b.currency, sym: curSymbol(b.currency) };
  }
  return null;
}

function showBalanceBlock(block) {
  const row = buildRow({
    role: 'assistant',
    content: `⛔ 已拦截发送：当前模型余额 ${block.sym}${block.balance.toFixed(2)} 低于阈值 ${block.sym}${block.threshold.toFixed(2)}。` +
             `请充值，或在「📊 用量/余额」面板调高阈值。`,
    tools: [], thinking: '', images: [],
  });
  row.querySelector('.msg-bubble').classList.add('error-bubble');
  el.messages.appendChild(row);
  scrollBottom();
  el.usageBadge.classList.add('danger');
}

// 消息队列
const messageQueue = [];
let isProcessingQueue = false;

// 发送前确保文本为英文（省 token）。如果已经是英文则跳过。
async function ensureEnglish(text) {
  if (!text || text.length < 3) return text;
  const hasChinese = /[\u4e00-\u9fff\u3400-\u4dbf]/.test(text);
  if (!hasChinese) return text;
  try {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 8000);
    const resp = await fetch('/api/translate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, target: 'en', model_id: el.modelSelect.value }),
      signal: ctrl.signal,
    });
    clearTimeout(timer);
    if (resp.ok) {
      const data = await resp.json();
      if (data.translated && data.translated.trim()) {
        return data.translated.trim();
      }
    }
  } catch (e) { /* 失败或超时就用原文 */ }
  return text;
}

// ★ 发送按钮的两种语义：'inject'（任务执行中 = 插话）/ 'send'（空闲 = 普通发送）。
//   不切标签的话，用户不知道此刻按下去是"补一句"还是"新开一轮"。
function setSendButtonMode(mode) {
  if (!el.btnSend) return;
  if (mode === 'inject') {
    el.btnSend.textContent = '插话';
    el.btnSend.classList.add('btn-inject-mode');
    el.btnSend.title = '任务执行中：发送＝插话，AI 会带着你的补充继续回答；'
      + 'Alt+Enter＝排队（等当前任务跑完再发）';
  } else {
    el.btnSend.textContent = '发送';
    el.btnSend.classList.remove('btn-inject-mode');
    el.btnSend.title = 'Enter 发送（任务执行中发送＝插话，AI 带着你的补充继续）';
  }
}

// ★ 插话（追加对话）：把运行中的补充信息送进正在执行的那一轮。
//   与 sendMessage 的区别：不新开一轮、不重置 state.activeMsg / _streamGen，
//   当前 SSE 流保持不动（AI 那边只是多收到一条用户消息继续跑）。
async function injectMessage(text) {
  const m0 = state.activeMsg;
  if (!state.convId || !state.turnId) {
    // 还没拿到 conv_created / turn_id（刚点发送的头几百毫秒），此时注入没有落脚点。
    // 不静默吞掉：明确告诉用户没送出去，并把内容退回输入框，别让人以为发出去了。
    showToast('⚠️ 对话刚启动，插话未送达，请稍后再试（内容已放回输入框）', 'error');
    try { if (!el.input.value.trim()) el.input.value = text; } catch (e) { /* ignore */ }
    return;
  }

  // 先本地落一条气泡：给即时反馈，也保证刷新前后一致。
  // _pending 表示"还没收到服务端回执"，收到 reply 事件后清除。
  const msg = { role: 'user', content: text, images: [], _ts: Date.now(), _injected: true, _pending: true };
  state.messages.push(msg);
  _appendMessageRow(msg);
  scrollBottom();

  const clearPending = () => {
    msg._pending = false;
    try { renderAll(); } catch (e) { /* ignore */ }
  };

  try {
    const resp = await fetch('/api/inject', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversation_id: state.convId, turn_id: state.turnId, text }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data || data.ok === false) {
      clearPending();
      msg._injectFailed = true;
      msg._notices = [(data && data.error) || ('插话失败：HTTP ' + resp.status)];
      try { renderAll(); } catch (e) { /* ignore */ }
      showToast('插话失败：' + ((data && data.error) || resp.status), 'error');
      return;
    }
    // 服务端确认已进队列。真正的"AI 已收到"回执走 SSE 的 inject_ack 事件；
    // 但那条事件万一没到（比如这轮恰好收尾），也不该让气泡一直转圈。
    setTimeout(() => { if (msg._pending) clearPending(); }, 8000);
  } catch (e) {
    clearPending();
    msg._injectFailed = true;
    msg._notices = ['插话请求失败：' + (e && e.message ? e.message : e)];
    try { renderAll(); } catch (err) { /* ignore */ }
    showToast('插话请求失败', 'error');
  }
}

async function sendMessage(text, images, opts) {
  text = (text || '').trim();
  if (!text && (!images || !images.length)) return;

  // ★ 正在运行 → 默认走「插话」：不打断 AI、不排队等它跑完，而是把这条补充
  //   信息注入到**正在跑的那一轮**里，AI 会带着它继续回答原来的问题。
  //   旧行为（排队等完成）保留在 opts.queue 下：长任务跑完后想接着提新问题时，
  //   "排队"才是对的语义。用户可在输入区用 ⌥/Alt+Enter 强制排队。
  if (state.streaming) {
    if (opts && opts.queue) {
      const queued = { text, images: images ? images.map(i => ({...i})) : [], opts };
      messageQueue.push(queued);
      const qMsg = { role: 'queued', content: text, queue_pos: messageQueue.length };
      state.messages.push(qMsg);
      _appendMessageRow(qMsg);   // 只追加本行，不再全量重建
      scrollBottom();
      return;
    }
    await injectMessage(text);
    return;
  }

  // 余额低于阈值 → 客户端预拦截
  const blk = checkBalanceBlock(activeModelId());
  if (blk) { showBalanceBlock(blk); return; }

  // ★ 2026-09-24 完美项目修：双源不一致——sendMessage 新一轮 chat 启动时
  //   从 messages 末尾派生 state.todos（单一权威来源 = messages，最后一条
  //   assistant 的 _todos）。否则上一轮 chat 跑完后 state.todos 残留在内存，
  //   本轮 chat 跑到一半/没 todo_update 时显示旧任务；现在 sendMessage 一进来
  //   就同步刷新，杜绝这种"上一轮的待办一直挂着"的视觉残留。
  //   ★ 插话模式（state.streaming=true 上方 return 过）不走这里——保留当前轮的 state.todos。
  try {
    let _lastTodoMsg = null;
    for (let _i = state.messages.length - 1; _i >= 0; _i--) {
      const _mm = state.messages[_i];
      if (_mm.role === 'assistant' && Array.isArray(_mm._todos) && _mm._todos.length) {
        _lastTodoMsg = _mm;
        break;
      }
    }
    state.todos = _lastTodoMsg ? _lastTodoMsg._todos.slice() : [];
    if (typeof renderTodos === 'function') renderTodos();
  } catch (e) { /* ignore：渲染异常不影响发送主流程 */ }

  // 流代数：本次 sendMessage 的唯一标识。
  // 如果 processNextQueued 启动了新的 sendMessage，_streamGen 会自增，
  // 旧 sendMessage 末尾的 finishStream 调用会被跳过，避免竞态条件。
  state.streaming = true;
  _lastRenderedContent = '';
  state.aborting = false;
  state.turnId = null;   // 新一轮开始：旧 turn 作废，等 conv_created 下发新的
  // ★ 不再禁用发送按钮：流式期间它的语义是「插话」（把补充送进正在跑的这一轮）。
  //   以前禁用是因为流式期间唯一可做的事是排队；现在插话成为默认行为，
  //   按钮必须保持可点，否则用户想补料根本没有入口。
  el.btnSend.disabled = false;
  el.btnAbort.hidden = false;
  el.btnAbort.disabled = false;
  el.btnAbort.innerHTML = '<span class="abort-icon"></span>停止';

  const myGen = ++_streamGen;
  el.convTitle.textContent = state.convId ? el.convTitle.textContent : (text.slice(0, 30) || '新对话');

  // 把用户消息加入视图（显示原文）
  const userMsg = { role: 'user', content: text, images: images ? images.map((i) => ({ ...i })) : [], _ts: Date.now() };
  state.messages.push(userMsg);
  _appendMessageRow(userMsg);   // 只追加本行，不再全量重建

  // 创建助手气泡，带上实时活动与文件面板
  const asstMsg = { role: 'assistant', content: '', thinking: '', tools: [], images: [], activities: [], files: {}, _ts: Date.now(), _phase: 'thinking' };
  asstMsg.model_id = el.modelSelect.value;
  state.messages.push(asstMsg);
  state.activeMsg = asstMsg;
  const row = _appendMessageRow(asstMsg);
  state.activeRow = row;
  state.activeBubble = row.querySelector('.bubble-content');
  scrollBottom();

  // 立即给出"模型正在思考"的反馈（首个 token 到达前）
  showThinkingPlaceholder();
  setStatus('🤔 模型正在思考…', 'thinking');
  // ★ 发送按钮在流式期间语义变了（发送＝插话给正在跑的这一轮）：
  //   不改标签的话用户会以为这条消息会"排队等它跑完"，从而不敢在任务中途补料。
  setSendButtonMode('inject');

  // 发送前确保转成英文以省 token（在 UI 已渲染后才做，避免界面卡住）
  const sendText = await ensureEnglish(text);

  const payload = {
    conversation_id: state.convId,
    message: sendText,
    images: images || [],
    project_dir: state.projectDir,
    model_id: el.modelSelect.value,   // 允许同一会话切换到其它模型继续
    direct_image: !!(opts && opts.directImage),
    image_prompt: (opts && opts.imagePrompt) || '',
    image_size: (opts && opts.imageSize) || '',
    background: !!(opts && opts.background),
  };
  const ctrl = new AbortController();
  state.abortCtrl = ctrl;
  try {
    const resp = await fetch('/api/chat/agent', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal: ctrl.signal,
    });
    if (!resp.ok) { handleEvent({ type: 'error', message: `HTTP ${resp.status}` }); if (myGen === _streamGen) finishStream(); return; }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = '';
    // 超时保护：60秒无数据自动结束
    let idleTimer = null;
    const resetIdle = () => {
      if (idleTimer) clearTimeout(idleTimer);
      idleTimer = setTimeout(() => {
        if (state.streaming && myGen === _streamGen) {
          console.warn('Stream idle timeout, force finish');
          finishStream();
        }
      }, 60000);
    };
    resetIdle();
    state._streamEnded = false;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!state.streaming) break;  // 超时或外部强制停止后立即退出
      resetIdle();
      buf += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf('\n\n')) >= 0) {
        const chunk = buf.slice(0, idx); buf = buf.slice(idx + 2);
        chunk.split('\n').filter((l) => l.startsWith('data:')).forEach((l) => {
          const json = l.slice(5).trim();
          if (!json) return;
          try { handleEvent(JSON.parse(json)); } catch (e) { /* ignore */ }
        });
      }
      // stream_end 事件已处理，立即退出 while 循环，避免等待 reader done
      if (state._streamEnded) break;
    }
    if (idleTimer) clearTimeout(idleTimer);
  } catch (e) {
    // 用户主动停止（AbortController）属于正常中止，不显示错误
    if (e && e.name === 'AbortError') {
      if (state.activeMsg) {
        state.activeMsg._stopped = true;
        state.activeMsg._phase = 'stopped';
        if (!state.activeMsg.content && !state.activeMsg.thinking) {
          state.activeMsg.content = '⏹ 已停止生成';
        } else {
          state.activeMsg.content += '\n\n⏹ 已停止生成';
        }
      }
      setStatus('⏹ 已停止', 'stopped');
      renderActive();   // 通过重建整行刷新（避免写到已被替换的旧节点）
    } else {
      handleEvent({ type: 'error', message: String(e) });
    }
  }
  // 只有当前流代数匹配时才调用 finishStream，避免旧流的 finishStream 干扰新流
  if (myGen === _streamGen) {
    finishStream();
  }
}

// 后台任务通知通道：独立于 chat SSE，任务在后台线程跑完后由服务端推送 background_done

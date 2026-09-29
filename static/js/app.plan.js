'use strict';
function showPlan(ev) {
  state.planId = ev.plan_id;
  const plan = ev.plan || {};
  el.planSummary.textContent = plan.summary || '';
  // 渲染步骤列表
  const steps = plan.steps || [];
  el.planSteps.innerHTML = steps.map((s, i) => `
    <div class="plan-step">
      <div class="plan-step-num">${i + 1}</div>
      <div class="plan-step-body">
        <div class="plan-step-title">${escapeHtml(s.title || '')}</div>
        <div class="plan-step-detail">${escapeHtml(s.detail || '')}</div>
        ${s.files && s.files.length ? `<div class="plan-step-files">📄 ${s.files.map(f => escapeHtml(f)).join(', ')}</div>` : ''}
      </div>
    </div>
  `).join('');
  openModal('planModal');
}

async function resolvePlan(decision) {
  const pid = state.planId;
  state.planId = null;
  closeModal('planModal');
  // ★ 用户已表态：清掉待审批标记，让气泡相位回到正常轨道
  try {
    const m = state.activeMsg;
    if (m && m._awaitingPlan) {
      m._awaitingPlan = false;
      if (m._phase === 'awaiting_plan') m._phase = decision ? 'working' : 'thinking';
      renderActive();
    }
  } catch (e) { /* ignore */ }
  // 无论本地状态如何，都不要让"待审批"提示留在界面上
  _hidePendingPlanHint();
  if (pid) {
    await fetch('/api/plan', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ plan_id: pid, decision }),
    });
    if (decision) {
      setStatus('✅ 计划已批准，开始执行…', 'tool');
    } else {
      setStatus('❌ 计划已拒绝，等待调整…', 'tool');
    }
  }
}

// ============ 待审批计划的"可回看"入口 ============
// plan_ready 是随聊天 SSE 一次性下发的事件：用户刷新页面、切标签或断线重连后，
// 那个弹窗就再也回不来了 —— 而 agent 正在后端 plan_callback 里阻塞等待。
// 结果是两边互相干等。这里在启动 / 重连 / 切会话时主动拉一次，把漏掉的补弹出来。
let _pendingPlanHintEl = null;

function _hidePendingPlanHint() {
  if (_pendingPlanHintEl && _pendingPlanHintEl.parentNode) {
    _pendingPlanHintEl.parentNode.removeChild(_pendingPlanHintEl);
  }
  _pendingPlanHintEl = null;
}

function _showPendingPlanHint(count) {
  _hidePendingPlanHint();
  if (!count) return;
  const bar = document.createElement('div');
  bar.className = 'pending-plan-hint';
  bar.textContent = `📋 有 ${count} 份计划正在等待你审批，点此查看`;
  bar.style.cssText = 'position:fixed;left:50%;transform:translateX(-50%);bottom:84px;z-index:9999;' +
    'padding:8px 16px;border-radius:20px;cursor:pointer;font-size:13px;' +
    'background:#f59e0b;color:#fff;box-shadow:0 4px 14px rgba(0,0,0,.18)';
  bar.addEventListener('click', () => checkPendingPlans(true));
  document.body.appendChild(bar);
  _pendingPlanHintEl = bar;
}

async function checkPendingPlans(force) {
  try {
    const qs = state.convId ? `?conversation_id=${encodeURIComponent(state.convId)}` : '';
    const r = await fetch('/api/plan/pending' + qs);
    if (!r.ok) return;
    const data = await r.json();
    const plans = (data && data.plans) || [];
    if (!plans.length) {
      _hidePendingPlanHint();
      return;
    }
    // 只有当前没有弹窗在展示时才自动弹，避免打断用户正在做的事
    if (!state.planId || force) {
      const p = plans[0];
      showPlan({ plan_id: p.plan_id, plan: p.plan });
      if (plans.length > 1) _showPendingPlanHint(plans.length);
    } else {
      _showPendingPlanHint(plans.length);
    }
  } catch (e) { /* 网络失败静默：这只是补漏，不阻塞主流程 */ }
}

// ===================== Todo 列表 =====================

// 依赖图：算出每个 pending 任务还在等谁（后端 TaskWrite 已按同一套规则算过，
// 这里只是把它显示出来，保证界面和模型看到的口径一致）
function _todoWaitingMap(todos) {
  const st = {};
  (todos || []).forEach(t => { st[String(t.id)] = t.status || 'pending'; });
  const out = {};
  (todos || []).forEach(t => {
    if ((t.status || 'pending') !== 'pending') return;
    const unmet = (t.depends_on || []).filter(d => st[String(d)] !== 'completed');
    if (unmet.length) out[String(t.id)] = unmet.map(String);
  });
  return out;
}

function renderTodos() {
  if (!state.todos || state.todos.length === 0) {
    // ★ 2026-09-29 修：隐藏面板时必须**同时清空列表**。
    //   旧代码只 hidden=true 就 return，残留的 innerHTML 留在了 DOM 里；
    //   一旦面板被重新显示就会露出一批过期的旧任务行。
    el.todoPanel.hidden = true;
    el.todoList.innerHTML = '';
    return;
  }
  el.todoPanel.hidden = false;
  const priorityIcon = { high: '🔴', medium: '🟡', low: '🟢' };
  const statusHtml = {
    pending: '<span class="todo-status-pending"></span>',
    in_progress: '<span class="todo-status-spinner"></span>',
    completed: '<span class="todo-status-check">✓</span>'
  };
  const waitingMap = _todoWaitingMap(state.todos);
  el.todoList.innerHTML = state.todos.map((t, i) => {
    const waiting = waitingMap[String(t.id)];
    const depHtml = waiting
      ? `<span class="todo-dep" title="被阻塞：等待任务 ${escapeHtml(waiting.join('、'))} 完成">⛓${escapeHtml(waiting.join('、'))}</span>`
      : '';
    // ★ 2026-09-29 修：任务文字只读 content，content 为空时整行渲染成空白
    //   （有拖拽手柄和状态点、没有文字），用户看到的就是"任务列表没了"。
    //   模型偶尔把描述写进 title，后端已做别名兜底；这里再兜一层，
    //   保证展示层永远不会出现"一排空白行"。
    const text = String(t.content || t.title || t.task || t.name || '').trim();
    return `
    <div class="todo-item todo-${t.status || 'pending'}" draggable="true" data-todo-idx="${i}">
      <span class="todo-drag-handle" title="拖拽排序">⠿</span>
      <span class="todo-status">${statusHtml[t.status] || statusHtml.pending}</span>
      <span class="todo-priority">${priorityIcon[t.priority] || '🟡'}</span>
      <span class="todo-content ${t.status === 'completed' ? 'todo-done' : ''}">${text ? escapeHtml(text) : '<span class="todo-content-empty">（该任务没有描述）</span>'}</span>
      ${depHtml}
    </div>
  `;
  }).join('');
  _setupTodoDragSort();
}

// 任务列表拖拽排序
let _todoDragSrcIdx = -1;
function _setupTodoDragSort() {
  const items = el.todoList.querySelectorAll('.todo-item');
  items.forEach((item) => {
    item.addEventListener('dragstart', (e) => {
      _todoDragSrcIdx = parseInt(item.dataset.todoIdx);
      item.classList.add('todo-dragging');
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', String(_todoDragSrcIdx));
    });
    item.addEventListener('dragend', () => {
      item.classList.remove('todo-dragging');
      items.forEach(i => i.classList.remove('todo-drag-over'));
    });
    item.addEventListener('dragover', (e) => {
      e.preventDefault();
      e.dataTransfer.dropEffect = 'move';
      const targetIdx = parseInt(item.dataset.todoIdx);
      if (targetIdx !== _todoDragSrcIdx) {
        items.forEach(i => i.classList.remove('todo-drag-over'));
        item.classList.add('todo-drag-over');
      }
    });
    item.addEventListener('dragleave', () => {
      item.classList.remove('todo-drag-over');
    });
    item.addEventListener('drop', (e) => {
      e.preventDefault();
      const targetIdx = parseInt(item.dataset.todoIdx);
      if (_todoDragSrcIdx >= 0 && targetIdx !== _todoDragSrcIdx) {
        const moved = state.todos.splice(_todoDragSrcIdx, 1)[0];
        state.todos.splice(targetIdx, 0, moved);
        renderTodos();
      }
      _todoDragSrcIdx = -1;
    });
  });
}

// ===================== @-mention 自动补全 =====================
let _mentionDebounce = null;
let _mentionSelected = -1;
let _mentionItems = [];

function setupMentionAutocomplete() {
  el.input.addEventListener('input', (e) => {
    const text = el.input.value;
    const pos = el.input.selectionStart;
    // Find @ trigger before cursor
    const before = text.slice(0, pos);
    const atIdx = before.lastIndexOf('@');
    if (atIdx === -1 || atIdx > 0 && before[atIdx - 1] !== ' ' && before[atIdx - 1] !== '\n' && before[atIdx - 1] !== '\t') {
      hideMentionDropdown();
      return;
    }
    const query = before.slice(atIdx + 1);
    // Only trigger if user typed @file: or @codebase: or just @
    if (query.startsWith('file:')) {
      const searchTerm = query.slice(5);
      if (searchTerm.length >= 1) {
        fetchMentionFiles(searchTerm);
      } else {
        showMentionHint();
      }
    } else if (query.startsWith('codebase:')) {
      showMentionHint('codebase');
    } else if (query === '' || query.length <= 3) {
      showMentionHint();
    } else {
      hideMentionDropdown();
    }
  });

  el.input.addEventListener('keydown', (e) => {
    if (el.mentionDropdown.hidden) return;
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      _mentionSelected = Math.min(_mentionSelected + 1, _mentionItems.length - 1);
      updateMentionSelection();
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      _mentionSelected = Math.max(_mentionSelected - 1, 0);
      updateMentionSelection();
    } else if (e.key === 'Enter' && !e.shiftKey && _mentionSelected >= 0) {
      e.preventDefault();
      insertMention(_mentionItems[_mentionSelected]);
    } else if (e.key === 'Escape') {
      hideMentionDropdown();
    }
  });

  el.input.addEventListener('blur', () => {
    setTimeout(hideMentionDropdown, 200);
  });
}

async function fetchMentionFiles(searchTerm) {
  try {
    const r = await fetch(`/api/files/search?q=${encodeURIComponent(searchTerm)}&project_dir=${encodeURIComponent(state.projectDir || '')}`);
    const data = await r.json();
    _mentionItems = (data.results || []).map(item => ({
      type: 'file',
      label: item.name,
      sublabel: item.dir || '',
      insert: `@file:${item.path}`,
    }));
    _mentionSelected = 0;
    renderMentionDropdown();
  } catch (e) {
    // ignore
  }
}

function showMentionHint(mode) {
  _mentionItems = [
    { type: 'hint', label: '📄 @file:路径', sublabel: '引用文件内容到上下文', insert: '@file:' },
    { type: 'hint', label: '🔍 @codebase:查询', sublabel: '语义搜索代码库并注入结果', insert: '@codebase:' },
  ];
  _mentionSelected = 0;
  renderMentionDropdown();
}

function renderMentionDropdown() {
  if (_mentionItems.length === 0) {
    hideMentionDropdown();
    return;
  }
  el.mentionList.innerHTML = _mentionItems.map((item, i) => `
    <div class="mention-item ${i === _mentionSelected ? 'selected' : ''}" data-idx="${i}">
      <span class="mention-icon">${item.type === 'hint' ? '💡' : '📄'}</span>
      <div class="mention-text">
        <div class="mention-label">${escapeHtml(item.label)}</div>
        ${item.sublabel ? `<div class="mention-sublabel">${escapeHtml(item.sublabel)}</div>` : ''}
      </div>
    </div>
  `).join('');
  el.mentionDropdown.hidden = false;
  // Click handlers
  el.mentionList.querySelectorAll('.mention-item').forEach((node, i) => {
    node.addEventListener('mousedown', (e) => {
      e.preventDefault();
      insertMention(_mentionItems[i]);
    });
  });
}

function updateMentionSelection() {
  el.mentionList.querySelectorAll('.mention-item').forEach((node, i) => {
    node.classList.toggle('selected', i === _mentionSelected);
  });
}

function insertMention(item) {
  const text = el.input.value;
  const pos = el.input.selectionStart;
  const before = text.slice(0, pos);
  const atIdx = before.lastIndexOf('@');
  if (atIdx === -1) return;
  const after = text.slice(pos);
  el.input.value = before.slice(0, atIdx) + item.insert + ' ' + after;
  const newPos = atIdx + item.insert.length + 1;
  el.input.focus();
  el.input.setSelectionRange(newPos, newPos);
  hideMentionDropdown();
}

function hideMentionDropdown() {
  el.mentionDropdown.hidden = true;
  _mentionItems = [];
  _mentionSelected = -1;
}

// ===================== Git 面板 =====================
// （简陋的 git 状态视图已升级为右侧独立「🔀 Git」工作台，见 panels.js）

// ===================== 斜杠命令 =====================
const SLASH_COMMANDS = [
  { cmd: '/fix', desc: '搜索并修复代码错误', icon: '🔧' },
  { cmd: '/explain', desc: '解释代码或概念', icon: '📖' },
  { cmd: '/test', desc: '编写测试用例', icon: '🧪' },
  { cmd: '/refactor', desc: '重构代码', icon: '♻️' },
  { cmd: '/review', desc: '审查代码变更', icon: '🔍' },
  { cmd: '/compress', desc: '压缩对话上下文', icon: '📦' },
  { cmd: '/clear', desc: '清空对话', icon: '🧹' },
  { cmd: '/help', desc: '显示帮助', icon: '❓' },
];

// 自定义斜杠命令（工具箱里创建的），与内置命令合并进输入框自动补全
let CUSTOM_SLASH = [];
function loadCustomSlashCommands() {
  fetch('/api/slash-commands').then(r => r.json()).then(d => {
    CUSTOM_SLASH = (d.commands || []).map(c => ({
      cmd: c.name.startsWith('/') ? c.name : '/' + c.name,
      desc: c.description || '自定义命令',
      icon: '⚡',
    }));
    if (!el.slashDropdown.hidden && el.input.value.startsWith('/')) {
      el.input.dispatchEvent(new Event('input')); // 下拉已开时同步刷新
    }
  }).catch(() => {});
}
function allSlashCommands() {
  // 重名时内置优先
  const seen = new Set(), merged = [];
  for (const c of SLASH_COMMANDS.concat(CUSTOM_SLASH)) {
    if (!seen.has(c.cmd)) { seen.add(c.cmd); merged.push(c); }
  }
  return merged;
}

function setupSlashCommands() {
  el.input.addEventListener('input', (e) => {
    const text = el.input.value;
    // Only trigger at start of input
    if (text.startsWith('/') && !text.includes('\n')) {
      const query = text.slice(1).toLowerCase();
      const filtered = allSlashCommands().filter(c =>
        c.cmd.slice(1).includes(query) || c.desc.includes(query)
      );
      if (filtered.length > 0) {
        renderSlashDropdown(filtered);
      } else {
        hideSlashDropdown();
      }
    } else {
      hideSlashDropdown();
    }
  });

  el.input.addEventListener('keydown', (e) => {
    if (el.slashDropdown.hidden) return;
    const items = el.slashList.querySelectorAll('.slash-item');
    const selected = el.slashList.querySelector('.slash-item.selected');
    let idx = selected ? Array.from(items).indexOf(selected) : -1;
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      idx = Math.min(idx + 1, items.length - 1);
      updateSlashSelection(items, idx);
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      idx = Math.max(idx - 1, 0);
      updateSlashSelection(items, idx);
    } else if (e.key === 'Enter' && !e.shiftKey && idx >= 0) {
      e.preventDefault();
      const cmd = filtered_slash[idx];
      el.input.value = cmd.cmd + ' ';
      hideSlashDropdown();
      el.input.focus();
    } else if (e.key === 'Escape') {
      hideSlashDropdown();
    }
  });
}

let filtered_slash = [];

function renderSlashDropdown(commands) {
  filtered_slash = commands;
  el.slashList.innerHTML = commands.map((c, i) => `
    <div class="slash-item mention-item ${i === 0 ? 'selected' : ''}" data-idx="${i}">
      <span class="mention-icon">${c.icon}</span>
      <div class="mention-text">
        <div class="mention-label">${escapeHtml(c.cmd)}</div>
        <div class="mention-sublabel">${escapeHtml(c.desc)}</div>
      </div>
    </div>
  `).join('');
  el.slashDropdown.hidden = false;
  el.slashList.querySelectorAll('.slash-item').forEach((node, i) => {
    node.addEventListener('mousedown', (e) => {
      e.preventDefault();
      el.input.value = commands[i].cmd + ' ';
      hideSlashDropdown();
      el.input.focus();
    });
  });
}

function updateSlashSelection(items, idx) {
  items.forEach((n, i) => n.classList.toggle('selected', i === idx));
  if (items[idx]) items[idx].scrollIntoView({ block: 'nearest' });
}

function hideSlashDropdown() {
  el.slashDropdown.hidden = true;
  filtered_slash = [];
}

// ===================== Token 计数器 =====================
let _tokenDebounce = null;
// 最近一次请求的真实 prompt_tokens（由 app.core.js 的 handleUsage 写入，
// 含 system+tools+全部历史，比字符估算准）。挂在全局对象上是为了让后端
// /api/tokens/count 也能读到，从而前后端口径一致。
// 注意：不能直接写 `window`——回归测试会在无 DOM 的 Node 里 eval 本文件。
const _ctxRoot = (typeof window !== 'undefined') ? window
  : (typeof globalThis !== 'undefined') ? globalThis : {};
if (typeof _ctxRoot._ctxRealTokens === 'undefined') _ctxRoot._ctxRealTokens = null;

function updateTokenCounter() {
  clearTimeout(_tokenDebounce);
  setTimeout(async () => {
    if (!el.tokenCounter) return;
    const messages = (state.messages || []).map(m => ({
      content: m.content || '',
      tool_calls: m.tool_calls,
    }));
    const newMsg = el.input.value;
    try {
      const r = await fetch('/api/tokens/count', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          messages,
          new_message: newMsg,
          model_id: activeModelId(),
          real_tokens: _ctxRoot._ctxRealTokens || 0,
        }),
      });
      const data = await r.json();
      const tokens = data.estimated_tokens || 0;
      const max = data.max_context || 200000;
      const pct = Math.min(100, Math.round(tokens / max * 1000) / 10);
      const display = '上下文 ≈' + formatTokens(tokens) + ' / ' + formatTokens(max) + ` (${pct}%)`;
      el.tokenCounter.querySelector('.token-count-text').textContent = display;
      el.tokenCounter.querySelector('.token-bar-fill').style.width = Math.min(pct, 100) + '%';
      el.tokenCounter.hidden = false;
      // Color coding
      const fill = el.tokenCounter.querySelector('.token-bar-fill');
      fill.classList.remove('token-warn', 'token-danger');
      if (pct > 80) fill.classList.add('token-danger');
      else if (pct > 60) fill.classList.add('token-warn');
    } catch (e) {
      el.tokenCounter.hidden = true;
    }
  }, 500);
}

function resetCtxUsage() {
  _ctxRoot._ctxRealTokens = null;    // 换会话后旧上下文数据作废
  updateTokenCounter();
}

function formatTokens(n) {
  if (n >= 1000) return (n / 1000).toFixed(1) + 'K';
  return String(n);
}

// ===================== 命令面板 (Ctrl+P / Ctrl+Shift+P) =====================
let _cmdItems = [];
let _cmdSelected = 0;

function setupCommandPalette() {
  document.addEventListener('keydown', (e) => {
    // Ctrl+P = quick open file
    if ((e.ctrlKey || e.metaKey) && e.key === 'p' && !e.shiftKey) {
      e.preventDefault();
      openCommandPalette('file');
    }
    // Ctrl+Shift+P = command palette
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && (e.key === 'P' || e.key === 'p')) {
      e.preventDefault();
      openCommandPalette('command');
    }
    // Ctrl+Shift+N = new chat
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && (e.key === 'N' || e.key === 'n')) {
      e.preventDefault();
      // 修复: newConversation → newChat
      newChat();
    }
  });

  el.cmdInput.addEventListener('input', () => {
    filterCommandPalette(el.cmdInput.value);
  });
  el.cmdInput.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      _cmdSelected = Math.min(_cmdSelected + 1, _cmdItems.length - 1);
      updateCmdSelection();
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      _cmdSelected = Math.max(_cmdSelected - 1, 0);
      updateCmdSelection();
    } else if (e.key === 'Enter') {
      e.preventDefault();
      executeCmdItem(_cmdItems[_cmdSelected]);
    } else if (e.key === 'Escape') {
      closeCommandPalette();
    }
  });
}

function openCommandPalette(mode) {
  el.commandPalette.hidden = false;
  el.cmdInput.value = '';
  el.cmdInput.focus();
  if (mode === 'file') {
    el.cmdInput.placeholder = '搜索文件…';
    loadCmdFiles('');
  } else {
    el.cmdInput.placeholder = '搜索命令…';
    loadCmdCommands();
  }
}

function closeCommandPalette() {
  el.commandPalette.hidden = true;
  _cmdItems = [];
}

async function loadCmdFiles(query) {
  try {
    const r = await fetch(`/api/files/search?q=${encodeURIComponent(query)}&project_dir=${encodeURIComponent(state.projectDir || '')}`);
    const data = await r.json();
    _cmdItems = (data.results || []).map(item => ({
      type: 'file',
      label: item.name,
      sublabel: item.dir || '',
      icon: getFileIcon(item.path),
      // 修复: openFilePreview → previewFile
      action: () => previewFile(item.path),
    }));
    _cmdSelected = 0;
    renderCmdResults();
  } catch (e) {
    el.cmdResults.innerHTML = '<div class="cmd-empty">加载失败</div>';
  }
}

function loadCmdCommands() {
  _cmdItems = [
    // 修复: newConversation → newChat
    { type: 'command', label: '新对话', sublabel: '开始新的对话', icon: '💬', action: newChat },
    { type: 'command', label: '切换模型', sublabel: '切换 AI 模型', icon: '🔄', action: () => { if (el.modelSelect) el.modelSelect.click(); } },
    { type: 'command', label: '查看用量', sublabel: '查看 Token 用量', icon: '📊', action: () => { if (el.btnUsage) el.btnUsage.click(); } },
    { type: 'command', label: '设置', sublabel: '打开设置面板', icon: '⚙️', action: () => { if (el.btnSettings) el.btnSettings.click(); } },
    { type: 'command', label: '/fix 修复', sublabel: '搜索并修复代码错误', icon: '🔧', action: () => { el.input.value = '/fix '; el.input.focus(); } },
    { type: 'command', label: '/explain 解释', sublabel: '解释代码或概念', icon: '📖', action: () => { el.input.value = '/explain '; el.input.focus(); } },
    { type: 'command', label: '/test 测试', sublabel: '编写测试用例', icon: '🧪', action: () => { el.input.value = '/test '; el.input.focus(); } },
    { type: 'command', label: '/refactor 重构', sublabel: '重构代码', icon: '♻️', action: () => { el.input.value = '/refactor '; el.input.focus(); } },
    { type: 'command', label: '/review 审查', sublabel: '审查代码变更', icon: '🔍', action: () => { el.input.value = '/review '; el.input.focus(); } },
    { type: 'command', label: '/clear 清空', sublabel: '清空对话', icon: '🧹', action: () => { el.input.value = '/clear'; el.btnSend.click(); } },
    { type: 'command', label: '刷新文件树', sublabel: '重新加载项目文件', icon: '🌳', action: loadFileTree },
    { type: 'command', label: '查看 Git 状态', sublabel: '打开 Git 工作台', icon: '🔀', action: () => { document.querySelector('.rp-tab[data-tab="git"]')?.click(); } },
  ];
  _cmdSelected = 0;
  renderCmdResults();
}

function filterCommandPalette(query) {
  const q = query.toLowerCase();
  const filtered = _cmdItems.filter(item =>
    item.label.toLowerCase().includes(q) || (item.sublabel || '').toLowerCase().includes(q)
  );
  _cmdItems = filtered.length > 0 ? filtered : _cmdItems;
  _cmdSelected = 0;
  renderCmdResults();
}

function renderCmdResults() {
  if (_cmdItems.length === 0) {
    el.cmdResults.innerHTML = '<div class="cmd-empty">无结果</div>';
    return;
  }
  el.cmdResults.innerHTML = _cmdItems.map((item, i) => `
    <div class="cmd-item ${i === _cmdSelected ? 'selected' : ''}" data-idx="${i}">
      <span class="cmd-item-icon">${item.icon || '📄'}</span>
      <div class="cmd-item-text">
        <div class="cmd-item-label">${escapeHtml(item.label)}</div>
        ${item.sublabel ? `<div class="cmd-item-sublabel">${escapeHtml(item.sublabel)}</div>` : ''}
      </div>
    </div>
  `).join('');
  el.cmdResults.querySelectorAll('.cmd-item').forEach((node, i) => {
    node.addEventListener('click', () => {
      executeCmdItem(_cmdItems[i]);
    });
  });
}

function updateCmdSelection() {
  el.cmdResults.querySelectorAll('.cmd-item').forEach((node, i) => {
    node.classList.toggle('selected', i === _cmdSelected);
  });
  const sel = el.cmdResults.querySelector('.cmd-item.selected');
  if (sel) sel.scrollIntoView({ block: 'nearest' });
}

function executeCmdItem(item) {
  if (!item) return;
  closeCommandPalette();
  if (item.action) item.action();
}

// ===================== 编辑后自动 Lint =====================
async function autoLintFile(filePath, msg) {
  try {
    const r = await fetch('/api/lint', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        path: filePath,
        project_dir: state.projectDir || '',
      }),
    });
    const data = await r.json();
    if (data.ok) {
      // No errors — show a small success notice
      if (msg) {
        if (!msg._lintResults) msg._lintResults = [];
        msg._lintResults.push({ file: filePath, ok: true });
        renderActive();
      }
    } else {
      // Has errors — show inline lint results
      if (msg) {
        if (!msg._lintResults) msg._lintResults = [];
        msg._lintResults.push({ file: filePath, ok: false, errors: data.errors });
        renderActive();
      }
    }
  } catch (e) {
    // Lint failed silently — not critical
  }
}

function renderInlineLint(lintResults) {
  if (!lintResults || !lintResults.length) return '';
  let h = '<div class="inline-lint">';
  for (const r of lintResults) {
    if (r.ok) {
      h += `<div class="inline-lint-ok">✅ ${escapeHtml(r.file)} — 无语法错误</div>`;
    } else {
      h += `<div class="inline-lint-error">❌ ${escapeHtml(r.file)} — ${r.errors.length} 个错误`;
      for (const e of (r.errors || []).slice(0, 3)) {
        h += `<div class="inline-lint-detail">${escapeHtml(e.message || '')}</div>`;
      }
      h += '</div>';
    }
  }
  h += '</div>';
  return h;
}

// ===================== 附件 =====================

'use strict';
function addImageFile(file) {
  if (!file || !file.type.startsWith('image/')) return;
  const seen = state.images.some((i) => i.name === file.name && i.size === file.size && i.type === file.type);
  if (seen) return;
  const reader = new FileReader();
  reader.onload = () => {
    state.images.push({ type: file.type, data: String(reader.result).split(',')[1], name: file.name, size: file.size });
    renderAttachPreview();
  };
  reader.readAsDataURL(file);
}
function renderAttachPreview() {
  el.attachPreview.innerHTML = '';
  state.images.forEach((im, i) => {
    const wrap = document.createElement('div');
    wrap.className = 'attach-thumb';
    wrap.innerHTML = `<img src="data:${im.type};base64,${im.data}"><span class="rm" data-i="${i}">×</span>`;
    wrap.querySelector('.rm').onclick = () => { state.images.splice(i, 1); renderAttachPreview(); };
    el.attachPreview.appendChild(wrap);
  });
}

// ===================== 会话管理 =====================
let allConversations = [];
let convSearchQuery = '';
let convSearchResults = null;  // 后端正文检索结果；null = 当前没在搜 / 结果还没回来

// 列表接口只给标题，而标题默认是首条消息的前 30 字——后续说过的话根本搜不到。
// 这里补一次后端全文检索，命中后列表直接显示"是哪句话提到了它"。
async function runConvSearch(q) {
  try {
    const r = await fetch('/api/conversations/search?q=' + encodeURIComponent(q)
      + '&project_dir=' + encodeURIComponent(state.projectDir || ''));
    if (!r.ok) return;
    const d = await r.json();
    // 慢请求回来时关键词可能已经变了，别把旧结果盖到新关键词上
    if (q === convSearchQuery) {
      convSearchResults = (d && d.results) || [];
      renderConvList();
    }
  } catch (e) {
    convSearchResults = [];
  }
}

function highlightMatch(text, q) {
  if (!q) return text;
  try {
    const re = new RegExp('(' + String(q).replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + ')', 'ig');
    return text.replace(re, '<mark>$1</mark>');
  } catch (e) {
    return text;
  }
}

function renderConvSearchResults(q) {
  el.convList.innerHTML = '';
  if (!convSearchResults.length) {
    el.convList.innerHTML = '<div class="conv-empty">没有匹配的对话</div>';
    return;
  }
  convSearchResults.forEach((c) => {
    const item = document.createElement('div');
    item.className = 'conv-item conv-item-hit' + (c.id === state.convId ? ' active' : '');
    const time = c.updated_at ? formatTime(c.updated_at * 1000) : '';
    const snip = (c.snippets || []).slice(0, 2)
      .map(s => '<div class="conv-snippet">' + highlightMatch(escapeHtml(s), q) + '</div>')
      .join('');
    item.innerHTML = '<span class="title">' + highlightMatch(escapeHtml(c.title || '对话'), q) + '</span>'
      + '<span class="conv-time">' + time + '</span>'
      + '<span class="del" title="删除">×</span>' + snip;
    item.querySelector('.title').onclick = () => {
      if (c.id === state.convId) {
        // 就是当前会话：滚动到底部，给点反馈
        const msgs = document.getElementById('messages');
        if (msgs) msgs.scrollTop = msgs.scrollHeight;
        showToast('已经在这条对话中', 'ok');
        return;
      }
      loadConversation(c.id);
    };
    item.querySelector('.del').onclick = (e) => { e.stopPropagation(); deleteConversation(c.id); };
    el.convList.appendChild(item);
  });
}

async function refreshConvList() {
  const pd = state.projectDir;
  try {
    const r = await fetch('/api/conversations?project_dir=' + encodeURIComponent(pd));
    const data = await r.json();
    allConversations = data.conversations || [];
    // ★ 手机（企业微信）那条会话固定落在 default_project_dir 名下，如果用户当前
    //   选的是别的项目，它就**不会**出现在这个列表里 —— 用户看到的是"手机上明明
    //   聊过，本机列表却是空的"。这里额外把手机侧的会话并进来一起显示（标着「手机」），
    //   点开时 loadConversation 会把 project_dir 切过去，不需要用户手动换项目。
    try {
      const all = await fetch('/api/conversations?scope=all');
      const allData = await all.json();
      const seen = new Set(allConversations.map((c) => c.id));
      (allData.conversations || []).forEach((c) => {
        if (c.via === 'wechat' && !seen.has(c.id)) allConversations.push(c);
      });
      allConversations.sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0));
    } catch (_) { /* 合并失败不影响主列表 */ }
    renderConvList();
  } catch (e) {
    // 修复: 添加错误处理
    console.error('加载会话列表失败:', e);
    showToast('加载会话列表失败', 'error');
  }
}

// 手机（企业微信）侧那条会话可能属于**别的项目目录**（桥接用的是
// config.server.default_project_dir，未必等于当前浏览器选中的项目）。
// 这种情况下它不会出现在当前列表里，用户就会觉得"手机上干了活但本机没有"。
// 所以手机侧跑完时，按 id 单独把那条会话取回来，提示一句并提供一键跳转。
async function announcePhoneConversation(ev) {
  const cid = ev.conversation_id;
  if (!cid) return;
  // 已在当前列表里（同一项目）→ refreshConvList 已经把它显示了，不重复提示
  if ((allConversations || []).some(c => c.id === cid)) return;
  // 就是当前打开的会话 → 直接载入
  if (cid === state.convId && !state.streaming) { loadConversation(cid); return; }
  let conv = null;
  try {
    const r = await fetch('/api/conversations/' + encodeURIComponent(cid));
    if (r.ok) conv = await r.json();
  } catch (_) { /* 取不到就退化为纯提示 */ }
  const title = (conv && conv.title) || '手机侧的对话';
  const pd = conv && conv.project_dir;
  const msg = `📱 手机上跑完一条：「${title}」`;
  try { showToast(msg, 'success'); } catch (_) {}
  // 跨项目才询问：loadConversation 内部会把 state.projectDir 切到该会话所属项目，
  // 所以点"是"之后既能看会话、项目选择器也会跟着对上，不用额外造切换逻辑。
  if (pd && state.projectDir !== pd) {
    const ok = (typeof confirm === 'function')
      ? confirm(`${msg}\n\n这条对话属于另一个项目：\n${pd}\n\n要切换过去查看吗？`)
      : false;
    if (ok) {
      try { await loadConversation(cid); } catch (_) {}
      try { refreshConvList(); } catch (_) {}
    }
  }
}

function renderConvList() {
  const q = convSearchQuery.toLowerCase().trim();
  // 后端全文检索结果到了就优先渲染它（能命中会话正文，而不只是标题）
  if (q && convSearchResults) {
    renderConvSearchResults(q);
    return;
  }
  el.convList.innerHTML = '';
  const filtered = q
    ? allConversations.filter(c => (c.title || '').toLowerCase().includes(q))
    : allConversations;
  if (filtered.length === 0) {
    el.convList.innerHTML = '<div class="conv-empty">没有匹配的对话</div>';
    return;
  }
  filtered.forEach((c) => {
    const item = document.createElement('div');
    item.className = 'conv-item' + (c.id === state.convId ? ' active' : '');
    const time = c.updated_at ? formatTime(c.updated_at * 1000) : '';
    item.innerHTML = `<span class="title">${escapeHtml(c.title)}</span><span class="conv-time">${time}</span><span class="del" title="删除">×</span>`;
    // 手机侧（企业微信）来的会话打个来源标，避免和本机对话混淆
    if (c.via === 'wechat') {
      const badge = document.createElement('span');
      badge.className = 'conv-via';
      badge.textContent = '手机';
      badge.title = '这条对话是从手机企业微信发起的（由「手机远程控制」接入）';
      item.insertBefore(badge, item.querySelector('.conv-time'));
    }
    item.querySelector('.title').onclick = () => {
      if (c.id === state.convId) {
        const msgs = document.getElementById('messages');
        if (msgs) msgs.scrollTop = msgs.scrollHeight;
        showToast('已经在这条对话中', 'ok');
        return;
      }
      loadConversation(c.id);
    };
    item.querySelector('.del').onclick = (e) => { e.stopPropagation(); deleteConversation(c.id); };
    // Double-click to inline rename
    item.querySelector('.title').ondblclick = (e) => {
      e.stopPropagation();
      const titleEl = item.querySelector('.title');
      const oldTitle = c.title || '对话';
      const input = document.createElement('input');
      input.type = 'text';
      input.className = 'conv-rename-input';
      input.value = oldTitle;
      input.style.cssText = 'flex:1;font-size:13px;color:var(--text);background:var(--code-bg);border:1px solid var(--primary);border-radius:4px;padding:2px 6px;outline:none;min-width:0;';
      titleEl.replaceWith(input);
      input.focus();
      input.select();
      let done = false;
      const finish = async (save) => {
        if (done) return;
        done = true;
        const newTitle = input.value.trim();
        if (save && newTitle && newTitle !== oldTitle) {
          try {
            await fetch('/api/conversations/' + c.id, {
              method: 'PUT',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ title: newTitle }),
            });
            c.title = newTitle;
            if (state.convId === c.id) el.convTitle.textContent = newTitle;
            showToast('已重命名', 'ok');
          } catch (e) { showToast('重命名失败', 'error'); }
        }
        renderConvList();
      };
      input.onkeydown = (e) => {
        if (e.key === 'Enter') { e.preventDefault(); finish(true); }
        else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
      };
      input.onblur = () => finish(true);
    };
    el.convList.appendChild(item);
  });
}
async function loadConversation(id) {
  // 如果正在生成，先停止当前流
  if (state.streaming && state.abortCtrl) {
    state.abortCtrl.abort();
    state.streaming = false;
  }
  // 对话隔离：彻底清理上一轮状态
  _streamGen++; // 使旧 stream 的 finishStream 无效
  state.activeMsg = null;
  state.activeRow = null;
  state.activeBubble = null;
  state.messages = [];
  state._streamEnded = false;
  _userScrolledUp = false;
  resetCtxUsage();   // 换会话：旧上下文数据作废，稍后按新消息重算
  // 修复: 切换会话时清空消息队列，防止旧会话的排队消息发到新会话
  messageQueue.length = 0;

  try {
    const r = await fetch('/api/conversations/' + id);
    if (!r.ok) return;
    const conv = await r.json();
    state.convId = id;
    state.messages = (conv.messages || []).map(function(m) {
      if (m.timestamp && !m._ts) m._ts = m.timestamp * 1000;
      else if (!m._ts && conv.updated_at) m._ts = conv.updated_at * 1000;
      if (m.role === 'assistant' && !m._phase && m.content) m._phase = 'done';
      // 历史消息中残留的 running 文件条目修正为 done，避免永久转圈
      if (m.role === 'assistant' && m.files) {
        Object.values(m.files).forEach(f => { if (f.status === 'running') f.status = 'done'; });
      }
      // ★ 复原落盘的 notice（自动代码审查报告 / lint 结果 / 限流提示…）。
      //   后端存的是 notices（不带下划线，避免下划线字段被序列化层过滤掉），
      //   前端渲染读的是 _notices —— 这里做一次映射。
      //   以前这些提示只活在内存里，刷新就没了，事后完全查不到"到底审了什么、
      //   有没有问题"，用户只能干着急。
      if (m.role === 'assistant' && (!m._notices || !m._notices.length) &&
          m.notices && m.notices.length) {
        m._notices = m.notices.slice();
      }
      // ★ 复原插话标记。后端在注入时给消息打 `injected: true`（持久化字段，
      //   独立于发给模型的 messages —— 注入正文走的是内存里的 list，不落盘），
      //   前端渲染读 `_injected`。不做这个映射的话，刷新后插话气泡会退化成
      //   普通用户气泡，用户就分不清"哪句是补充、哪句是新提问"了。
      //   同时给它补 `_notices`：旧会话（改动前落的盘）没有 injected 字段，
      //   正文里可能残留【用户补充】前缀，这里一并容忍。
      if (m.role === 'user' && (m.injected || /^【用户补充】/.test(String(m.content || '')))) {
        m._injected = true;
      }
      // ★ 2026-09-24 审核修复：复原 todo 状态。后端在最后一条 assistant 上挂
      //   `todos` 字段（落盘字段，没有下划线避免被序列化层过滤），
      //   前端渲染读 `_todos`。不做映射的话，刷新/重开会话后任务列表整个丢失，
      //   用户以为"做到一半就没了"。
      if (m.role === 'assistant' && Array.isArray(m.todos) && m.todos.length) {
        m._todos = m.todos.slice();
      }
      return m;
    });
    // ★ 把最后一条带 todos 的 assistant 状态复原到 state.todos，触发任务面板渲染
    for (let _i = state.messages.length - 1; _i >= 0; _i--) {
      const _mm = state.messages[_i];
      if (_mm && _mm.role === 'assistant' && Array.isArray(_mm._todos) && _mm._todos.length) {
        state.todos = _mm._todos;
        try { renderTodos && renderTodos(); } catch (_) {}
        break;
      }
    }
    // ★ 从落盘的 tool_calls + role:'tool' 结果复原工具卡片与文件卡片，
    //   否则刷新后工具卡片整块消失、原始工具输出还会被渲染成一堆气泡。
    rehydrateToolCards(state.messages);
    // ★ 会话跨项目（典型场景：列表里那条「手机」会话属于另一个项目）：
    //   这里**静默**把项目选择器切过去，并提示一句，否则用户看到项目路径
    //   自己变了会以为点错了东西。切换只影响"当前查看的上下文"，
    //   不会改动 config 里的 default_project_dir。
    const pdChanged = conv.project_dir && conv.project_dir !== state.projectDir;
    state.projectDir = conv.project_dir || state.projectDir;
    el.projectDir.value = state.projectDir;
    if (pdChanged) {
      try { showToast('已切到该对话所属项目：' + state.projectDir, 'ok'); } catch (_) {}
      try { loadFileTree(); } catch (_) {}
    }
    el.convTitle.textContent = conv.title || '对话';
    // 同步模型选择
    if (conv.last_model_id && state.modelLabels[conv.last_model_id]) {
      el.modelSelect.value = conv.last_model_id;
    }
    updateModelHint();
    // 复位停止按钮
    el.btnAbort.hidden = true;
    el.btnAbort.disabled = false;
    el.btnAbort.innerHTML = '<span class="abort-icon"></span>停止';
    el.btnAbort.classList.remove('btn-continue');
    el.btnSend.disabled = false;
    state.streaming = false;
    state.aborting = false;
    try { setSendButtonMode('send'); } catch (e) { /* ignore */ }
    setStatus('');
    // 清空右侧面板（文件面板稍后按"最近一轮"复原，跟实时显示的一致）
    clearTerminal();
    updateFilePanel(collectLastTurnFiles(state.messages));
    clearDiffPanel();
    clearTimeline();
    if (el.filePreview) el.filePreview.hidden = true;
    // 隐藏新消息指示器
    const ind = document.getElementById('newMsgIndicator');
    if (ind) ind.hidden = true;
    renderAll();
    refreshConvList();
    checkInterruptedRuns(id);
  } catch (e) {
    // 修复: 添加错误处理
    console.error('加载会话失败:', e);
    showToast('加载会话失败: ' + (e.message || e), 'error');
  }
}
// ===================== 断点续跑：上次没跑完的任务 =====================
// 长任务被中断（服务重启 / 崩溃 / 进程被回收）后，后端会在 data/runs 里留下
// 一条 interrupted 记录。这里把它摆到用户面前：告诉用户做到哪了，给「继续」
// 和「放弃」两个选择。
//
// ★ 刻意不做自动续跑：中断时的上下文未必可信（半截工具输出、没落盘的 diff、
//   做到一半的编辑），让机器自己接着跑容易在错误前提上狂奔。后端只负责把
//   断点说明准备好，按不按下发送键由用户决定。
function _icEscape(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function removeInterruptedCard() {
  const old = document.getElementById('interruptedRunCard');
  if (old && old.parentNode) old.parentNode.removeChild(old);
}

async function checkInterruptedRuns(convId) {
  try {
    removeInterruptedCard();
    if (!convId) return;
    const r = await fetch('/api/runs/interrupted?conv_id=' + encodeURIComponent(convId));
    if (!r.ok) return;
    const d = await r.json();
    if (!d.count || !d.runs || !d.runs.length) return;
    showInterruptedCard(d.runs[0]);
  } catch (e) {
    // 查不到就算了：这是辅助信息，绝不能因为它把会话加载搞挂
    console.warn('[runstate] 查询未完成任务失败:', e);
  }
}

function showInterruptedCard(run) {
  removeInterruptedCard();
  const box = document.createElement('div');
  box.id = 'interruptedRunCard';
  box.className = 'interrupted-card';
  const when = run.updated_at
    ? new Date(run.updated_at * 1000).toLocaleString() : '未知';
  const act = run.last_action ? _icEscape(run.last_action) : '（没有记录到最后一步）';
  box.innerHTML =
    '<div class="ic-head">⚠️ 上次有个任务没跑完</div>' +
    '<div class="ic-body">中断时间：' + _icEscape(when) +
    '　已执行动作：' + (run.events || 0) + ' 个<br>' +
    '最后一步：' + act + '<br>' +
    '原因：' + _icEscape(run.reason || '未知') + '</div>' +
    '<div class="ic-actions">' +
    '<button class="ic-btn ic-go" id="icResume">继续</button>' +
    '<button class="ic-btn ic-no" id="icDiscard">放弃</button>' +
    '</div>';
  // 插在消息容器**外面**，避免干扰 renderAll 的行复用逻辑
  const msgs = document.getElementById('messages');
  const host = msgs && msgs.parentNode;
  if (host) host.insertBefore(box, msgs);
  else document.body.appendChild(box);
  const go = document.getElementById('icResume');
  const no = document.getElementById('icDiscard');
  if (go) go.onclick = function () { resumeInterruptedRun(run.turn_id); };
  if (no) no.onclick = function () { discardInterruptedRun(run.turn_id); };
}

async function resumeInterruptedRun(turnId) {
  try {
    const r = await fetch('/api/runs/' + encodeURIComponent(turnId) + '/resume', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversation_id: state.convId })
    });
    const d = await r.json().catch(function () { return {}; });
    if (!r.ok) {
      showToast('恢复失败：' + (d.error || r.status), 'error');
      return;
    }
    removeInterruptedCard();
    const input = document.getElementById('input');
    if (input) input.value = d.resume_text || '';
    // 走正常发送流程：用户看得见要发什么，也还能改
    if (typeof sendMessage === 'function') sendMessage();
  } catch (e) {
    showToast('恢复失败：' + (e.message || e), 'error');
  }
}

async function discardInterruptedRun(turnId) {
  try {
    await fetch('/api/runs/' + encodeURIComponent(turnId) + '/discard', { method: 'POST' });
    removeInterruptedCard();
    showToast('已放弃这个未完成的任务', 'ok');
  } catch (e) {
    showToast('放弃失败：' + (e.message || e), 'error');
  }
}

// ===================== 确认弹窗 =====================
function showConfirm(title, text, onOk, okLabel) {
  el.confirmTitle.textContent = title;
  el.confirmText.textContent = text;
  el.confirmOk.textContent = okLabel || '确认';
  el.confirmModal.hidden = false;
  el.confirmOk.onclick = () => { el.confirmModal.hidden = true; onOk(); };
  el.confirmCancel.onclick = () => { el.confirmModal.hidden = true; };
}

async function deleteConversation(id) {
  const conv = allConversations.find(c => c.id === id);
  const title = conv ? conv.title : '此对话';
  showConfirm('删除对话', `确定删除「${title}」？删除后可在回收站恢复。`, async () => {
    try {
      await fetch('/api/conversations/' + id + '?project_dir=' + encodeURIComponent(state.projectDir), { method: 'DELETE' });
      if (state.convId === id) newChat();
      refreshConvList();
      showToast('已删除「' + title + '」', 'ok');
    } catch (e) {
      // 修复: 添加错误处理
      console.error('删除对话失败:', e);
      showToast('删除对话失败', 'error');
    }
  }, '删除');
}

function newChat() {
  // 彻底清理状态（与 loadConversation 一致）
  if (state.streaming && state.abortCtrl) {
    state.abortCtrl.abort();
    state.streaming = false;
  }
  _streamGen++;
  state.activeMsg = null;
  state.activeRow = null;
  state.activeBubble = null;
  state.messages = [];
  state.convId = '';
  removeInterruptedCard();   // 换到新会话，上一条未完成任务卡片不再适用
  state._streamEnded = false;
  _userScrolledUp = false;
  resetCtxUsage();   // 新会话：上下文占用指示归零重算
  // 修复: 新建会话时清空消息队列
  messageQueue.length = 0;

  clearMessages();
  el.convTitle.textContent = '新对话';
  // 复位停止按钮
  el.btnAbort.hidden = true;
  el.btnAbort.disabled = false;
  el.btnAbort.innerHTML = '<span class="abort-icon"></span>停止';
  el.btnAbort.classList.remove('btn-continue');
  el.btnSend.disabled = false;
  state.streaming = false;
  state.aborting = false;
  setStatus('');
  // 清空右侧面板
  clearTerminal();
  updateFilePanel({});
  if (el.filePreview) el.filePreview.hidden = true;
  clearDiffPanel();
  clearTimeline();
  // 隐藏指示器
  const ind = document.getElementById('newMsgIndicator');
  if (ind) ind.hidden = true;
  // 显示欢迎页
  const welcome = document.getElementById('welcomeScreen');
  if (welcome) welcome.hidden = false;
  updateModelHint();
  refreshConvList();
}

// ===================== 会话管理弹窗 =====================
let _cmSelected = -1;
let _cmFiltered = [];
let _cmSearchDebounce = null;
let _cmBatchIds = new Set();
let _cmDeletedCache = null; // {id, title, el} for undo

function openConvManage() {
  el.convManageModal.hidden = false;
  el.convManageSearch.value = '';
  _cmSelected = -1;
  _cmBatchIds.clear();
  _updateBatchUI();
  renderConvManageList();
  setTimeout(() => el.convManageSearch.focus(), 50);
}

// Scored fuzzy match — returns -1 (no match) or 0..100 (relevance score)
function fuzzyScore(text, query) {
  text = (text || '').toLowerCase();
  query = (query || '').toLowerCase().trim();
  if (!query) return 0;
  // Exact substring → 100
  const subIdx = text.indexOf(query);
  if (subIdx !== -1) return 100 - subIdx;
  // Word boundary match: query is prefix of a word
  const words = text.split(/[\s_\-./\\]+/);
  for (const w of words) {
    if (w.startsWith(query)) return 80;
  }
  // Fuzzy subsequence match with scoring
  let ti = 0, score = 0, consecutive = 0;
  for (let qi = 0; qi < query.length; qi++) {
    const idx = text.indexOf(query[qi], ti);
    if (idx === -1) return -1;
    score += 10;
    if (idx === ti) { consecutive++; score += consecutive * 5; }
    else consecutive = 0;
    ti = idx + 1;
  }
  return Math.min(score, 60);
}

// Highlight matched chars in title
function highlightMatch(title, query) {
  if (!query) return escapeHtml(title);
  const lower = title.toLowerCase();
  const q = query.toLowerCase();
  // Highlight for substring match
  const subIdx = lower.indexOf(q);
  if (subIdx !== -1) {
    return escapeHtml(title.slice(0, subIdx))
      + '<mark class="cm-hl">' + escapeHtml(title.slice(subIdx, subIdx + q.length)) + '</mark>'
      + escapeHtml(title.slice(subIdx + q.length));
  }
  // Highlight for fuzzy subsequence
  let result = '', ti = 0, html = '';
  for (let qi = 0; qi < q.length; qi++) {
    const idx = lower.indexOf(q[qi], ti);
    if (idx === -1) { html += escapeHtml(title.slice(ti)); break; }
    html += escapeHtml(title.slice(ti, idx));
    html += '<mark class="cm-hl">' + escapeHtml(title[idx]) + '</mark>';
    ti = idx + 1;
    if (qi === q.length - 1) html += escapeHtml(title.slice(ti));
  }
  return html;
}

function renderConvManageList() {
  const q = (el.convManageSearch.value || '').toLowerCase().trim();

  if (q) {
    // Scored search + sort by relevance
    const scored = allConversations
      .map(c => ({ c, score: fuzzyScore(c.title || '', q) }))
      .filter(x => x.score >= 0)
      .sort((a, b) => b.score - a.score || (b.c.updated_at || 0) - (a.c.updated_at || 0));
    _cmFiltered = scored.map(x => x.c);
  } else {
    _cmFiltered = allConversations.slice();
  }

  // Result count
  const countEl = document.getElementById('cmResultCount');
  if (countEl) {
    if (q) countEl.textContent = _cmFiltered.length + ' 个结果' + (_cmFiltered.length !== allConversations.length ? '（共 ' + allConversations.length + '）' : '');
    else countEl.textContent = allConversations.length + ' 个对话';
  }

  if (_cmFiltered.length === 0) {
    const isEmpty = allConversations.length === 0;
    el.convManageList.innerHTML = '<div class="cm-empty">' + (isEmpty ? '暂无对话' : '🔍 未找到匹配的对话') + '</div>';
    _cmSelected = -1;
    _updateBatchUI();
    return;
  }
  // Cap at 100 to avoid DOM bloat
  const display = _cmFiltered.slice(0, 100);
  el.convManageList.innerHTML = display.map((c, i) => {
    const time = c.updated_at ? formatTime(c.updated_at * 1000) : '';
    const isActive = c.id === state.convId;
    const checked = _cmBatchIds.has(c.id) ? 'cm-checked' : '';
    const titleHtml = q ? highlightMatch(c.title || '', q) : escapeHtml(c.title || '');
    return '<div class="cm-item ' + (i === _cmSelected ? 'cm-selected' : '') + ' ' + (isActive ? 'cm-active' : '') + ' ' + checked + '" data-id="' + c.id + '" data-idx="' + i + '">'
      + '<span class="cm-checkbox" data-id="' + c.id + '"></span>'
      + '<span class="cm-title" title="' + escapeHtml(c.title || '') + '">' + titleHtml + '</span>'
      + '<span class="cm-time">' + time + '</span>'
      + '<button class="cm-rename" data-id="' + c.id + '" title="重命名">✏️</button>'
      + '<button class="cm-delete" data-id="' + c.id + '" title="删除">🗑</button>'
      + '</div>';
  }).join('');
  if (_cmFiltered.length > 100) {
    el.convManageList.innerHTML += '<div class="cm-more">… 还有 ' + (_cmFiltered.length - 100) + ' 条，请细化搜索</div>';
  }
  _updateBatchUI();
}

function _updateCmSelection() {
  el.convManageList.querySelectorAll('.cm-item').forEach((node, i) => {
    node.classList.toggle('cm-selected', i === _cmSelected);
  });
  const sel = el.convManageList.querySelector('.cm-selected');
  if (sel) sel.scrollIntoView({ block: 'nearest' });
}

function _updateBatchUI() {
  const batchActions = document.getElementById('cmBatchActions');
  const batchCount = document.getElementById('cmBatchCount');
  if (!batchActions) return;
  if (_cmBatchIds.size > 0) {
    batchActions.hidden = false;
    if (batchCount) batchCount.textContent = '已选 ' + _cmBatchIds.size + ' 项';
  } else {
    batchActions.hidden = true;
  }
  // Update checkbox visual state
  el.convManageList.querySelectorAll('.cm-item').forEach(item => {
    const id = item.dataset.id;
    item.classList.toggle('cm-checked', _cmBatchIds.has(id));
  });
}

// Event delegation — single handler on the list container, not per-item binding
function _setupCmDelegation() {
  // Click on checkbox → toggle batch selection
  el.convManageList.addEventListener('click', (e) => {
    const cb = e.target.closest('.cm-checkbox');
    if (cb) {
      e.stopPropagation();
      const id = cb.dataset.id;
      if (_cmBatchIds.has(id)) _cmBatchIds.delete(id);
      else _cmBatchIds.add(id);
      _updateBatchUI();
      return;
    }
    // Click on rename button
    const renameBtn = e.target.closest('.cm-rename');
    if (renameBtn) {
      e.preventDefault();
      e.stopPropagation();
      startInlineRename(renameBtn.dataset.id);
      return;
    }
    // Click on delete button
    const delBtn = e.target.closest('.cm-delete');
    if (delBtn) {
      e.preventDefault();
      e.stopPropagation();
      _deleteSingle(delBtn.dataset.id);
      return;
    }
    // Click on item body → load conversation
    const item = e.target.closest('.cm-item');
    if (item) {
      el.convManageModal.hidden = true;
      loadConversation(item.dataset.id);
    }
  });

  // mousedown on buttons → prevent focus stealing from search input
  el.convManageList.addEventListener('mousedown', (e) => {
    if (e.target.closest('.cm-rename') || e.target.closest('.cm-delete') || e.target.closest('.cm-checkbox')) {
      e.preventDefault();
    }
  });
}

async function _deleteSingle(id) {
  const conv = allConversations.find(c => c.id === id);
  const title = conv ? conv.title : '此对话';
  showConfirm('删除对话', '确定删除「' + title + '」？', async () => {
    try {
      await fetch('/api/conversations/' + id + '?project_dir=' + encodeURIComponent(state.projectDir), { method: 'DELETE' });
      allConversations = allConversations.filter(c => c.id !== id);
      if (state.convId === id) newChat();
      else refreshConvList();
      renderConvManageList();
      // Undo toast
      showToast('已删除「' + title + '」', 'ok');
    } catch (e) {
      // 修复: 添加错误处理
      console.error('删除对话失败:', e);
      showToast('删除对话失败', 'error');
    }
  }, '删除');
}

// Inline rename: replace title with input field
function startInlineRename(id) {
  const conv = allConversations.find(c => c.id === id);
  if (!conv) return;
  const item = el.convManageList.querySelector('.cm-item[data-id="' + id + '"]');
  if (!item) return;
  const titleEl = item.querySelector('.cm-title');
  if (!titleEl) return;
  const oldTitle = conv.title || '对话';
  const input = document.createElement('input');
  input.type = 'text';
  input.className = 'cm-rename-input';
  input.value = oldTitle;
  input.style.cssText = 'flex:1;font-size:13px;color:var(--text);background:var(--code-bg);border:1px solid var(--primary);border-radius:4px;padding:2px 6px;outline:none;';
  titleEl.replaceWith(input);
  input.focus();
  input.select();

  let done = false;
  const finish = async (save) => {
    if (done) return;
    done = true;
    const newTitle = input.value.trim();
    if (save && newTitle && newTitle !== oldTitle) {
      try {
        const res = await fetch('/api/conversations/' + id, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title: newTitle }),
        });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const saved = await res.json();
        conv.title = saved.title || newTitle;
        if (state.convId === id) el.convTitle.textContent = newTitle;
        refreshConvList();
        showToast('已重命名为「' + newTitle + '」', 'ok');
      } catch (e) {
        showToast('重命名失败', 'error');
      }
    }
    renderConvManageList();
  };
  input.onkeydown = (e) => {
    if (e.key === 'Enter') { e.preventDefault(); finish(true); }
    else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
  };
  input.onblur = () => finish(true);
}

// ===================== 清空全部会话 =====================
async function clearAllConversations() {
  showConfirm('清空全部会话', '确定删除【所有项目】的全部会话吗？\n此操作不可撤销，且会清空当前对话。', async () => {
    try {
      const r = await fetch('/api/conversations/clear_all', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({}) });
      if (r.ok) {
        const d = await r.json();
        newChat();
        showToast('已清空全部会话，共 ' + (d.deleted || 0) + ' 条', 'ok');
      } else {
        showToast('清空失败', 'error');
      }
    } catch (e) {
      showToast('清空失败', 'error');
    }
  }, '清空全部');
}

// ===================== 主题切换（白 / 黑） =====================
const THEME_KEY = 'agentstudio-theme';
function applyTheme(theme) {
  if (theme === 'dark') {
    document.documentElement.setAttribute('data-theme', 'dark');
    if (el.btnTheme) el.btnTheme.textContent = '☀️';
    if (el.btnTheme) el.btnTheme.title = '当前：黑色主题 · 点击切换为白色';
  } else {
    document.documentElement.setAttribute('data-theme', 'light');
    if (el.btnTheme) el.btnTheme.textContent = '🌙';
    if (el.btnTheme) el.btnTheme.title = '当前：白色主题 · 点击切换为黑色';
  }
  try { localStorage.setItem(THEME_KEY, theme); } catch (e) {}
}
function toggleTheme() {
  const cur = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
  applyTheme(cur === 'dark' ? 'light' : 'dark');
}
function initTheme() {
  let t = 'light';
  try { t = localStorage.getItem(THEME_KEY) || 'light'; } catch (e) {}
  applyTheme(t);
}

// ===================== 快捷键 =====================
function initShortcuts() {
  document.addEventListener('keydown', (e) => {
    // Ctrl/Cmd + Enter — 发送
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      if (document.activeElement === el.input) {
        e.preventDefault();
        sendMessage();
      }
      return;
    }
    // Escape — 关闭命令面板 / 停止生成
    if (e.key === 'Escape') {
      const cmdPalette = document.getElementById('cmdPalette');
      if (cmdPalette && !cmdPalette.hidden) {
        e.preventDefault();
        closeCmdPalette();
        return;
      }
      if (state.streaming && !state.aborting) {
        e.preventDefault();
        if (el.btnAbort && !el.btnAbort.hidden && !el.btnAbort.classList.contains('btn-continue')) {
          el.btnAbort.click();
        }
      }
      return;
    }
    // Ctrl/Cmd + n — 新建对话
    if ((e.ctrlKey || e.metaKey) && e.key === 'n') {
      e.preventDefault();
      newChat();
      return;
    }
    // Ctrl/Cmd + k — 打开命令面板
    if ((e.ctrlKey || e.metaKey) && e.key === 'k') {
      e.preventDefault();
      openCmdPalette();
      return;
    }
  });
}

// ===================== 命令面板 =====================

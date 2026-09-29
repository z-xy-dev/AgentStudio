'use strict';
let cmdPaletteItems = [];
let cmdPaletteSelected = 0;
let cmdPaletteFiltered = [];

function buildCmdPaletteItems() {
  const items = [];
  items.push(
    { section: '常用操作' },
    { id: 'new-chat', icon: '💬', title: '新建对话', desc: '开启一个新的对话', shortcut: 'Ctrl+N', action: () => { newChat(); } },
    { id: 'toggle-timeline', icon: '📊', title: '切换时间线面板', desc: '显示/隐藏右侧时间线', action: () => { toggleRightTab('timeline'); } },
    { id: 'toggle-files', icon: '📁', title: '切换文件面板', desc: '显示/隐藏右侧文件树', action: () => { toggleRightTab('files'); } },
    { id: 'toggle-terminal', icon: '💻', title: '切换终端面板', desc: '显示/隐藏底部终端', action: () => { toggleTerminal(); } },
  );
  // 模型列表
  const modelItems = [];
  const models = getAvailableModels();
  models.forEach(m => {
    modelItems.push({
      id: 'model-' + m.id,
      icon: '🤖',
      title: m.name + (m.rate ? '   ' + m.rate : ''),
      desc: '切换到 ' + m.name,
      shortcut: m.provider || '',
      action: () => { switchModel(m.id); }
    });
  });
  if (modelItems.length) {
    items.push({ section: '切换模型' });
    items.push(...modelItems);
  }
  items.push(
    { section: '工具' },
    { id: 'export-md', icon: '📝', title: '导出对话为 Markdown', desc: '将当前对话导出为 .md 文件', action: () => { exportConversation('md'); } },
    { id: 'export-json', icon: '📋', title: '导出对话为 JSON', desc: '将当前对话导出为 .json 文件', action: () => { exportConversation('json'); } },
    { id: 'clear-chat', icon: '🗑️', title: '清空当前对话', desc: '删除当前对话的所有消息', action: () => { showConfirm('清空对话', '确定要清空当前对话吗？', () => clearConversation(), '清空'); } },
    { id: 'settings', icon: '⚙️', title: '设置', desc: '打开设置面板', action: () => { openSettings(); } },
  );
  // 编辑器命令
  items.push(
    { section: '编辑器' },
    { id: 'save-file', icon: '💾', title: '保存当前文件', desc: '把编辑器内容写回磁盘 (Ctrl/Cmd+S)', action: () => saveCurrentFile() },
    { id: 'reload-file', icon: '🔄', title: '重新加载当前文件', desc: '从磁盘重新读取并刷新编辑器', action: () => { if (currentFile) previewFile(currentFile.path); } },
    { id: 'replace-sel', icon: '✏️', title: '替换选中内容…', desc: '将编辑器中的选中文本替换为指定内容', action: () => promptReplaceSelection() },
    { id: 'ai-edit-sel', icon: '🤖', title: '用 AI 修改选中代码', desc: '把选中代码填入输入框，由 AI 应用 Edit 并生成 diff', action: () => aiEditSelection() },
  );
  cmdPaletteItems = items;
}

function openCmdPalette() {
  buildCmdPaletteItems();
  ensurePaletteFiles();   // 异步预拉文件树，供「文件快速打开」使用（不阻塞）
  const palette = document.getElementById('cmdPalette');
  const input = document.getElementById('cmdPaletteInput');
  palette.hidden = false;
  cmdPaletteFiltered = cmdPaletteItems.filter(i => !i.section);
  cmdPaletteSelected = 0;
  renderCmdPalette();
  setTimeout(() => { input.focus(); input.select(); }, 10);
}

function closeCmdPalette() {
  const palette = document.getElementById('cmdPalette');
  palette.hidden = true;
  document.getElementById('cmdPaletteInput').value = '';
}

function renderCmdPalette() {
  const list = document.getElementById('cmdPaletteList');
  if (cmdPaletteFiltered.length === 0) {
    list.innerHTML = '<div class="cmd-palette-empty">没有找到匹配的命令</div>';
    return;
  }
  let html = '';
  let currentSection = '';
  cmdPaletteFiltered.forEach((item, idx) => {
    if (item.section) {
      if (item.section !== currentSection) {
        html += `<div class="cmd-palette-section">${escapeHtml(item.section)}</div>`;
        currentSection = item.section;
      }
      return;
    }
    const active = idx === cmdPaletteSelected ? 'active' : '';
    html += `<div class="cmd-palette-item ${active}" data-idx="${idx}">
      <div class="cmd-palette-item-icon">${item.icon || '📄'}</div>
      <div class="cmd-palette-item-body">
        <div class="cmd-palette-item-title">${escapeHtml(item.title)}</div>
        <div class="cmd-palette-item-desc">${escapeHtml(item.desc || '')}</div>
      </div>
      ${item.shortcut ? `<div class="cmd-palette-item-shortcut">${escapeHtml(item.shortcut)}</div>` : ''}
    </div>`;
  });
  list.innerHTML = html;

  // 绑定点击
  list.querySelectorAll('.cmd-palette-item').forEach(el => {
    el.onclick = () => {
      const idx = parseInt(el.dataset.idx);
      executeCmdItem(idx);
    };
  });
}

function filterCmdPalette(query) {
  query = query.toLowerCase().trim();
  if (!query) {
    cmdPaletteFiltered = cmdPaletteItems.slice();
  } else {
    // 保留 section 结构
    const result = [];
    let currentSection = null;
    let sectionHasItems = false;
    cmdPaletteItems.forEach(item => {
      if (item.section) {
        if (currentSection && sectionHasItems) {
          // 上一个 section 有 item，保留
        }
        currentSection = item;
        sectionHasItems = false;
        result.push(item);
      } else {
        const title = (item.title || '').toLowerCase();
        const desc = (item.desc || '').toLowerCase();
        if (title.includes(query) || desc.includes(query)) {
          sectionHasItems = true;
          result.push(item);
        }
      }
    });
    // 过滤掉没有 item 的 section
    cmdPaletteFiltered = result.filter((item, i, arr) => {
      if (!item.section) return true;
      // 看后面有没有非 section 项（在下一个 section 之前）
      for (let j = i + 1; j < arr.length; j++) {
        if (arr[j].section) break;
        return true;
      }
      return false;
    });
  }
  // 追加「文件快速打开」结果：在关键词非空时，按路径模糊匹配项目内文件
  if (query && paletteFileList.length) {
    const files = paletteFileList.filter(p => p.toLowerCase().includes(query)).slice(0, 40);
    if (files.length) {
      cmdPaletteFiltered.push({ section: '文件' });
      files.forEach(p => cmdPaletteFiltered.push({
        id: 'open:' + p, icon: '📄', title: p, desc: '打开文件',
        action: () => previewFile(p),
      }));
    }
  }
  cmdPaletteSelected = 0;
  // 跳过 section 找到第一个可执行项
  while (cmdPaletteSelected < cmdPaletteFiltered.length && cmdPaletteFiltered[cmdPaletteSelected].section) {
    cmdPaletteSelected++;
  }
  renderCmdPalette();
}

function executeCmdItem(idx) {
  const item = cmdPaletteFiltered[idx];
  if (!item || item.section) return;
  closeCmdPalette();
  if (item.action) item.action();
}

function switchModel(modelId) {
  const sel = document.getElementById('modelSelect');
  if (sel) {
    sel.value = modelId;
    sel.dispatchEvent(new Event('change'));
  }
}

function getAvailableModels() {
  const sel = document.getElementById('modelSelect');
  if (!sel) return [];
  return Array.from(sel.options).map(o => ({
    id: o.value,
    name: o.dataset.label || o.textContent,   // 不带倍率后缀的干净名字，供搜索匹配用
    provider: o.dataset.provider || '',
    rate: (state.modelRates || {})[o.value] || '',
  }));
}

function toggleRightTab(tabName) {
  const tabs = document.querySelectorAll('.right-tab-btn');
  tabs.forEach(t => {
    if (t.dataset.tab === tabName) t.click();
  });
}

function toggleTerminal() {
  const term = document.getElementById('terminalPanel');
  if (term) term.hidden = !term.hidden;
}

function clearConversation() {
  if (!state.convId) return;
  fetch(`/api/conversations/${state.convId}?project_dir=${encodeURIComponent(state.projectDir)}`, {
    method: 'DELETE',
  }).then(() => {
    state.messages = [];
    state.convId = null;
    resetCtxUsage();   // 清空对话：占用指示归零
    clearMessages();
    el.convTitle.textContent = '新对话';
    refreshConvList();
  }).catch((e) => {
    // 修复: 添加错误处理
    console.error('清空对话失败:', e);
    showToast('清空对话失败', 'error');
  });
}

// 导出对话
function exportConversation(format) {
  if (!state.convId || !state.messages || state.messages.length === 0) {
    showToast('没有可导出的内容', 'error');
    return;
  }
  const title = el.convTitle.textContent || 'conversation';
  const safeTitle = title.replace(/[\\/:*?"<>|]/g, '_').slice(0, 50);
  const date = new Date().toISOString().slice(0, 10);

  if (format === 'json') {
    const data = {
      title,
      exported_at: new Date().toISOString(),
      messages: state.messages.filter(m => m.role === 'user' || m.role === 'assistant').map(m => ({
        role: m.role,
        content: m.content || '',
        model: m.model_id || undefined,
        timestamp: m.timestamp || undefined,
      })),
    };
    downloadFile(`${safeTitle}_${date}.json`, JSON.stringify(data, null, 2), 'application/json');
  } else {
    // Markdown
    let md = `# ${title}\n\n> 导出时间：${new Date().toLocaleString()}\n\n---\n\n`;
    state.messages.forEach(m => {
      if (m.role === 'user') {
        md += `## 🧑 用户\n\n${m.content || ''}\n\n`;
      } else if (m.role === 'assistant') {
        md += `## 🤖 助手`;
        if (m.model_id) md += ` (${m.model_id})`;
        md += '\n\n';
        if (m.thinking) md += `<details><summary>思考过程</summary>\n\n${m.thinking}\n\n</details>\n\n`;
        md += `${m.content || ''}\n\n`;
      }
    });
    downloadFile(`${safeTitle}_${date}.md`, md, 'text/markdown');
  }
}

function downloadFile(filename, content, mime) {
  const blob = new Blob([content], { type: mime + ';charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

function initCmdPaletteInput() {
  const input = document.getElementById('cmdPaletteInput');
  if (!input) return;
  input.addEventListener('input', (e) => {
    filterCmdPalette(e.target.value);
  });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      moveCmdSelection(1);
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      moveCmdSelection(-1);
    } else if (e.key === 'Enter') {
      e.preventDefault();
      executeCmdItem(cmdPaletteSelected);
    }
  });
  // 点击 overlay 关闭
  const overlay = document.querySelector('.cmd-palette-overlay');
  if (overlay) overlay.onclick = closeCmdPalette;
}

function moveCmdSelection(dir) {
  const items = cmdPaletteFiltered;
  let idx = cmdPaletteSelected + dir;
  while (idx >= 0 && idx < items.length) {
    if (!items[idx].section) {
      cmdPaletteSelected = idx;
      renderCmdPalette();
      // 滚动到可视区
      const el = document.querySelector('.cmd-palette-item.active');
      if (el) el.scrollIntoView({ block: 'nearest' });
      return;
    }
    idx += dir;
  }
}

// ===================== 设置 =====================
async function openSettings() {
  try {
    const r = await fetch('/api/config');
    const cfg = await r.json();
    renderModelList(cfg);
    $('#setVisionKey').value = (cfg.vision && cfg.vision.api_key) || '';
    $('#setVisionUrl').value = (cfg.vision && cfg.vision.base_url) || 'https://dashscope.aliyuncs.com/compatible-mode/v1';
    $('#setVisionModel').value = (cfg.vision && cfg.vision.model) || 'qwen3-vl-plus';
    $('#setImageKey').value = (cfg.image && cfg.image.api_key) || '';
    $('#setImageModel').value = (cfg.image && cfg.image.model) || 'wanx2.1-t2i-turbo';
    $('#setSearchKey').value = (cfg.search && cfg.search.api_key) || '';
    $('#setSearchProvider').value = (cfg.search && cfg.search.provider) || 'auto';
    $('#setPermMode').value = (cfg.agent && cfg.agent.permission_mode) || 'ask';
    // 默认开；只有显式 false 才不勾
    $('#setAutoReview').checked = !(cfg.agent && cfg.agent.auto_code_review === false);
    try { $('#setHooks').value = JSON.stringify(cfg.hooks || { pre_tool: [], post_edit: [], on_done: [] }, null, 2); }
    catch (_) { $('#setHooks').value = '{\n  "pre_tool": [],\n  "post_edit": [],\n  "on_done": []\n}'; }
    try { $('#setAutomations').value = JSON.stringify(cfg.automations || [], null, 2); }
    catch (_) { $('#setAutomations').value = '[]'; }
    $('#setTabComplete').checked = (cfg.tab_complete ? cfg.tab_complete.enabled !== false : true);
    $('#setTabModel').value = (cfg.tab_complete && cfg.tab_complete.model) || '';
    openModal('settingsModal');
  } catch (e) {
    // 修复: 添加错误处理
    console.error('加载设置失败:', e);
    showToast('加载设置失败', 'error');
  }
}

function renderModelList(cfg) {
  const models = cfg.models || [];
  const activeId = cfg.active_model_id || (models[0] && models[0].id);
  const box = $('#modelList');
  box.innerHTML = '';
  const rateBase = modelRateBase(models, cfg.model_rate_base_id);
  // 基准模型下拉：选项跟着 models 走，所以新增/改名模型后不用改 HTML
  const baseSel = $('#setRateBase');
  if (baseSel) {
    const wantBase = cfg.model_rate_base_id || 'auto';
    baseSel.innerHTML = '<option value="auto">自动（取所有在用的模型里最便宜的一档）</option>'
      + models.map(m => '<option value="' + escapeHtml(m.id) + '">' + escapeHtml(m.label || m.model || m.id) + '</option>').join('');
    baseSel.value = models.some(m => m.id === wantBase) ? wantBase : 'auto';
    if (!baseSel.value) baseSel.value = 'auto';
  }
  models.forEach((m) => {
    const isActive = m.id === activeId;
    const rate = modelRateLabel(m, rateBase);
    const card = document.createElement('div');
    card.className = 'model-card' + (isActive ? ' active' : '');
    card.innerHTML =
      '<div class="model-card-head"><span class="mc-title">' + escapeHtml(m.label) + '</span>' +
      (rate ? '<span class="mc-rate" title="' + escapeHtml(modelRateFull(m, rateBase)) + '">' + escapeHtml(rate) + '</span>' : '') +
      (isActive ? '<span class="mc-tag">当前</span>' : '') + '</div>' +
      (m.note ? '<div class="mc-note">' + escapeHtml(m.note) + '</div>' : '') +
      '<label>API Key</label>' +
      '<input data-f="api_key" type="password" placeholder="留空则未配置" value="' + escapeHtml(m.api_key || '') + '">' +
      '<label>Base URL</label>' +
      '<input data-f="base_url" placeholder="https://..." value="' + escapeHtml(m.base_url || '') + '">' +
      '<label>模型名</label>' +
      '<input data-f="model" placeholder="如 deepseek-chat / gpt-5 / claude-sonnet-4-6" value="' + escapeHtml(m.model || '') + '">' +
      // 自定义余额查询：没有内置余额 API 的模型，用户可以自己填一个查询端点
      '<details class="mc-bal"' + ((m.balance_url || m.balance_path || m.balance_currency || m.balance_headers) ? ' open' : '') + '>' +
      '<summary>自定义余额查询（可选）</summary>' +
      '<label>接口地址（完整 GET 地址，留空=用内置识别）</label>' +
      '<input data-f="balance_url" placeholder="https://api.example.com/v1/me/balance" value="' + escapeHtml(m.balance_url || '') + '">' +
      '<label>余额字段路径</label>' +
      '<input data-f="balance_path" placeholder="如 data.available_balance 或 balance_infos.0.total_balance" value="' + escapeHtml(m.balance_path || '') + '">' +
      '<label>货币（默认 CNY）</label>' +
      '<input data-f="balance_currency" placeholder="CNY / USD" value="' + escapeHtml(m.balance_currency || '') + '">' +
      '<label>认证方式</label>' +
      '<select data-f="balance_auth">' +
      '<option value="bearer"' + ((m.balance_auth || 'bearer') === 'bearer' ? ' selected' : '') + '>Bearer Token（默认，如 DeepSeek/Kimi）</option>' +
      '<option value="raw"' + (m.balance_auth === 'raw' ? ' selected' : '') + '>裸 Key（Authorization: key 本身，如智谱）</option>' +
      '<option value="none"' + (m.balance_auth === 'none' ? ' selected' : '') + '>不带认证头（Cookie/x-api-key 放附加头）</option>' +
      '</select>' +
      '<label>附加请求头 JSON（可选；值里可用 {{api_key}} 代指该模型的 Key）</label>' +
      '<input data-f="balance_headers" placeholder=\'{"x-api-key": "{{api_key}}"}\' value="' + escapeHtml(m.balance_headers || '') + '">' +
      '</details>' +
      '<div class="mc-actions"><button class="mc-set" data-id="' + escapeHtml(m.id) + '"' + (isActive ? ' disabled' : '') + '>' +
      (isActive ? '已选中' : '设为当前模型') + '</button></div>';
    box.appendChild(card);
  });
  box.querySelectorAll('.mc-set').forEach((b) => {
    b.onclick = async () => {
      const id = b.getAttribute('data-id');
      try {
        await fetch('/api/config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ active_model_id: id }) });
        loadBadge();
        const r2 = await fetch('/api/config');
        renderModelList(await r2.json());
      } catch (e) {
        // 修复: 添加错误处理
        console.error('切换模型失败:', e);
        showToast('切换模型失败', 'error');
      }
    };
  });
}

// ===================== 上下文模式开关（大项目 / 短任务）=====================
// 对应后端 config.agent.context_profile。切换即时生效（下一轮读取），无需重启。
const CONTEXT_PROFILE_LABELS = {
  large_project: '大项目',
  short_task: '短任务',
};
function initModeSwitch(cfg) {
  const wrap = document.getElementById('modeSwitch');
  if (!wrap) return;
  const cur = (cfg && cfg.agent && cfg.agent.context_profile) || 'short_task';
  wrap.querySelectorAll('.mode-opt').forEach(function (b) {
    const v = b.getAttribute('data-mode');
    b.classList.toggle('active', v === cur);
    b.onclick = function () { setContextProfile(v); };
  });
}
async function setContextProfile(mode) {
  if (!CONTEXT_PROFILE_LABELS[mode]) return;
  try {
    await fetch('/api/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ agent: { context_profile: mode } }),
    });
    const wrap = document.getElementById('modeSwitch');
    if (wrap) wrap.querySelectorAll('.mode-opt').forEach(function (b) {
      b.classList.toggle('active', b.getAttribute('data-mode') === mode);
    });
    showToast('已切换到「' + CONTEXT_PROFILE_LABELS[mode] + '」模式', 'ok');
  } catch (e) {
    console.error('切换上下文模式失败:', e);
    showToast('切换失败', 'error');
  }
}

async function saveSettings() {
  try {
    const cfg = await (await fetch('/api/config')).json();
    const models = (cfg.models || []).map((m) => {
      const card = Array.from(document.querySelectorAll('#modelList .model-card'))
        .find((c) => c.querySelector('.mc-set').getAttribute('data-id') === m.id);
      if (card) {
        m = Object.assign({}, m);
        m.api_key = card.querySelector('[data-f="api_key"]').value;
        m.base_url = card.querySelector('[data-f="base_url"]').value;
        m.model = card.querySelector('[data-f="model"]').value;
        // 自定义余额查询（留空=不启用，走内置识别/控制台提示）
        m.balance_url = card.querySelector('[data-f="balance_url"]').value.trim();
        m.balance_path = card.querySelector('[data-f="balance_path"]').value.trim();
        m.balance_currency = card.querySelector('[data-f="balance_currency"]').value.trim();
        m.balance_auth = card.querySelector('[data-f="balance_auth"]').value;
        // 附加请求头：存原始字符串（后端负责 JSON 解析，非法内容静默忽略）
        m.balance_headers = card.querySelector('[data-f="balance_headers"]').value.trim();
      }
      return m;
    });
    const payload = {
      models: models,
      active_model_id: cfg.active_model_id,
      model_rate_base_id: ($('#setRateBase') && $('#setRateBase').value) || 'auto',
      vision: { provider: 'qwen', api_key: $('#setVisionKey').value, base_url: $('#setVisionUrl').value, model: $('#setVisionModel').value },
      image: { provider: 'wanx', api_key: $('#setImageKey').value, model: $('#setImageModel').value, default_size: (cfg.image && cfg.image.default_size) || '1024*1024' },
      search: { provider: $('#setSearchProvider').value || 'auto', api_key: $('#setSearchKey').value },
      agent: { permission_mode: $('#setPermMode').value, auto_code_review: !!$('#setAutoReview').checked },
      hooks: (() => { try { return JSON.parse($('#setHooks').value || '{}'); } catch (e) { showToast('Hooks JSON 格式错误，保存已取消', 'error'); throw e; } })(),
      automations: (() => { try { return JSON.parse($('#setAutomations').value || '[]'); } catch (e) { showToast('Automations JSON 格式错误，保存已取消', 'error'); throw e; } })(),
      tab_complete: {
        enabled: !!$('#setTabComplete').checked,
        model: $('#setTabModel').value.trim(),
        base_url: (cfg.tab_complete && cfg.tab_complete.base_url) || '',
        api_key: (cfg.tab_complete && cfg.tab_complete.api_key) || '',
      },
    };
    await fetch('/api/config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    closeModal('settingsModal');
    loadBadge();
    showToast('设置已保存', 'ok');
  } catch (e) {
    // 修复: 添加错误处理
    console.error('保存设置失败:', e);
    showToast('保存设置失败', 'error');
  }
}

async function saveProjectDir(dir) {
  if (!dir) return;
  try {
    await fetch('/api/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server: { default_project_dir: dir } })
    });
  } catch (e) {
    console.warn('保存项目目录失败:', e);
  }
}

// ===================== 目录选择 =====================
let dirCurrent = '';
async function openDirPicker() {
  dirCurrent = state.projectDir || (window.DEFAULT_HOME || '');
  await renderDir(dirCurrent);
  openModal('dirModal');
}
async function renderDir(path) {
  dirCurrent = path;
  el.dirPath = $('#dirPath'); $('#dirPath').textContent = path;
  try {
    const r = await fetch('/api/fs/list?path=' + encodeURIComponent(path));
    const data = await r.json();
    const box = $('#dirEntries');
    box.innerHTML = '';
    if (data.parent) {
      const up = document.createElement('div');
      up.className = 'dir-entry';
      up.innerHTML = '<span class="ic">↩</span> ..';
      up.onclick = () => renderDir(data.parent);
      box.appendChild(up);
    }
    (data.entries || []).forEach((e) => {
      const d = document.createElement('div');
      d.className = 'dir-entry';
      d.innerHTML = `<span class="ic">📁</span> ${escapeHtml(e.name)}`;
      d.onclick = () => renderDir(e.path);
      box.appendChild(d);
    });
  } catch (e) {
    // 修复: 添加错误处理
    console.error('加载目录失败:', e);
    showToast('加载目录失败', 'error');
  }
}

// ===================== Modal 通用 =====================
function openModal(id) { $('#' + id).hidden = false; }
function closeModal(id) { $('#' + id).hidden = true; }

// 通用浮动面板拖拽移动（通过 header 拖动整个面板）
function _setupPanelDrag(panelEl, handleEl) {
  if (!panelEl || !handleEl) return;
  let dragging = false;
  let offsetX = 0, offsetY = 0;
  handleEl.style.cursor = 'move';
  handleEl.style.userSelect = 'none';
  handleEl.addEventListener('mousedown', (e) => {
    if (e.target.closest('button')) return;
    dragging = true;
    const rect = panelEl.getBoundingClientRect();
    offsetX = e.clientX - rect.left;
    offsetY = e.clientY - rect.top;
    panelEl.style.transition = 'none';
    e.preventDefault();
  });
  document.addEventListener('mousemove', (e) => {
    if (!dragging) return;
    let x = e.clientX - offsetX;
    let y = e.clientY - offsetY;
    x = Math.max(0, Math.min(window.innerWidth - panelEl.offsetWidth, x));
    y = Math.max(0, Math.min(window.innerHeight - 40, y));
    panelEl.style.left = x + 'px';
    panelEl.style.top = y + 'px';
    panelEl.style.right = 'auto';
    panelEl.style.bottom = 'auto';
  });
  document.addEventListener('mouseup', () => {
    if (dragging) {
      dragging = false;
      panelEl.style.transition = '';
    }
  });
}

// ===================== 初始化 =====================
function loadBadge() {
  return fetch('/api/config').then((r) => r.json()).then((cfg) => {
    const models = cfg.models || [];
    const activeId = cfg.active_model_id || (models[0] && models[0].id);
    const active = models.find((m) => m.id === activeId) || models[0] || {};
    const vis = (cfg.vision && cfg.vision.model) || 'qwen';
    const img = (cfg.image && cfg.image.model) || 'wanx';
    const base = modelRateBase(models, cfg.model_rate_base_id);
    const activeRate = modelRateLabel(active, base);
    el.modelBadge.textContent = `主:${active.label || active.model || '?'}`
      + (activeRate ? `(${activeRate})` : '')
      + ` · 视觉:${vis} · 生图:${img}`;
    el.modelBadge.title = '主模型 ' + (active.label || active.model || '?') + '：'
      + (modelRateFull(active, base) || '未配置单价')
      + '。倍率以「' + (cfg.model_rate_base_id || '自动取最便宜') + '」为 1.00x 基准。';
    // 缓存到 state，供详情卡片等地方使用
    state.models = models;
    state.modelRateBaseId = cfg.model_rate_base_id || 'auto';
    state.activeModelId = activeId;
    state.visionModel = vis;
    state.imageModel = img;
    fillModelSelect(models, activeId, cfg.model_rate_base_id);
  }).catch((e) => {
    // 修复: 添加错误处理
    console.error('加载配置失败:', e);
  });
}

function fillModelSelect(models, activeId, baseId) {
  el.modelSelect.innerHTML = '';
  state.modelLabels = {};
  state.modelRates = {};
  state.modelInsightsCache = {};
  state.modelBlocked = {};
  const base = modelRateBase(models, baseId);
  // 下拉列表精简：只显示模型名 + 状态点（●已配置/○未配置）
  // 详细价格、倍率、推荐场景等放在旁边的信息条 + 悬浮详情卡里
  (models || []).forEach((m) => {
    state.modelLabels[m.id] = m.label || m.model || m.id;
    const rate = modelRateLabel(m, base);
    state.modelRates[m.id] = rate;
    state.modelInsightsCache[m.id] = getModelInsights(m, base);
    // reasoning_blocked：后端实测该模型要求回传 reasoning_content（thinking 档），
    // 本版本多轮必然失败。只做提示，绝不替用户切换模型。
    state.modelBlocked[m.id] = !!m.reasoning_blocked;
    const opt = document.createElement('option');
    opt.value = m.id;
    const isFree = blendedPriceUsd(m.pricing) === 0;
    opt.textContent = m.label + (m.api_key ? ' ●' : ' ○') + (isFree ? '  免费' : '')
      + (m.reasoning_blocked ? '  ⚠️多轮不可用' : '');
    // 原始名字单独存一份：命令面板搜索时不该被后缀干扰
    opt.dataset.label = m.label || m.model || m.id;
    if (m.id === activeId) opt.selected = true;
    el.modelSelect.appendChild(opt);
  });
  updateModelHint();
  updateModelInfoChip();
}

function modelLabel(id) {
  if (!id) return '';
  return state.modelLabels[id] || id;
}

// 更新模型信息条（选择器旁边的小胶囊）
function updateModelInfoChip() {
  if (!el.modelInfoChip) return;
  const id = el.modelSelect.value;
  const rate = (state.modelRates || {})[id] || '';
  const insights = (state.modelInsightsCache || {})[id] || { tags: [], scenarios: [] };

  if (el.modelInfoRate) {
    el.modelInfoRate.textContent = rate || '—';
  }
  if (el.modelInfoTags) {
    // 信息条上只显示前 1-2 个最关键的标签
    const displayTags = insights.tags
      .filter(t => t.type === 'good' || t.type === 'premium' || t.type === 'danger')
      .slice(0, 2)
      .map(t => t.text);
    if (displayTags.length === 0 && insights.tags.length > 0) {
      displayTags.push(insights.tags[0].text);
    }
    el.modelInfoTags.textContent = displayTags.join(' · ');
  }
}

// 显示模型详情悬浮卡片
function showModelDetailPopover() {
  if (!el.modelDetailPopover) return;
  const id = el.modelSelect.value;
  const models = state.models || [];
  const m = models.find(x => x.id === id);
  if (!m) return;

  const base = modelRateBase(models, state.modelRateBaseId);
  const insights = getModelInsights(m, base);
  const rate = modelRateLabel(m, base);

  el.mdpTitle.textContent = m.label || m.model || id;
  el.mdpSubtitle.textContent = m.model + (m.provider ? ' · ' + m.provider : '');

  el.mdpPrice.textContent = modelPriceShort(m);
  const rateText = rate ? '综合倍率 ' + rate : '';
  el.mdpPriceNote.textContent = rateText + (rate ? ' · 按 75% 输入 + 25% 输出折算' : '');

  // 推荐场景 + 标签
  const allTags = [];
  if (insights.scenarios.length) {
    insights.scenarios.forEach(s => allTags.push({ text: s, type: 'info' }));
  }
  insights.tags.forEach(t => allTags.push(t));
  if (allTags.length) {
    el.mdpTags.innerHTML = allTags.map(t =>
      '<span class="mdp-tag ' + (t.type || '') + '">' + escapeHtml(t.text) + '</span>'
    ).join('');
  } else {
    el.mdpTags.innerHTML = '<span style="color:var(--muted);font-size:12px;">暂无</span>';
  }

  // 说明（note）
  if (m.note) {
    el.mdpNoteSection.style.display = '';
    // 把 markdown 风格的 **加粗** 转成 <strong>
    let noteHtml = escapeHtml(m.note);
    noteHtml = noteHtml.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
    el.mdpNote.innerHTML = noteHtml;
  } else {
    el.mdpNoteSection.style.display = 'none';
  }

  // 配套模型（视觉 / 生图）
  const mdpVision = document.getElementById('mdpVision');
  const mdpImage = document.getElementById('mdpImage');
  if (mdpVision) mdpVision.textContent = state.visionModel || '—';
  if (mdpImage) mdpImage.textContent = state.imageModel || '—';

  el.modelDetailPopover.hidden = false;
}

function hideModelDetailPopover() {
  if (el.modelDetailPopover) el.modelDetailPopover.hidden = true;
}

// 输入框下方提示：下一条消息将由哪个模型处理 + 推荐场景
function updateModelHint() {
  if (!el.modelHint) return;
  const id = el.modelSelect.value;
  const insights = (state.modelInsightsCache || {})[id] || { scenarios: [] };
  const scenario = insights.scenarios[0] || '';
  // ⚠️ thinking 档模型会在多轮对话时必然失败，必须提前说清楚。
  //    这里**只提示**：换不换由用户决定，代码绝不自动改 active_model_id。
  if ((state.modelBlocked || {})[id]) {
    el.modelHint.textContent = '⚠️ ' + (modelLabel(id) || id)
      + ' 属推理(thinking)档，本版本多轮对话会失败 —— 请在下方模型选择器里换成非 thinking 档（仅提示，不会自动切换）';
    return;
  }
  el.modelHint.textContent = '下一条由 🤖 ' + (modelLabel(id) || id) + ' 处理'
    + (scenario ? ' · 适合：' + scenario : '');
}

function bind() {
  el.btnNew.onclick = newChat;

  // 事件委托：思考块/工具块折叠（替代 inline onclick）
  el.messages.addEventListener('click', (e) => {
    const header = e.target.closest('[data-toggle]');
    if (!header) return;
    const block = header.parentElement;
    if (!block) return;
    if (header.dataset.toggle === 'think') {
      block.classList.toggle('think-collapsed');
      // 记住用户手动展开/收起的状态，重渲染时不丢失
      const ts = block.dataset.thinkTs;
      const nowExpanded = !block.classList.contains('think-collapsed');
      // 展开时退出极简态，恢复完整卡片外观；收起时由重渲染自动回到极简态
      if (nowExpanded) block.classList.remove('think-min');
      if (ts) {
        const m = state.messages.find((x) => String(x._ts) === String(ts));
        if (m) m._thinkExpanded = nowExpanded;
      }
    } else if (header.dataset.toggle === 'tool') {
      block.classList.toggle('tool-collapsed');
      // 记住展开状态（key=稳定 tool_id），流式重渲染不丢失
      const tKey = block.dataset.toolKey;
      const tTs = block.dataset.toolTs;
      if (tKey && tTs) {
        const m = state.messages.find((x) => String(x._ts) === String(tTs));
        if (m) {
          m._toolsExpanded = m._toolsExpanded || {};
          m._toolsExpanded[tKey] = !block.classList.contains('tool-collapsed');
        }
      }
    }
  });
  // 事件委托：文件面板「展开其余 / 收起」
  el.messages.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-fp-toggle]');
    if (!btn) return;
    const panel = btn.closest('.file-panel');
    const rest = panel && panel.querySelector('.fp-rest');
    if (!rest) return;
    const wasHidden = rest.hidden;
    rest.hidden = !wasHidden;
    btn.textContent = wasHidden ? '收起 ▲' : '展开其余 ' + rest.children.length + ' 个 ▼';
    const ts = panel.dataset.fpTs;
    if (ts) {
      const m = state.messages.find((x) => String(x._ts) === String(ts));
      if (m) m._fpExpanded = wasHidden;
    }
  });
  // 事件委托：内嵌文件卡片（点击预览 / 打开 diff）
  // 走委托而不是 buildRow 里逐个 onclick —— 卡片 HTML 由 renderFileChips 生成在
  // buildInner 的字符串里，渲染时拿不到元素也没法闭包捕获 msg，只能靠 data 反查。
  el.messages.addEventListener('click', (e) => {
    const chip = e.target.closest('[data-file-chip]');
    if (!chip) return;
    const path = chip.dataset.fileChip || '';
    if (!path) return;
    const diffId = chip.dataset.diffId || '';
    const ts = chip.dataset.msgTs || '';
    const m = ts ? state.messages.find((x) => String(x._ts) === String(ts)) : null;
    const entry = (m && m.files) ? m.files[path] : null;
    if (diffId || (entry && entry.kind === 'edit')) openFileDiff(diffId, path);
    else previewFile(path);
  });
  // 事件委托：内联 diff 卡片（展开/收起、接受、拒绝、在面板打开）
  el.messages.addEventListener('click', (e) => {
    const actBtn = e.target.closest('[data-action^="inline-diff-"]');
    if (!actBtn) return;
    e.stopPropagation();
    const card = actBtn.closest('.inline-diff-card');
    if (!card) return;
    const diffId = card.dataset.diffId || '';
    const action = actBtn.dataset.action;
    if (action === 'inline-diff-toggle') {
      toggleInlineDiff(actBtn);
      return;
    }
    if (action === 'inline-diff-open') {
      if (diffId) showDiffDetail(diffId);
      return;
    }
    if (!diffId) return;
    const refresh = () => {
      const d = diffPanelState.diffs && diffPanelState.diffs[diffId];
      const status = d ? (d.status || 'accepted') : 'accepted';
      card.classList.remove('s-pending', 's-accepted', 's-rejected');
      card.classList.add('s-' + status);
      const head = card.querySelector('.idc-head');
      if (head) {
        const badge = head.querySelector('.inline-diff-pending, .idc-status');
        if (badge) {
          badge.outerHTML = '<span class="idc-status s-' + status + '">'
            + (status === 'rejected' ? '已拒绝' : '已接受') + '</span>';
        }
      }
      const actions = card.querySelector('.idc-actions');
      if (actions) actions.remove();
    };
    if (action === 'inline-diff-accept') acceptDiff(diffId).then(refresh);
    else if (action === 'inline-diff-reject') rejectDiff(diffId).then(refresh);
  });
  // 对话搜索
  const convSearch = document.getElementById('convSearch');
  if (convSearch) {
    let convSearchTimer = null;
    convSearch.addEventListener('input', (e) => {
      convSearchQuery = e.target.value;
      clearTimeout(convSearchTimer);
      if (!convSearchQuery.trim()) {
        convSearchResults = null;
        renderConvList();
        return;
      }
      // 换关键词时先退回本地标题过滤，别顶着上一轮的结果
      convSearchResults = null;
      renderConvList();
      convSearchTimer = setTimeout(() => runConvSearch(convSearchQuery), 300);
    });
  }
  // 上滚到接近顶部时补一批更早的历史（长会话不会一次性把行全建出来）
  if (el.messages && !el.messages.__histScrollBound) {
    el.messages.__histScrollBound = true;
    el.messages.addEventListener('scroll', () => {
      if (!el.messages) return;
      if (el.messages.scrollTop < 120) _loadMoreHistory();
    }, { passive: true });
  }
  el.btnSettings.onclick = openSettings;
  el.btnUsage.onclick = openUsageModal;
  el.btnUsageRefresh.onclick = () => { fetchTotals(); fetchBalances(); };
  // 干净退出
  if (el.btnShutdown) {
    el.btnShutdown.onclick = () => {
      if (!confirm('确定要退出 AgentStudio 吗？\n\n所有正在运行的后台任务会被终止，服务将关闭。\n（只关闭 AgentStudio 自己启动的进程，不会误杀其他程序）')) return;
      fetch('/api/shutdown', { method: 'POST' })
        .then(r => r.json())
        .then(data => {
          showToast('正在关闭 AgentStudio…', 'info');
          // 显示关闭中状态
          document.body.style.opacity = '0.5';
          document.body.style.pointerEvents = 'none';
          // 2 秒后关闭标签页或显示已关闭
          setTimeout(() => {
            document.body.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100vh;font-size:20px;color:var(--text-muted);">AgentStudio 已关闭，你可以安全关闭此标签页。</div>';
            document.body.style.opacity = '1';
            document.body.style.pointerEvents = 'auto';
          }, 2000);
        })
        .catch(e => {
          // 即使请求失败也可能服务已经挂了，同样显示关闭中
          showToast('正在关闭…', 'info');
          setTimeout(() => {
            document.body.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100vh;font-size:20px;color:var(--text-muted);">AgentStudio 已关闭，你可以安全关闭此标签页。</div>';
          }, 1500);
        });
    };
  }
  // 模型总台
  if (el.btnModelDash) {
    el.btnModelDash.addEventListener('click', (e) => {
      e.stopPropagation();
      openModelDash();
    });
  }
  if (el.mdFilterTags) {
    el.mdFilterTags.addEventListener('click', (e) => {
      const btn = e.target.closest('.md-filter');
      if (!btn) return;
      mdState.filter = btn.getAttribute('data-filter') || 'all';
      el.mdFilterTags.querySelectorAll('.md-filter').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      renderModelDashGrid();
    });
  }
  if (el.mdSearch) {
    el.mdSearch.addEventListener('input', () => {
      mdState.search = el.mdSearch.value;
      renderModelDashGrid();
    });
  }
  el.modelSelect.onchange = async () => {
    const id = el.modelSelect.value;
    updateModelHint();
    updateModelInfoChip();
    if (!el.modelDetailPopover.hidden) showModelDetailPopover();
    try {
      await fetch('/api/config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ active_model_id: id }) });
      loadBadge();
      fetchBalances();
      if (!$('#settingsModal').hidden) {
        const r2 = await fetch('/api/config');
        renderModelList(await r2.json());
      }
    } catch (e) {
      // 修复: 添加错误处理
      console.error('切换模型失败:', e);
      showToast('切换模型失败', 'error');
    }
  };
  // 模型信息条：点击切换详情卡片显示
  if (el.modelInfoChip) {
    el.modelInfoChip.addEventListener('click', (e) => {
      e.stopPropagation();
      if (el.modelDetailPopover.hidden) {
        showModelDetailPopover();
      } else {
        hideModelDetailPopover();
      }
    });
    // 悬浮也显示
    let _chipHoverTimer = null;
    el.modelInfoChip.addEventListener('mouseenter', () => {
      _chipHoverTimer = setTimeout(showModelDetailPopover, 200);
    });
    el.modelInfoChip.addEventListener('mouseleave', () => {
      if (_chipHoverTimer) clearTimeout(_chipHoverTimer);
      // 延迟关闭，给用户移动到卡片上的时间
      setTimeout(() => {
        if (!el.modelDetailPopover.matches(':hover')) hideModelDetailPopover();
      }, 300);
    });
  }
  // 点击页面其他地方关闭详情卡
  document.addEventListener('click', (e) => {
    if (el.modelDetailPopover && !el.modelDetailPopover.hidden
        && !e.target.closest('.model-switch-wrap')) {
      hideModelDetailPopover();
    }
  });
  el.btnConvManage.onclick = openConvManage;
  // ★ 防御性绑定：任何一个元素缺失都只跳过自身，绝不让 TypeError 中断后续初始化
  //   （否则一处 undefined 就会让 init 抛错，其后所有按钮全部失去事件绑定 → 全站点击失灵）
  if (el.btnExport) el.btnExport.onclick = () => exportConversation('md');
  // 📱 手机远程控制：独立设置页（连接企业微信机器人 / 白名单 / 工具开关），新标签页打开。
  //   独立成页而非塞进设置弹窗，是因为它有自己的状态轮询与二维码等交互，且要能长期挂着。
  if (el.btnWechat) el.btnWechat.onclick = () => window.open('/static/wechat_setup.html', '_blank');
  if (el.btnClearAll) el.btnClearAll.onclick = clearAllConversations;
  el.btnTheme.onclick = toggleTheme;
  el.btnPickDir.onclick = openDirPicker;
  el.projectDir.onchange = () => {
    state.projectDir = el.projectDir.value;
    saveProjectDir(state.projectDir);
    newChat();
  };

  // 会话管理弹窗内 — 事件委托（只绑定一次）
  _setupCmDelegation();

  // 搜索防抖
  el.convManageSearch.addEventListener('input', () => {
    clearTimeout(_cmSearchDebounce);
    _cmSearchDebounce = setTimeout(() => {
      _cmSelected = -1;
      renderConvManageList();
    }, 150);
  });

  // 键盘导航 + Delete 键删除
  el.convManageSearch.addEventListener('keydown', (e) => {
    if (_cmFiltered.length === 0) return;
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      _cmSelected = Math.min(_cmSelected + 1, Math.min(_cmFiltered.length, 100) - 1);
      _updateCmSelection();
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      _cmSelected = Math.max(_cmSelected - 1, 0);
      _updateCmSelection();
    } else if (e.key === 'Enter') {
      e.preventDefault();
      if (_cmSelected >= 0 && _cmSelected < _cmFiltered.length) {
        el.convManageModal.hidden = true;
        loadConversation(_cmFiltered[_cmSelected].id);
      }
    } else if (e.key === 'Delete' || e.key === 'Backspace') {
      // Delete key: delete selected conversation (only if search input is not focused)
      // Actually, we're in search input, so Backspace should do normal editing.
      // Only Delete key triggers deletion
      if (e.key === 'Delete' && _cmSelected >= 0 && _cmSelected < _cmFiltered.length) {
        e.preventDefault();
        _deleteSingle(_cmFiltered[_cmSelected].id);
      }
    } else if (e.key === 'Escape') {
      if (el.convManageSearch.value) {
        el.convManageSearch.value = '';
        _cmSelected = -1;
        renderConvManageList();
      } else {
        el.convManageModal.hidden = true;
      }
    }
  });

  // 批量删除按钮
  document.getElementById('btnBatchDelete').onclick = () => {
    if (_cmBatchIds.size === 0) return;
    const count = _cmBatchIds.size;
    showConfirm('批量删除', '确定删除选中的 ' + count + ' 个对话？此操作不可撤销。', async () => {
      const ids = Array.from(_cmBatchIds);
      try {
        await Promise.all(ids.map(id =>
          fetch('/api/conversations/' + id + '?project_dir=' + encodeURIComponent(state.projectDir), { method: 'DELETE' })
        ));
        allConversations = allConversations.filter(c => !ids.includes(c.id));
        if (ids.includes(state.convId)) newChat();
        else refreshConvList();
        _cmBatchIds.clear();
        renderConvManageList();
        showToast('已批量删除 ' + count + ' 个对话', 'ok');
      } catch (e) {
        // 修复: 添加错误处理
        console.error('批量删除失败:', e);
        showToast('批量删除失败', 'error');
      }
    }, '批量删除');
  };

  // 取消批量选择
  document.getElementById('btnBatchCancel').onclick = () => {
    _cmBatchIds.clear();
    _updateBatchUI();
  };
  document.getElementById('btnClearCurrentProject').onclick = () => {
    showConfirm('清空当前项目', '确定清空当前项目的所有会话？', async () => {
      try {
        await fetch('/api/conversations/clear', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project_dir: state.projectDir }) });
        newChat();
        renderConvManageList();
        showToast('已清空当前项目会话', 'ok');
      } catch (e) {
        // 修复: 添加错误处理
        console.error('清空当前项目会话失败:', e);
        showToast('清空失败', 'error');
      }
    }, '清空');
  };
  document.getElementById('btnClearAllProjects').onclick = () => {
    showConfirm('清空全部', '确定删除【所有项目】的全部会话吗？此操作不可撤销。', async () => {
      try {
        const r = await fetch('/api/conversations/clear_all', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({}) });
        if (r.ok) {
          const d = await r.json();
          newChat();
          renderConvManageList();
          showToast('已清空全部会话，共 ' + (d.deleted || 0) + ' 条', 'ok');
        }
      } catch (e) { showToast('清空失败', 'error'); }
    }, '清空全部');
  };

  // 右侧面板 Tab 切换
  document.querySelectorAll('.rp-tab').forEach(tab => {
    tab.onclick = () => {
      const target = tab.dataset.tab;
      document.querySelectorAll('.rp-tab').forEach(t => t.classList.remove('active'));
      document.querySelectorAll('.rp-panel').forEach(p => p.classList.remove('active'));
      tab.classList.add('active');
      document.getElementById(target + 'Panel').classList.add('active');
    };
  });

  // 终端清空
  if (el.btnTermClear) el.btnTermClear.onclick = clearTerminal;
  // 文件预览关闭 / 保存 / AI 改选区
  if (el.fpClose) el.fpClose.onclick = () => { if (activeTabId) closeTab(activeTabId); else if (el.filePreview) el.filePreview.hidden = true; };
  if (el.fpSave) el.fpSave.onclick = saveCurrentFile;
  if (el.fpAiEdit) el.fpAiEdit.onclick = aiEditSelection;

  // ★ 网页预览面板：iframe 渲染本地 dev server（对标 Cursor 内置浏览器）
  (function setupPreview() {
    const input = document.getElementById('previewUrl');
    const frame = document.getElementById('previewFrame');
    const empty = document.getElementById('previewEmpty');
    const btnGo = document.getElementById('btnPreviewGo');
    const btnReload = document.getElementById('btnPreviewReload');
    const btnFull = document.getElementById('btnPreviewFull');
    const btnOpen = document.getElementById('btnPreviewOpen');
    if (!input || !frame || !btnGo) return;
    const LAST_KEY = 'agentstudio_preview_url';

    // 通道选择：一律走 iframe（浏览器原生渲染，60fps、文字清晰、能滚能填表）
    // 本地地址直接渲染；外站问后端 /api/preview/probe 预检，嵌不进去就提示用「在浏览器打开」。
    // （内置浏览器已移除，不再有推流兜底通道）
    const isLocalUrl = (u) => {
      try {
        let s = (u || '').trim();
        if (!s) return false;
        if (!/^[a-z]+:\/\//i.test(s)) s = 'http://' + s;
        const m = s.match(/^[a-z]+:\/\/([^\/?#:]+)/i);
        if (!m) return false;
        const h = m[1].toLowerCase();
        if (h === 'localhost' || h === '0.0.0.0' || h === '::1' || h === '[::1]' ||
            h === 'host.docker.internal') return true;
        if (/\.(localhost|local|internal)$/.test(h)) return true;
        if (/^127\./.test(h) || /^169\.254\./.test(h)) return true;
        if (/^192\.168\./.test(h) || /^10\./.test(h)) return true;
        const mm = h.match(/^172\.(\d+)\./);
        if (mm && (+mm[1]) >= 16 && (+mm[1]) <= 31) return true;
        return false;
      } catch (e) { return false; }
    };

    const paintFrame = (url) => {
      if (empty) empty.hidden = true;
      frame.hidden = false;
      frame.src = url;
    };

    const load = async (raw) => {
      let url = (raw || input.value || '').trim();
      if (!url) { showToast('请输入预览地址', 'error'); return; }
      if (!/^https?:\/\//i.test(url)) url = 'http://' + url;
      input.value = url;
      try { localStorage.setItem(LAST_KEY, url); } catch (e) { /* ignore */ }

      // 一眼看出是本地地址 → 立刻渲染，不等任何探测
      if (isLocalUrl(url)) { paintFrame(url); return; }

      try {
        const r = await fetch('/api/preview/probe?url=' + encodeURIComponent(url))
          .then((x) => x.json());
        if (!r || !r.ok) { paintFrame(url); return; }
        if (r.local && r.alive === false) {
          showToast('⚠️ 本地服务没响应（' + url + '），确认 dev server 起来了没', 'error');
        }
        // 外站若拒绝被 iframe 嵌入，仍尝试渲染并提示用「在浏览器打开」按钮
        if (r.mode === 'browser') {
          showToast('🖥 该站点可能拒绝在预览中嵌入，可点「在浏览器打开」按钮', 'ok');
        }
        paintFrame(url);
      } catch (e) {
        // 预检失败不拦人：直接按 iframe 渲染（本地场景最常见）
        paintFrame(url);
      }
    };
    btnGo.onclick = () => load();
    if (btnReload) btnReload.onclick = () => { if (frame.src) frame.src = frame.src; else load(); };
    if (btnOpen) btnOpen.onclick = () => {
      const u = frame.src || input.value.trim();
      if (u) window.open(u, '_blank');
    };
    // 全屏：对整个预览面板（含地址栏和按钮）调 Fullscreen API，Esc 或再点一次退出
    if (btnFull) {
      const panel = document.getElementById('previewPanel');
      btnFull.onclick = () => {
        if (!panel) return;
        if (document.fullscreenElement === panel) {
          document.exitFullscreen().catch(() => {});
        } else if (panel.requestFullscreen) {
          panel.requestFullscreen().catch((e) => showToast('浏览器拒绝了全屏请求：' + e.message, 'error'));
        } else {
          showToast('当前浏览器不支持全屏 API', 'error');
        }
      };
      document.addEventListener('fullscreenchange', () => {
        const on = document.fullscreenElement === panel;
        btnFull.textContent = on ? '🗗' : '⛶';
        btnFull.title = on ? '退出全屏（Esc）' : '全屏预览（Esc 退出）';
      });
    }
    input.onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); load(); } };
    // 恢复上次地址（不自动加载，等用户点 ▶，避免 dev server 没开就报错）
    try {
      const last = localStorage.getItem(LAST_KEY);
      if (last) input.value = last;
    } catch (e) { /* ignore */ }
  })();

  // ★ 主区 / 右侧面板拖拽分隔条：按住拖动调宽度，双击恢复默认，宽度持久化
  (function setupResizer() {
    const resizer = document.getElementById('panelResizer');
    const panel = document.getElementById('rightPanel');
    if (!resizer || !panel) return;
    const WIDTH_KEY = 'agentstudio_rp_width';
    const MIN = 220, MAX = Math.min(760, Math.max(360, window.innerWidth - 360));
    let startX = 0, startW = 0, dragging = false;

    const apply = (w) => { panel.style.width = Math.round(w) + 'px'; };

    // 恢复上次宽度
    try {
      const saved = parseInt(localStorage.getItem(WIDTH_KEY), 10);
      if (saved >= MIN && saved <= MAX) apply(saved);
    } catch (e) { /* ignore */ }

    resizer.addEventListener('mousedown', (e) => {
      dragging = true;
      startX = e.clientX;
      startW = panel.getBoundingClientRect().width;
      resizer.classList.add('dragging');
      document.body.classList.add('panel-resizing');
      e.preventDefault();
    });
    document.addEventListener('mousemove', (e) => {
      if (!dragging) return;
      // 面板在右侧：向左拖 = 变宽
      const w = Math.min(MAX, Math.max(MIN, startW + (startX - e.clientX)));
      apply(w);
    });
    document.addEventListener('mouseup', () => {
      if (!dragging) return;
      dragging = false;
      resizer.classList.remove('dragging');
      document.body.classList.remove('panel-resizing');
      try { localStorage.setItem(WIDTH_KEY, String(panel.getBoundingClientRect().width)); } catch (e) { /* ignore */ }
    });
    resizer.addEventListener('dblclick', () => {
      panel.style.width = '';
      try { localStorage.removeItem(WIDTH_KEY); } catch (e) { /* ignore */ }
    });
  })();

  // Diff 面板
  if (el.btnDiffToggle) el.btnDiffToggle.onclick = toggleDiffPanel;
  if (el.btnDiffClose) el.btnDiffClose.onclick = closeDiffPanel;
  // diff 导航和模式切换
  const btnPrev = document.getElementById('btnDiffPrev');
  const btnNext = document.getElementById('btnDiffNext');
  const selMode = document.getElementById('diffMode');
  if (btnPrev) btnPrev.onclick = () => gotoDiffHunk(-1);
  if (btnNext) btnNext.onclick = () => gotoDiffHunk(1);
  if (selMode) selMode.onchange = () => setDiffMode(selMode.value);
  if (el.btnDiffAcceptAll) el.btnDiffAcceptAll.onclick = () => {
    if (!state.convId) return;
    fetch(`/api/diffs/${state.convId}/batch?project_dir=${encodeURIComponent(state.projectDir)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'accept_all' }),
    }).then(r => Promise.all([r.ok, r.json().catch(() => ({}))])).then(([ok, data]) => {
      // 后端返回 500 或 ok:false（如暂存区被占用）时不要假装成功，否则面板卡住关不掉
      if (!ok || (data && data.ok === false)) {
        showToast((data && data.message) || '接受失败，请稍后重试', 'error');
        return;
      }
      const count = (data && data.results) ? data.results.length : 0;
      Object.values(diffPanelState.diffs).forEach(d => { if (d.status === 'pending') d.status = 'accepted'; });
      renderDiffPanel();
      showToast(`已接受全部 ${count} 个文件变更`, 'ok');
      // 没有待审查 diff 时自动关闭面板
      const hasPending = Object.values(diffPanelState.diffs).some(d => d.status === 'pending');
      if (!hasPending) setTimeout(closeDiffPanel, 400);
    }).catch(() => showToast('操作失败', 'error'));
  };
  if (el.btnDiffRejectAll) el.btnDiffRejectAll.onclick = () => {
    if (!state.convId) return;
    fetch(`/api/diffs/${state.convId}/batch?project_dir=${encodeURIComponent(state.projectDir)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'reject_all' }),
    }).then(r => Promise.all([r.ok, r.json().catch(() => ({}))])).then(([ok, data]) => {
      if (!ok || (data && data.ok === false)) {
        showToast((data && data.message) || '拒绝失败，请稍后重试', 'error');
        return;
      }
      const count = (data && data.count) || 0;
      Object.values(diffPanelState.diffs).forEach(d => { if (d.status === 'pending') d.status = 'rejected'; });
      renderDiffPanel();
      showToast(`已拒绝全部 ${count} 个文件变更`, 'ok');
      const hasPending = Object.values(diffPanelState.diffs).some(d => d.status === 'pending');
      if (!hasPending) setTimeout(closeDiffPanel, 400);
    }).catch(() => showToast('操作失败', 'error'));
  };
  // 复制 diff
  const btnDiffCopy = document.getElementById('btnDiffCopy');
  if (btnDiffCopy) btnDiffCopy.onclick = copyDiff;
  const btnDiffCopyFloat = document.getElementById('btnDiffCopyFloat');
  if (btnDiffCopyFloat) btnDiffCopyFloat.onclick = copyDiff;
  // 拖拽调整 diff 面板高度
  initDiffResize();
  // 时间线清空
  if (el.btnTimelineClear) el.btnTimelineClear.onclick = clearTimeline;

  // 文件面板 Tab 切换
  document.querySelectorAll('.file-tab').forEach(tab => {
    tab.onclick = () => {
      const target = tab.dataset.ftab;
      document.querySelectorAll('.file-tab').forEach(t => t.classList.remove('active'));
      document.querySelectorAll('.file-tab-panel').forEach(p => p.classList.remove('active'));
      tab.classList.add('active');
      document.getElementById(target + 'View').classList.add('active');
    };
  });
  // 文件树刷新
  if (el.btnFileRefresh) el.btnFileRefresh.onclick = loadFileTree;

  el.btnSend.onclick = () => {
    const text = el.input.value;
    const imgs = state.images.slice();
    el.input.value = '';
    clearGhost();
    // ★ 流式中的语义变化（2026-09-19）：默认从"排队等它跑完"改为"插话 ——
    //   把这条补充注入正在跑的那一轮，AI 带着它继续回答原问题"。
    //   之所以改默认值：长任务动辄几分钟，用户想纠偏/补料时排队只能干等；
    //   而"等完成再接着问新问题"是低频场景，用 Alt+Enter（或按钮上的 ✍️ 排队）
    //   显式表达更合适。不支持插话的场景仍会明确报错，不会静默丢消息。
    sendMessage(text, imgs, { background: state.backgroundMode });
  };
  el.input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      if ((e.altKey || e.metaKey) && state.streaming) {
        // Alt/Option + Enter：强制排队（等当前任务跑完再发），保住旧行为
        const text = el.input.value;
        const imgs = state.images.slice();
        el.input.value = '';
        clearGhost();
        sendMessage(text, imgs, { background: state.backgroundMode, queue: true });
        return;
      }
      el.btnSend.click();
    }
  });
  // 🚀 后台运行开关：点亮后本次发送转入后台线程，跑完通过通知通道提醒
  if (el.btnBackground) {
    el.btnBackground.onclick = () => {
      state.backgroundMode = !state.backgroundMode;
      el.btnBackground.classList.toggle('toggle-on', state.backgroundMode);
      showToast(state.backgroundMode ? '🚀 后台模式已开启：本次发送将后台运行' : '后台模式已关闭', 'info');
    };
  }
  // 后台任务完成通知通道（独立于 chat SSE，任务跑完时推送）
  connectNotifications();
  // ⌨ Tab 行内补全
  setupTabCompletion();

  el.btnAttach.onclick = () => el.fileInput.click();
  el.fileInput.onchange = (e) => { Array.from(e.target.files || []).forEach(addImageFile); e.target.value = ''; };

  el.btnImgGen.onclick = () => { el.imgGenPanel.hidden = !el.imgGenPanel.hidden; if (!el.imgGenPanel.hidden) el.imgGenPrompt.focus(); };

  // 提示词优化：点击后在输入框里直接优化文字
  el.btnOptimize.onclick = async () => {
    const text = el.input.value.trim();
    if (!text || text.length < 3) {
      el.input.focus();
      showToast('先输入要优化的内容（至少 3 个字）', 'error');
      return;
    }
    el.btnOptimize.classList.add('toggle-on');
    el.btnOptimize.disabled = true;
    el.btnOptimize.textContent = '⏳';
    try {
      const resp = await fetch('/api/optimize-prompt', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast('优化失败：HTTP ' + resp.status, 'error');
      } else if (data.error) {
        showToast('优化失败：' + data.error, 'error');
      } else if (data.optimized && data.optimized !== text) {
        el.input.value = data.optimized;
        el.input.focus();
        // 光标放到末尾
        el.input.setSelectionRange(el.input.value.length, el.input.value.length);
        showToast('已优化（压缩并译为英文，省 token）', 'ok');
      } else {
        showToast('模型没有给出更好的版本，已保留原文', 'error');
      }
    } catch (e) {
      // 不再静默：以前失败什么都不显示，用户以为按钮坏了
      showToast('优化请求失败：' + e, 'error');
    }
    el.btnOptimize.classList.remove('toggle-on');
    el.btnOptimize.disabled = false;
    el.btnOptimize.textContent = '⚡';
  };
  el.btnGenClose.onclick = () => { el.imgGenPanel.hidden = true; };
  el.btnGenGo.onclick = () => {
    const p = el.imgGenPrompt.value.trim();
    if (!p) return;
    const size = el.imgGenSize.value;
    el.imgGenPanel.hidden = true; el.imgGenPrompt.value = '';
    sendMessage(`🎨 生成：${p}`, [], { directImage: true, imagePrompt: p, imageSize: size });
  };

  // ====== 翻译功能 ======

  // 输入框翻译：把输入框内容翻译成中文，浮层显示
  el.btnTranslate.onclick = async () => {
    const text = el.input.value.trim();
    if (!text) { el.input.focus(); return; }
    el.btnTranslate.disabled = true;
    el.btnTranslate.textContent = '⏳';
    el.translatePopup.hidden = false;
    el.translateResult.textContent = '翻译中…';
    try {
      const resp = await fetch('/api/translate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text, target: 'zh' }),
      });
      if (resp.ok) {
        const data = await resp.json();
        el.translateResult.textContent = data.translated || text;
      } else {
        el.translateResult.textContent = '翻译失败';
      }
    } catch (e) {
      el.translateResult.textContent = '翻译失败: ' + e.message;
    }
    el.btnTranslate.disabled = false;
    el.btnTranslate.textContent = '🌐';
  };
  el.btnCloseTranslate.onclick = () => { el.translatePopup.hidden = true; };

  // 独立翻译窗口
  el.btnTranslatePanel.onclick = () => {
    el.translatePanel.hidden = !el.translatePanel.hidden;
    if (!el.translatePanel.hidden) el.trInput.focus();
  };
  el.btnTrClose.onclick = () => { el.translatePanel.hidden = true; };
  el.btnTrClear.onclick = () => { el.trInput.value = ''; el.trOutput.textContent = ''; el.trInput.focus(); };
  el.btnTrSwap.onclick = () => {
    const s = el.trSource.value, t = el.trTarget.value;
    el.trSource.value = t === 'zh' ? 'zh' : (t === 'en' ? 'en' : 'auto');
    el.trTarget.value = s === 'auto' ? 'zh' : s;
  };
  el.btnTrGo.onclick = async () => {
    const text = el.trInput.value.trim();
    if (!text) return;
    const target = el.trTarget.value || 'zh';
    el.btnTrGo.disabled = true;
    el.trOutput.classList.add('loading');
    el.trOutput.textContent = '翻译中…';
    try {
      const resp = await fetch('/api/translate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text, target }),
      });
      if (resp.ok) {
        const data = await resp.json();
        el.trOutput.textContent = data.translated || text;
      } else {
        el.trOutput.textContent = '翻译失败';
      }
    } catch (e) {
      el.trOutput.textContent = '翻译失败: ' + e.message;
    }
    el.btnTrGo.disabled = false;
    el.trOutput.classList.remove('loading');
  };
  // Ctrl+Enter in translate input
  el.trInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); el.btnTrGo.click(); }
  });

  // 粘贴图片
  el.input.addEventListener('paste', (e) => {
    const cd = e.clipboardData;
    if (!cd) return;
    let hasImg = false;
    Array.from(cd.items || []).forEach((it) => {
      if (it.kind === 'file' && it.type.startsWith('image/')) { const f = it.getAsFile(); if (f) { addImageFile(f); hasImg = true; } }
    });
    if (hasImg) e.preventDefault();
  });

  // 拖拽图片
  let dragDepth = 0;
  el.composer.addEventListener('dragenter', (e) => { e.preventDefault(); dragDepth++; el.dropHint.hidden = false; });
  el.composer.addEventListener('dragover', (e) => { e.preventDefault(); });
  el.composer.addEventListener('dragleave', (e) => { dragDepth--; if (dragDepth <= 0) { dragDepth = 0; el.dropHint.hidden = true; } });
  el.composer.addEventListener('drop', (e) => {
    e.preventDefault(); dragDepth = 0; el.dropHint.hidden = true;
    Array.from(e.dataTransfer.files || []).forEach((f) => { if (f.type.startsWith('image/')) addImageFile(f); });
  });

  // 智能滚动
  setupSmartScroll();

  // ? 键显示快捷键浮层
  document.addEventListener('keydown', (e) => {
    if (e.key === '?' && document.activeElement !== el.input && document.activeElement !== el.cmdInput && document.activeElement?.tagName !== 'INPUT' && document.activeElement?.tagName !== 'TEXTAREA') {
      e.preventDefault();
      document.getElementById('shortcutsModal').hidden = false;
    }
  });

  // 新消息指示器点击
  const newMsgInd = document.getElementById('newMsgIndicator');
  if (newMsgInd) {
    newMsgInd.addEventListener('click', () => {
      _userScrolledUp = false;
      newMsgInd.hidden = true;
      scrollBottom();
    });
  }

  // 弹窗关闭（作用域隔离：只关闭指定弹窗）
  document.querySelectorAll('[data-close]').forEach((b) => {
    b.addEventListener('click', () => {
      const id = b.getAttribute('data-close');
      if (id === 'usageModal') closeUsageModal(); else closeModal(id);
    });
  });
  // 点遮罩关闭
  ['settingsModal', 'dirModal', 'usageModal', 'planModal', 'idxModal'].forEach((id) => {
    $('#' + id).addEventListener('click', (e) => { if (e.target.id === id) { if (id === 'usageModal') closeUsageModal(); else closeModal(id); } });
  });
  // ESC 关闭最上层弹窗；权限/计划弹窗按 ESC 视为拒绝，避免 agent 轮次卡死
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (!$('#permModal').hidden) { resolvePermission(false); return; }
      if (!$('#planModal').hidden) { resolvePlan(false); return; }
      ['settingsModal', 'dirModal'].forEach((id) => { if (!$('#' + id).hidden) closeModal(id); });
    }
  });

  // 权限按钮
  $('#btnPermAllow').onclick = () => resolvePermission(true);
  $('#btnPermDeny').onclick = () => resolvePermission(false);

  // 计划审批按钮
  el.btnPlanApprove.onclick = () => resolvePlan(true);
  el.btnPlanReject.onclick = () => resolvePlan(false);

  // Todo 面板关闭
  el.btnTodoClose.onclick = () => { el.todoPanel.hidden = true; };

  // Todo 面板可拖拽移动（通过 header 拖动）
  _setupPanelDrag(el.todoPanel, document.getElementById('todoPanelHeader'));

  // @-mention 自动补全
  setupMentionAutocomplete();
  // 斜杠命令
  setupSlashCommands();
  loadCustomSlashCommands();
  // 自定义命令增删改后刷新补全列表（panels.js 发事件，避免 window 全局耦合）
  document.addEventListener('slash-commands-changed', loadCustomSlashCommands);
  // 命令面板 (Ctrl+P / Ctrl+Shift+P)
  setupCommandPalette();
  // Token 计数器 — 输入时更新
  el.input.addEventListener('input', updateTokenCounter);

  // 文件面板子标签切换（Git 状态已独立成右侧「🔀 Git」工作台）
  document.querySelectorAll('.file-tab[data-ftab]').forEach((tab) => {
    tab.addEventListener('click', () => {
      const target = tab.dataset.ftab;
      document.querySelectorAll('.file-tab[data-ftab]').forEach(t => t.classList.remove('active'));
      tab.classList.add('active');
      document.querySelectorAll('.file-tab-panel').forEach(p => p.classList.remove('active'));
      if (target === 'tree') document.getElementById('fileTreeView').classList.add('active');
      else if (target === 'changes') document.getElementById('fileChangesView').classList.add('active');
    });
  });

  // 目录选择
  $('#btnDirSelect').onclick = () => {
    state.projectDir = dirCurrent;
    el.projectDir.value = dirCurrent;
    saveProjectDir(dirCurrent);
    closeModal('dirModal');
    newChat();
  };

  // 设置保存
  $('#btnSettingsSave').onclick = saveSettings;

  // 停止 / 继续生成 按钮（两种状态切换）
  el.btnAbort.onclick = () => {
    // 如果当前是"继续生成"状态
    if (el.btnAbort.classList.contains('btn-continue')) {
      handleContinue();
      return;
    }
    // 正常停止逻辑
    if (!state.streaming || state.aborting) return;
    state.aborting = true;
    el.btnAbort.innerHTML = '<span class="abort-icon"></span>正在停止…';
    el.btnAbort.disabled = true;
    setStatus('⏹ 正在停止…', 'stopped');
    // 1) 立刻取消网络读取 —— 前端数据流马上停（不等后端）
    if (state.abortCtrl) { try { state.abortCtrl.abort(); } catch (e) {} }
    // 2) 通知后端停止（会话 id 已在 conv_created 事件里提前拿到，新会话也能命中）
    //    带 turn_id：只停本标签发起的这一轮，别的标签在同一会话里的轮次不受影响
    if (state.convId) {
      fetch('/api/chat/abort/' + state.convId, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(state.turnId ? { turn_id: state.turnId } : {})
      }).catch(() => {});
    }
    // 3) 设置超时保护：如果5秒后仍未停止，强制复位按钮状态
    setTimeout(() => {
      if (state.aborting) {
        state.aborting = false;
        state.streaming = false;
        if (state.activeMsg) state.activeMsg._stopped = true;
        el.btnAbort.hidden = false;
        el.btnAbort.disabled = false;
        el.btnAbort.innerHTML = '▶ 继续生成';
        el.btnAbort.classList.add('btn-continue');
        el.btnSend.disabled = false;
        setStatus('⏹ 已停止', 'stopped');
        setTimeout(() => { if (!state.streaming) setStatus(''); }, 2000);
      }
    }, 5000);
  };
}


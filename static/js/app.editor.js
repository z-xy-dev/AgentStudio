'use strict';
function updateFilePanel(files) {
  if (!el.fileList) return;
  const keys = Object.keys(files);
  if (keys.length === 0) {
    el.fileList.innerHTML = '<div class="file-empty">暂无文件操作</div>';
    return;
  }
  const iconMap = { read: '📄', edit: '✏️', exec: '🖥️', search: '🔍' };
  el.fileList.innerHTML = keys.map(k => {
    const f = files[k];
    const icon = iconMap[f.kind] || '📄';
    let badge = '';
    if (f.kind === 'edit' && f.lineDiff) {
      const diffNum = parseInt(f.lineDiff);
      if (diffNum > 0) badge = `<span class="fi-badge fi-add">+${diffNum}</span>`;
      else if (diffNum < 0) badge = `<span class="fi-badge fi-del">${diffNum}</span>`;
      else badge = `<span class="fi-badge fi-same">0</span>`;
    }
    return `<div class="file-item fi-${f.kind || 'read'}" data-path="${escapeHtml(k)}">
      <span class="fi-icon">${icon}</span>
      <div class="fi-info">
        <div class="fi-name">${escapeHtml(f.name || f.path)}</div>
        <div class="fi-path">${escapeHtml(f.dir || '')}</div>
      </div>
      ${badge}
    </div>`;
  }).join('');
  // 绑定点击事件
  el.fileList.querySelectorAll('.file-item').forEach(item => {
    item.onclick = () => {
      const path = item.dataset.path;
      const f = files[path];
      if (f && f.kind === 'read') {
        previewFile(path);
      }
    };
  });
}

// ===================== 内置代码编辑器（CodeMirror 6，可编辑） =====================
function previewFile(path) {
  if (!el.filePreview || !el.fpName || !el.fpEditor) return;
  const res = tabsOpenOrActivate(openTabs, path, state.projectDir);
  openTabs = res.tabs;
  activeTabId = res.activeId;
  const tab = activeTab();
  currentFile = { path: tab.path, projectDir: tab.projectDir };
  el.filePreview.hidden = false;
  renderEditorTabs();
  // 已加载过的标签：直接复用内存里的正文，避免重复请求与丢失未保存改动
  if (!res.isNew && tab.loaded) {
    // 已是当前激活标签：直接确保面板可见即可，避免重挂把未保存的改动冲掉
    if (tab.id === activeTabId) { el.filePreview.hidden = false; renderEditorTabs(); return; }
    fileTruncated = tab.truncated;
    mountEditor(tab.path, tab.content).then(() => applyTabDirty(tab));
    return;
  }
  // 新标签：从后端读取
  el.fpName.textContent = (tab.path.split('/').pop() || tab.path);
  setEditorStatus('加载中…');
  clearDirty();
  if (el.fpSave) { el.fpSave.disabled = false; el.fpSave.classList.remove('dirty'); }
  fetch('/api/file/read?path=' + encodeURIComponent(path) + '&project_dir=' + encodeURIComponent(state.projectDir))
    .then(r => r.json())
    .then(data => {
      const content = data.content != null ? data.content : (data.error || '读取失败');
      tab.content = content;
      tab.loaded = true;
      tab.truncated = (typeof content === 'string') && content.indexOf(CM_TRUNC_SENTINEL) >= 0;
      fileTruncated = tab.truncated;
      mountEditor(tab.path, content).then(() => applyTabDirty(tab));
    })
    .catch(() => {
      tab.content = '读取失败';
      tab.loaded = true;
      mountEditor(tab.path, '读取失败').then(() => applyTabDirty(tab));
    });
}

// 点击文件条目：优先打开 diff 详情；如果 diff 不在内存中则尝试拉取，否则预览文件
function openFileDiff(diffId, path) {
  if (diffId && diffPanelState.diffs[diffId]) {
    diffPanelState.collapsed = false;
    renderDiffPanel();
    showDiffDetail(diffId);
    return;
  }
  if (!state.convId) {
    previewFile(path);
    return;
  }
  fetch(`/api/diffs/${state.convId}?project_dir=${encodeURIComponent(state.projectDir)}`)
    .then(r => r.json())
    .then(data => {
      if (data.diffs && data.diffs.length) {
        data.diffs.forEach(d => addDiff(d));
      }
      const target = diffId
        ? diffPanelState.diffs[diffId]
        : Object.values(diffPanelState.diffs).find(d => normalizePath(d.file_path) === normalizePath(path));
      if (target) {
        diffPanelState.collapsed = false;
        renderDiffPanel();
        showDiffDetail(target.id);
      } else {
        previewFile(path);
      }
    })
    .catch(() => previewFile(path));
}

// ---- 编辑器状态 ----
let currentFile = null;     // { path, projectDir }
let cmView = null;          // CodeMirror EditorView（回退到 textarea 时为 null）
let usingFallback = false;  // 是否回退到 <textarea>
let fileTruncated = false;  // 预览内容被后端截断（>20k）时禁止保存，防丢数据
let paletteFileList = [];   // Cmd+K 文件快速打开用的扁平文件列表

// ---- 编辑器多标签（v24）----
let openTabs = [];          // [{ id, path, projectDir, content, dirty, truncated, loaded }]
let activeTabId = null;     // 当前激活标签的 id
const CM_TRUNC_SENTINEL = '\n... (内容过长已截断)';

// 纯函数：根据路径生成稳定标签 id（每个路径唯一，故可纯函数化、可单测）
function tabIdForPath(path) { return 'tab:' + path; }

// 纯函数：打开或激活一个标签，返回新的 tabs 列表与激活 id（不碰 DOM）。
// 已存在同名路径则只激活；否则追加新标签。
function tabsOpenOrActivate(tabs, path, projectDir) {
  const id = tabIdForPath(path);
  const existing = tabs.find(t => t.id === id);
  if (existing) return { tabs, activeId: id, isNew: false };
  const tabs2 = tabs.concat([{
    id, path, projectDir, content: '', dirty: false, truncated: false, loaded: false,
  }]);
  return { tabs: tabs2, activeId: id, isNew: true };
}

// 纯函数：关闭一个标签，返回新的 tabs 列表与激活 id（不碰 DOM）。
// 关闭的若是当前激活标签，激活位置回退到前一个（没有则第一个，再没有则 null）。
function tabsCloseOne(tabs, activeId, closeId) {
  const idx = tabs.findIndex(t => t.id === closeId);
  if (idx < 0) return { tabs, activeId };
  const tabs2 = tabs.slice();
  tabs2.splice(idx, 1);
  let newActive = activeId;
  if (activeId === closeId) {
    if (tabs2.length === 0) newActive = null;
    else newActive = tabs2[Math.max(0, idx - 1)].id;
  }
  return { tabs: tabs2, activeId: newActive };
}

function activeTab() { return openTabs.find(t => t.id === activeTabId) || null; }

// ---- 编辑器内 Tab 补全（ghost text，v37）----
// 复用聊天输入框的 /api/complete（8 字符下限、0.8s 防抖、序号防过期）。
// 简单可靠优先：ghost 只显示补全的第一行，Tab 也只插入所显示的内容（所见即所得）；
// 回退 textarea 模式不做 ghost；开关与聊天输入框共用 tab_complete.enabled。
let _edGhostTimer = null;
let _edGhostSeq = 0;
let _edGhostKit = null;   // { field, deco, key } 首次 mountEditor 时构建（依赖 CM 模块）

function buildGhostKit(mods) {
  if (_edGhostKit) return _edGhostKit;
  const effect = mods.state.StateEffect.define();
  const field = mods.state.StateField.define({
    create: () => ({ text: '', pos: 0 }),
    update(v, tr) {
      if (tr.docChanged) return { text: '', pos: 0 };   // 一编辑就消失
      for (const e of tr.effects) if (e.is(effect)) return e.value;
      return v;
    },
  });
  const deco = mods.view.EditorView.decorations.from(field, (g) => {
    const first = (g.text || '').split('\n')[0];
    if (!first) return mods.view.Decoration.none;
    return mods.view.Decoration.set([
      mods.view.Decoration.widget({
        side: 1,
        widget: new (class extends mods.view.WidgetType {
          toDOM() {
            const s = document.createElement('span');
            s.className = 'cm-ghost-text';
            s.textContent = first;
            return s;
          }
          ignoreEvent() { return true; }
        })(),
      }, g.pos),
    ]);
  });
  // Tab 接受 / Esc 取消：没有 ghost 时放行给默认行为（缩进、关闭弹层等）
  const key = mods.state.Prec.high(mods.view.keymap.of([
    { key: 'Tab', run: () => acceptEditorGhost() },
    { key: 'Escape', run: () => clearEditorGhost() },
  ]));
  _edGhostKit = { effect, field, deco, key };
  return _edGhostKit;
}

function clearEditorGhost() {
  if (!cmView || !_edGhostKit) return false;
  const g = cmView.state.field(_edGhostKit.field, false);
  if (!g || !g.text) return false;
  cmView.dispatch({ effects: _edGhostKit.effect.of({ text: '', pos: 0 }) });
  return true;
}

function acceptEditorGhost() {
  if (!cmView || !_edGhostKit) return false;
  const g = cmView.state.field(_edGhostKit.field, false);
  if (!g || !g.text) return false;
  const first = g.text.split('\n')[0];
  const pos = g.pos;
  cmView.dispatch({
    changes: { from: pos, insert: first },
    selection: { anchor: pos + first.length },
    effects: _edGhostKit.effect.of({ text: '', pos: 0 }),
  });
  return true;
}

function scheduleEditorGhost() {
  if (!cmView || !state.tabComplete) return;
  _edGhostSeq += 1;                       // 任何界面变动都作废在途请求
  if (_edGhostTimer) clearTimeout(_edGhostTimer);
  clearEditorGhost();                     // 旧 ghost 立刻消失
  _edGhostTimer = setTimeout(fetchEditorGhost, 800);   // 与聊天框一致：停顿 0.8s 才请求
}

function fetchEditorGhost() {
  if (!cmView || !state.tabComplete) return;
  const st = cmView.state;
  const sel = st.selection.main;
  if (!sel.empty) return;                 // 有选区不预测
  const pos = sel.head;
  if (pos < 8) return;                    // 太短不预测，省请求
  const before = st.doc.sliceString(0, pos);
  const docLen = st.doc.length;
  // 光标后文一并带上：后端走 FIM（中段填空），比纯续写准得多——
  // 尤其光标停在函数中间时，纯续写会把后半段代码重复一遍
  const after = docLen > pos ? st.doc.sliceString(pos, Math.min(docLen, pos + 2000)) : '';
  const mySeq = ++_edGhostSeq;
  fetch('/api/complete', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text: before, suffix: after }),
  }).then((r) => r.json()).then((d) => {
    if (mySeq !== _edGhostSeq || !cmView) return;   // 已有更新的输入
    const st2 = cmView.state;
    if (st2.doc.length !== docLen) return;          // 文档变过，丢弃
    if (st2.selection.main.head !== pos) return;    // 光标动过，丢弃
    const c = (d.completion || '').replace(/\r/g, '');
    if (!c || !c.trim()) return;
    if (before.slice(-c.length) === c) return;      // 补全和已输入重复
    cmView.dispatch({ effects: _edGhostKit.effect.of({ text: c, pos }) });
  }).catch(() => { /* 静默失败，绝不打扰输入 */ });
}

// 动态加载 CodeMirror 6（import map 见 index.html；?external 让所有包共享同一个
// @codemirror/state 实例，避免 "multiple instances" 崩溃）。加载失败由 mountEditor 回退到 textarea。
function loadCodeMirror() {
  if (window.__cmMods) return Promise.resolve(window.__cmMods);
  if (window.__cmLoadPromise) return window.__cmLoadPromise;
  window.__cmLoadPromise = Promise.all([
    import('@codemirror/state'),
    import('@codemirror/view'),
    import('@codemirror/commands'),
    import('codemirror'),
    import('@codemirror/lang-javascript'),
    import('@codemirror/lang-python'),
    import('@codemirror/lang-html'),
    import('@codemirror/lang-css'),
    import('@codemirror/lang-json'),
    import('@codemirror/lang-markdown'),
    import('@codemirror/lang-sql'),
    import('@codemirror/lang-cpp'),
    import('@codemirror/theme-one-dark'),
  ]).then(([state, view, commands, cm, js, py, html, css, json, md, sql, cpp, onedark]) => {
    window.__cmMods = { state, view, commands, cm, js, py, html, css, json, md, sql, cpp, onedark };
    return window.__cmMods;
  });
  return window.__cmLoadPromise;
}

// 根据扩展名推断 CodeMirror 语言（纯函数，便于单测）
function langFromExt(filename) {
  const ext = (filename.split('.').pop() || '').toLowerCase();
  const map = {
    js: 'javascript', jsx: 'javascript', mjs: 'javascript', cjs: 'javascript',
    ts: 'typescript', tsx: 'typescript',
    py: 'python', pyw: 'python',
    html: 'html', htm: 'html',
    css: 'css', scss: 'css', less: 'css',
    json: 'json',
    md: 'markdown', markdown: 'markdown',
    sql: 'sql',
    c: 'cpp', h: 'cpp', cc: 'cpp', cpp: 'cpp', cxx: 'cpp', hpp: 'cpp',
  };
  return map[ext] || null;
}

function langExtFor(filename, mods) {
  const key = langFromExt(filename);
  if (!key || !mods) return [];
  try {
    switch (key) {
      case 'javascript': return [mods.js.javascript({ jsx: /\.jsx?$/.test(filename) })];
      case 'typescript': return [mods.js.javascript({ typescript: true })];
      case 'python': return [mods.py.python()];
      case 'html': return [mods.html.html()];
      case 'css': return [mods.css.css()];
      case 'json': return [mods.json.json()];
      case 'markdown': return [mods.md.markdown()];
      case 'sql': return [mods.sql.sql()];
      case 'cpp': return [mods.cpp.cpp()];
      default: return [];
    }
  } catch (_) { return []; }
}

function setEditorContent(text) {
  if (cmView) cmView.dispatch({ changes: { from: 0, to: cmView.state.doc.length, insert: text } });
  else if (usingFallback && el.fpFallback) el.fpFallback.value = text;
}
function getEditorContent() {
  if (cmView) return cmView.state.doc.toString();
  if (usingFallback && el.fpFallback) return el.fpFallback.value;
  return '';
}
function markDirty() {
  if (fileTruncated) return;
  if (el.fpDirty) el.fpDirty.hidden = false;
  if (el.fpSave) el.fpSave.classList.add('dirty');
}
function clearDirty() {
  if (el.fpDirty) el.fpDirty.hidden = true;
  if (el.fpSave) el.fpSave.classList.remove('dirty');
}
function setEditorStatus(text) {
  if (el.fpStatus) el.fpStatus.textContent = text || '';
}

function mountEditor(path, content) {
  fileTruncated = typeof content === 'string' && content.indexOf(CM_TRUNC_SENTINEL) >= 0;
  loadCodeMirror().then(mods => {
    usingFallback = false;
    if (cmView) { try { cmView.destroy(); } catch (_) {} cmView = null; }
    if (el.fpEditor) el.fpEditor.hidden = false;
    if (el.fpFallback) el.fpFallback.hidden = true;
    const lang = langExtFor(path, mods);
    const saveKey = mods.view.keymap.of([{
      key: 'Mod-s', preventDefault: true, run: () => { saveCurrentFile(); return true; },
    }]);
    const updateListener = mods.view.EditorView.updateListener.of((u) => {
      if (u.docChanged) markDirty();
      if (u.docChanged || u.selectionSet) scheduleEditorGhost();
      if (u.selectionSet) {
        // 选区变化时显示/隐藏行内快速操作栏
        const sel = u.state.selection.main;
        if (sel.from !== sel.to) {
          // 延迟一帧确保坐标准确
          requestAnimationFrame(() => showInlineQuickBar());
        } else {
          hideInlineQuickBar();
        }
      }
    });
    const kit = buildGhostKit(mods);   // 编辑器内 Tab 补全（ghost text）
    const state = mods.state.EditorState.create({
      doc: content,
      extensions: [kit.field, kit.deco, kit.key, mods.cm.basicSetup, saveKey,
                   updateListener, mods.onedark.oneDark, ...lang],
    });
    cmView = new mods.cm.EditorView({ state, parent: el.fpEditor });
    clearDirty();
    if (fileTruncated) {
      setEditorStatus('⚠️ 文件过大（已截断预览），保存已禁用以防数据丢失');
      if (el.fpSave) el.fpSave.disabled = true;
    } else {
      setEditorStatus('');
      if (el.fpSave) el.fpSave.disabled = false;
    }
  }).catch(err => {
    console.warn('[AgentStudio] CodeMirror 加载失败，回退到纯文本编辑：', err);
    usingFallback = true;
    if (cmView) { try { cmView.destroy(); } catch (_) {} cmView = null; }
    if (el.fpEditor) el.fpEditor.hidden = true;
    if (el.fpFallback) {
      el.fpFallback.hidden = false;
      el.fpFallback.value = content;
      el.fpFallback.oninput = () => markDirty();
      el.fpFallback.onkeydown = (e) => {
        if ((e.metaKey || e.ctrlKey) && (e.key === 's' || e.key === 'S')) { e.preventDefault(); saveCurrentFile(); }
      };
    }
    clearDirty();
    if (fileTruncated) {
      setEditorStatus('⚠️ 文件过大（已截断预览），保存已禁用以防数据丢失（纯文本模式）');
      if (el.fpSave) el.fpSave.disabled = true;
    } else {
      setEditorStatus('（纯文本模式）');
    }
  });
}

async function saveCurrentFile() {
  if (!currentFile) { showToast('没有打开的文件', 'error'); return; }
  if (fileTruncated) { showToast('文件预览被截断，已禁用保存以防数据丢失', 'error'); return; }
  if (el.fpSave) el.fpSave.disabled = true;
  setEditorStatus('保存中…');
  const content = getEditorContent();
  try {
    const r = await fetch('/api/file/write', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: currentFile.path, content, project_dir: currentFile.projectDir, create: false }),
    });
    const data = await r.json().catch(() => ({}));
    if (r.ok && data.ok !== false) {
      clearDirty();
      const tab = activeTab();
      if (tab) { tab.dirty = false; renderEditorTabs(); }
      setEditorStatus('已保存 ✓ ' + new Date().toLocaleTimeString());
      showToast('已保存 ' + currentFile.path, 'ok');
    } else {
      setEditorStatus('保存失败');
      showToast(data.error || data.message || '保存失败', 'error');
    }
  } catch (e) {
    setEditorStatus('保存失败');
    showToast('保存失败：' + e, 'error');
  } finally {
    if (el.fpSave && !fileTruncated) el.fpSave.disabled = false;
  }
}

// ---- 编辑器选区（供 Cmd+K 行内替换） ----
function getEditorSelection() {
  if (cmView) {
    const s = cmView.state.selection.main;
    return { from: s.from, to: s.to, text: cmView.state.sliceDoc(s.from, s.to) };
  }
  if (usingFallback && el.fpFallback) {
    const ta = el.fpFallback;
    return { from: ta.selectionStart, to: ta.selectionEnd, text: ta.value.slice(ta.selectionStart, ta.selectionEnd) };
  }
  return null;
}
function setEditorSelectionText(text) {
  if (cmView) {
    const s = cmView.state.selection.main;
    cmView.dispatch({ changes: { from: s.from, to: s.to, insert: text } });
    return;
  }
  if (usingFallback && el.fpFallback) {
    const ta = el.fpFallback;
    const a = ta.selectionStart, b = ta.selectionEnd;
    ta.value = ta.value.slice(0, a) + text + ta.value.slice(b);
  }
}
function selectedTextInEditor() {
  const s = getEditorSelection();
  return !!(s && s.from !== s.to);
}
function promptReplaceSelection() {
  const sel = getEditorSelection();
  if (!sel || sel.from === sel.to) { showToast('没有选中内容', 'error'); return; }
  const repl = window.prompt('将选中的 ' + sel.text.length + ' 个字符替换为：', '');
  if (repl === null) return;
  setEditorSelectionText(repl);
  markDirty();
  saveCurrentFile();
}

// ---- 编辑器多标签（v24）：切换 / 关闭 / 渲染标签栏 ----
function applyTabDirty(tab) {
  if (tab && tab.dirty) markDirty(); else clearDirty();
  renderEditorTabs();
}
// 切换到指定标签：先把当前标签的正文/脏标记/截断状态存回对象，再挂载目标标签
function switchTab(id) {
  const cur = activeTab();
  if (cur && cur.id !== id) {
    cur.content = getEditorContent();
    cur.dirty = !!(el.fpDirty && !el.fpDirty.hidden);
    cur.truncated = fileTruncated;
  }
  const tab = openTabs.find(t => t.id === id);
  if (!tab) return;
  activeTabId = id;
  currentFile = { path: tab.path, projectDir: tab.projectDir };
  fileTruncated = tab.truncated;
  if (el.fpName) el.fpName.textContent = (tab.path.split('/').pop() || tab.path);
  if (el.filePreview) el.filePreview.hidden = false;
  mountEditor(tab.path, tab.content).then(() => applyTabDirty(tab));
  renderEditorTabs();
}
// 关闭一个标签；若关的是当前激活标签，激活位置回退到前一个
function closeTab(id) {
  const cur = activeTab();
  if (cur && cur.id === id) {
    cur.content = getEditorContent();
    cur.dirty = !!(el.fpDirty && !el.fpDirty.hidden);
    cur.truncated = fileTruncated;
  }
  const res = tabsCloseOne(openTabs, activeTabId, id);
  openTabs = res.tabs;
  activeTabId = res.activeId;
  renderEditorTabs();
  if (!activeTabId) { closeEditor(); return; }
  const tab = activeTab();
  currentFile = { path: tab.path, projectDir: tab.projectDir };
  fileTruncated = tab.truncated;
  if (el.fpName) el.fpName.textContent = (tab.path.split('/').pop() || tab.path);
  if (el.filePreview) el.filePreview.hidden = false;
  mountEditor(tab.path, tab.content).then(() => applyTabDirty(tab));
}
// 关闭整个编辑器（没有任何标签时）
function closeEditor() {
  if (cmView) { try { cmView.destroy(); } catch (_) {} cmView = null; }
  if (el.filePreview) el.filePreview.hidden = true;
  currentFile = null;
}
// 渲染标签栏 DOM
function renderEditorTabs() {
  if (!el.fpTabs) return;
  if (!openTabs.length) { el.fpTabs.innerHTML = ''; return; }
  el.fpTabs.innerHTML = openTabs.map(t => {
    const active = t.id === activeTabId ? ' active' : '';
    const dirty = t.dirty ? '<span class="tab-dirty" title="未保存">●</span>' : '';
    const name = escapeHtml(t.path.split('/').pop() || t.path);
    return '<div class="fp-tab' + active + '" data-tab-id="' + t.id + '" title="' + escapeHtml(t.path) + '">' +
             '<span class="tab-name">' + name + '</span>' + dirty +
             '<span class="tab-close" data-close-id="' + t.id + '" title="关闭">✕</span>' +
           '</div>';
  }).join('');
  el.fpTabs.querySelectorAll('.fp-tab').forEach(d => {
    d.onclick = (e) => { if (e.target.classList.contains('tab-close')) return; switchTab(d.dataset.tabId); };
  });
  el.fpTabs.querySelectorAll('.tab-close').forEach(c => {
    c.onclick = (e) => { e.stopPropagation(); closeTab(c.dataset.closeId); };
  });
}

// 纯函数：根据文件路径与选中代码片段，构造交给 AI 的修改指令（可单测）
function buildAiEditPrompt(filePath, snippet) {
  return '/fix 对文件 ' + filePath + ' 中选中的这段代码做修改：\n```\n' + snippet + '\n```\n修改要求：（在此说明你想怎么改）';
}
// 把编辑器中的选中代码填入聊天输入框，由 AI 应用 Edit 并生成 diff 卡片（复用既有 agent 链路）
function aiEditSelection() {
  const sel = getEditorSelection();
  if (!sel || sel.from === sel.to) { showToast('没有选中内容', 'error'); return; }
  if (!currentFile) { showToast('没有打开的文件', 'error'); return; }
  const prompt = buildAiEditPrompt(currentFile.path, sel.text);
  if (!el.input) { showToast('找不到输入框', 'error'); return; }
  el.input.value = prompt;
  const len = el.input.value.length;
  el.input.focus();
  try { el.input.setSelectionRange(len, len); } catch (_) {}
  showToast('已将选区填入输入框，写完修改要求后发送即可', 'ok');
}

// ===================== 行内快速操作工具栏 =====================
// 选中代码时在选区上方弹出，提供 解释/优化/修复/测试/改改 等快捷操作
let _iqbHideTimer = null;

function showInlineQuickBar() {
  if (!el.inlineQuickBar || !cmView || !currentFile) return;
  const sel = cmView.state.selection.main;
  if (sel.from === sel.to) { hideInlineQuickBar(); return; }

  // 获取选区的屏幕坐标（取首行位置，显示在上方）
  const coords = cmView.coordsAtPos(sel.from);
  if (!coords) return;

  const editorRect = el.fpEditor.getBoundingClientRect();
  const bar = el.inlineQuickBar;
  bar.hidden = false;

  // 先显示以便测量宽度
  bar.style.visibility = 'hidden';
  const barWidth = bar.offsetWidth;
  const barHeight = bar.offsetHeight;

  // 计算水平位置：选区左对齐，但不能超出编辑器右边界
  let left = coords.left - editorRect.left;
  left = Math.max(4, Math.min(left, editorRect.width - barWidth - 4));

  // 垂直位置：选区上方，如果上方空间不够则显示在下方
  let top = coords.top - editorRect.top - barHeight - 6;
  if (top < 4) {
    top = coords.bottom - editorRect.top + 6;
  }

  bar.style.left = left + 'px';
  bar.style.top = top + 'px';
  bar.style.visibility = 'visible';

  if (_iqbHideTimer) { clearTimeout(_iqbHideTimer); _iqbHideTimer = null; }
}

function hideInlineQuickBar() {
  if (!el.inlineQuickBar) return;
  if (_iqbHideTimer) { clearTimeout(_iqbHideTimer); _iqbHideTimer = null; }
  el.inlineQuickBar.hidden = true;
}

// 构建各种快速操作的 prompt
function buildQuickActionPrompt(action, filePath, code, lang) {
  const langLabel = lang || '代码';
  const fence = '```';
  switch (action) {
    case 'explain':
      return `请详细解释下面这段${langLabel}的作用、逻辑和关键实现：\n\n**文件**：${filePath}\n${fence}\n${code}\n${fence}\n\n请用通俗的语言解释，包括：\n1. 这段代码整体在做什么\n2. 核心逻辑/算法是什么\n3. 有哪些需要注意的细节或边界情况`;
    case 'optimize':
      return `请优化下面这段${langLabel}，使其性能更好、代码更简洁、更易维护：\n\n**文件**：${filePath}\n${fence}\n${code}\n${fence}\n\n请给出优化后的完整代码，并说明每处优化的原因。如果有多种优化方案，对比说明。`;
    case 'fix':
      return `请检查下面这段${langLabel}是否有 bug、潜在问题或可以改进的地方：\n\n**文件**：${filePath}\n${fence}\n${code}\n${fence}\n\n请逐一列出发现的问题，并给出修复后的完整代码。`;
    case 'test':
      return `请为下面这段${langLabel}生成全面的单元测试用例：\n\n**文件**：${filePath}\n${fence}\n${code}\n${fence}\n\n请给出完整的测试代码，覆盖正常情况、边界情况和异常情况。`;
    case 'edit':
      return buildAiEditPrompt(filePath, code);
    default:
      return code;
  }
}

// 执行行内快速操作
async function runInlineQuickAction(action) {
  const sel = getEditorSelection();
  if (!sel || sel.from === sel.to) { showToast('没有选中内容', 'error'); return; }
  if (!currentFile) { showToast('没有打开的文件', 'error'); return; }

  const lang = langFromExt(currentFile.path);
  const prompt = buildQuickActionPrompt(action, currentFile.path, sel.text, lang);

  hideInlineQuickBar();

  if (action === 'edit') {
    // 「改改」按钮：填入输入框，让用户补充修改要求
    if (!el.input) { showToast('找不到输入框', 'error'); return; }
    el.input.value = prompt;
    const len = el.input.value.length;
    el.input.focus();
    try { el.input.setSelectionRange(len, len); } catch (_) {}
    showToast('已填入输入框，补充修改要求后发送即可', 'ok');
    return;
  }

  // 其他操作：直接发送
  await sendMessage(prompt, null, { quick_action: action });
}

// 初始化行内快速操作栏
function initInlineQuickBar() {
  if (!el.inlineQuickBar) return;

  // 按钮点击
  el.inlineQuickBar.querySelectorAll('.iqb-btn').forEach(btn => {
    btn.addEventListener('mousedown', (e) => {
      // mousedown 时阻止编辑器失焦
      e.preventDefault();
      e.stopPropagation();
    });
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      const action = btn.getAttribute('data-action');
      if (action) runInlineQuickAction(action);
    });
  });

  // 鼠标离开工具栏后延迟隐藏（给点击留时间）
  el.inlineQuickBar.addEventListener('mouseenter', () => {
    if (_iqbHideTimer) { clearTimeout(_iqbHideTimer); _iqbHideTimer = null; }
  });
  el.inlineQuickBar.addEventListener('mouseleave', () => {
    _iqbHideTimer = setTimeout(() => hideInlineQuickBar(), 300);
  });

  // 点击编辑器外部隐藏
  document.addEventListener('mousedown', (e) => {
    if (!el.inlineQuickBar || el.inlineQuickBar.hidden) return;
    if (!el.inlineQuickBar.contains(e.target) && !el.fpEditor.contains(e.target)) {
      hideInlineQuickBar();
    }
  });
}

// ---- Cmd+K 文件快速打开：把文件树扁平化为路径列表 ----

'use strict';
function flattenTree(nodes) {
  const out = [];
  (nodes || []).forEach(n => {
    out.push(n);
    if (n.children && n.children.length) out.push(...flattenTree(n.children));
  });
  return out;
}
function ensurePaletteFiles() {
  if (paletteFileList.length) return Promise.resolve(paletteFileList);
  return fetch('/api/fs/tree?project_dir=' + encodeURIComponent(state.projectDir) + '&depth=8')
    .then(r => r.json())
    .then(data => {
      paletteFileList = flattenTree(data.tree || []).filter(n => !n.dir).map(n => n.path);
      return paletteFileList;
    })
    .catch(() => { paletteFileList = []; return []; });
}

// ===================== Diff 预览面板 =====================
let diffPanelState = {
  diffs: {},         // {diff_id: meta}
  selectedId: null,
  collapsed: false,
};

function addDiff(diffMeta) {
  if (!diffMeta || !diffMeta.id) return;
  diffPanelState.diffs[diffMeta.id] = diffMeta;
  // 收到新 diff 时自动展开面板（之前可能被折叠）
  diffPanelState.collapsed = false;
  renderDiffPanel();
}

function renderDiffPanel() {
  if (!el.diffPanel) return;
  const ids = Object.keys(diffPanelState.diffs);
  if (ids.length === 0) {
    el.diffPanel.hidden = true;
    const floatCopy = document.getElementById('btnDiffCopyFloat');
    if (floatCopy) floatCopy.hidden = true;
    return;
  }
  el.diffPanel.hidden = false;
  // 计算统计
  let totalAdd = 0, totalDel = 0;
  let pendingCount = 0;
  ids.forEach(id => {
    const s = diffPanelState.diffs[id].stats || {};
    totalAdd += s.additions || 0;
    totalDel += s.deletions || 0;
    if (diffPanelState.diffs[id].status === 'pending') pendingCount++;
  });
  const pendingBadge = pendingCount > 0 ? `<span class="diff-pending-count">${pendingCount} 待审查</span>` : '';
  el.diffPanelCount.innerHTML = `${pendingBadge} <span class="diff-count-add">+${totalAdd}</span> <span class="diff-count-del">-${totalDel}</span>`;

  // 文件列表
  const html = ids.map(id => {
    const d = diffPanelState.diffs[id];
    const stats = d.stats || {};
    const name = d.file_path || d.label || 'file';
    const shortName = name.split(/[\\/]/).pop();
    const dirPath = name.substring(0, name.length - shortName.length).replace(/[\\/]$/, '');
    const active = id === diffPanelState.selectedId ? 'active' : '';
    const statusClass = d.status || 'accepted';
    const icon = getFileIcon(shortName);
    return `<div class="df-item ${active} status-${statusClass}" data-id="${id}">
      <div class="df-item-leftbar"></div>
      <div class="df-icon">${icon}</div>
      <div class="df-main">
        <div class="df-name-row">
          <span class="df-name" title="${escapeHtml(name)}">${escapeHtml(shortName)}</span>
          <span class="df-status ${statusClass}">${statusClass === 'pending' ? '待确认' : statusClass === 'accepted' ? '已接受' : '已拒绝'}</span>
        </div>
        ${dirPath ? `<div class="df-path" title="${escapeHtml(dirPath)}">${escapeHtml(dirPath.length > 25 ? '…' + dirPath.slice(-25) : dirPath)}</div>` : ''}
        <div class="df-stats-row">
          <span class="df-add">+${stats.additions || 0}</span>
          <span class="df-del">-${stats.deletions || 0}</span>
          <div class="df-bar"><div class="df-bar-add" style="width:${(stats.additions || 0) + (stats.deletions || 0) > 0 ? ((stats.additions || 0) / ((stats.additions || 0) + (stats.deletions || 0)) * 100) : 0}%"></div><div class="df-bar-del" style="width:${(stats.additions || 0) + (stats.deletions || 0) > 0 ? ((stats.deletions || 0) / ((stats.additions || 0) + (stats.deletions || 0)) * 100) : 0}%"></div></div>
        </div>
      </div>
      <div class="df-quick-actions">
        <button class="df-btn df-btn-accept" data-action="accept" title="接受此文件变更">✓ 接受</button>
        <button class="df-btn df-btn-reject" data-action="reject" title="拒绝此文件变更">✕ 拒绝</button>
      </div>
    </div>`;
  }).join('');
  el.diffFileList.innerHTML = html;

  // 绑定点击（文件主体）
  el.diffFileList.querySelectorAll('.df-item').forEach(item => {
    item.querySelector('.df-main').onclick = () => showDiffDetail(item.dataset.id);
  });
  // 绑定快速操作按钮
  el.diffFileList.querySelectorAll('.df-btn-accept').forEach(btn => {
    btn.onclick = (e) => {
      e.stopPropagation();
      const id = btn.closest('.df-item').dataset.id;
      acceptDiff(id);
    };
  });
  el.diffFileList.querySelectorAll('.df-btn-reject').forEach(btn => {
    btn.onclick = (e) => {
      e.stopPropagation();
      const id = btn.closest('.df-item').dataset.id;
      rejectDiff(id);
    };
  });

  // 收起状态
  if (diffPanelState.collapsed) {
    el.diffPanel.classList.add('collapsed');
    if (el.btnDiffToggle) el.btnDiffToggle.innerHTML = '▲';
  } else {
    el.diffPanel.classList.remove('collapsed');
    if (el.btnDiffToggle) el.btnDiffToggle.innerHTML = '▼';
  }

  // 如果没有选中的文件且有 diff，显示空状态
  const viewer = document.getElementById('diffViewer');
  const empty = document.getElementById('diffEmpty');
  if (!diffPanelState.selectedId && ids.length > 0) {
    if (viewer) viewer.hidden = true;
    if (empty) empty.hidden = false;
  }
}

function getFileIcon(filename) {
  const ext = filename.split('.').pop().toLowerCase();
  const iconMap = {
    'js': '📜', 'ts': '📘', 'jsx': '⚛️', 'tsx': '⚛️',
    'py': '🐍', 'html': '🌐', 'css': '🎨', 'scss': '🎨', 'less': '🎨',
    'json': '📋', 'md': '📝', 'txt': '📄', 'yml': '⚙️', 'yaml': '⚙️',
    'sh': '💻', 'bat': '💻', 'cmd': '💻', 'ps1': '💻',
    'vue': '💚', 'svelte': '🔥', 'go': '🐹', 'rs': '🦀',
    'java': '☕', 'c': 'C', 'cpp': 'C++', 'h': 'H',
    'gitignore': '🚫', 'env': '🔐',
  };
  return iconMap[ext] || iconMap[filename.toLowerCase()] || '📄';
}

function showDiffDetail(diffId) {
  diffPanelState.selectedId = diffId;
  _currentDiffId = diffId;
  const d = diffPanelState.diffs[diffId];
  if (!d) return;

  // 更新高亮
  el.diffFileList.querySelectorAll('.df-item').forEach(item => {
    item.classList.toggle('active', item.dataset.id === diffId);
  });

  // 显示查看器，隐藏空状态
  const viewer = document.getElementById('diffViewer');
  const empty = document.getElementById('diffEmpty');
  const floatCopy = document.getElementById('btnDiffCopyFloat');
  if (viewer) viewer.hidden = false;
  if (empty) empty.hidden = true;
  if (floatCopy) floatCopy.hidden = false;
  // 显示文件名+路径（面包屑风格）
  const filePath = d.file_path || '';
  const nameParts = filePath.split(/[\\/]/);
  const fileName = nameParts.pop();
  const dirPath = nameParts.join(' / ');
  el.diffViewerName.innerHTML = dirPath
    ? `<span class="diff-path-dir">${escapeHtml(dirPath)} / </span><span class="diff-path-file">${escapeHtml(fileName)}</span>`
    : `<span class="diff-path-file">${escapeHtml(fileName)}</span>`;
  const stats = d.stats || {};
  el.diffViewerStats.textContent = `+${stats.additions || 0} -${stats.deletions || 0}`;

  // 先加载 hunk 状态，再加载 diff 内容
  // 重置 hunk 状态
  diffHunkStatuses = [];
  const unifiedContent = document.getElementById('diffUnifiedContent');
  if (unifiedContent) unifiedContent.textContent = '加载中…';
  loadHunkStatuses(diffId).then(() => {
    return fetch(`/api/diffs/${state.convId}/${diffId}?project_dir=${encodeURIComponent(state.projectDir)}`);
  }).then(r => r.json()).then(data => {
    if (data.diff_text) {
      currentDiffText = data.diff_text;
      renderDiffText(data.diff_text);
    } else {
      if (unifiedContent) unifiedContent.textContent = data.error || '无 diff 内容';
    }
  }).catch(() => {
    if (unifiedContent) unifiedContent.textContent = '加载失败';
  });
}

// diff 视图模式 & diff 块索引（用于上一处/下一处导航）
let diffViewMode = 'split';
let diffHunks = [];
let diffCurrentHunk = -1;
let diffHunkStatuses = [];  // 每个 hunk 的状态：pending/accepted/rejected
let _currentDiffId = null;  // 当前查看的 diff ID

function renderDiffText(text) {
  // 统一模式
  const lines = text.split('\n');
  const html = lines.map(line => {
    let cls = '';
    if (line.startsWith('+') && !line.startsWith('+++')) cls = 'diff-line-add';
    else if (line.startsWith('-') && !line.startsWith('---')) cls = 'diff-line-del';
    else if (line.startsWith('@@') || line.startsWith('+++') || line.startsWith('---')) cls = 'diff-line-hdr';
    return `<span class="${cls}">${escapeHtml(line)}</span>`;
  }).join('\n');
  document.getElementById('diffUnifiedContent').innerHTML = html;

  // 并排模式
  renderSplitDiff(text);

  // 切换显示
  if (diffViewMode === 'split') {
    document.getElementById('diffSplitView').hidden = false;
    document.getElementById('diffUnifiedView').hidden = true;
  } else {
    document.getElementById('diffSplitView').hidden = true;
    document.getElementById('diffUnifiedView').hidden = false;
  }
}

function renderSplitDiff(text) {
  const lines = text.split('\n');
  const leftLines = [];
  const rightLines = [];
  diffHunks = [];
  let leftLineNo = 0;
  let rightLineNo = 0;
  let inHunk = false;
  let hunkIdx = -1;

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (line.startsWith('@@')) {
      hunkIdx++;
      const m = line.match(/@@ -(\d+),?(\d*) \+(\d+),?(\d*) @@/);
      if (m) {
        leftLineNo = parseInt(m[1]) - 1;
        rightLineNo = parseInt(m[3]) - 1;
      }
      leftLines.push({ type: 'hunk', no: '', content: line, hunkIndex: hunkIdx });
      rightLines.push({ type: 'hunk', no: '', content: line, hunkIndex: hunkIdx });
      inHunk = false;
      continue;
    }
    if (line.startsWith('---') || line.startsWith('+++')) {
      leftLines.push({ type: 'hdr', no: '', content: line, hunkIndex: -1 });
      rightLines.push({ type: 'hdr', no: '', content: line, hunkIndex: -1 });
      continue;
    }
    if (line.startsWith('-')) {
      leftLineNo++;
      leftLines.push({ type: 'del', no: leftLineNo, content: line.substring(1), hunkIndex: hunkIdx });
      if (!inHunk) { diffHunks.push({ leftIdx: leftLines.length - 1, rightIdx: rightLines.length, hunkIndex: hunkIdx }); inHunk = true; }
    } else if (line.startsWith('+')) {
      rightLineNo++;
      rightLines.push({ type: 'add', no: rightLineNo, content: line.substring(1), hunkIndex: hunkIdx });
      if (!inHunk) { diffHunks.push({ leftIdx: leftLines.length, rightIdx: rightLines.length - 1, hunkIndex: hunkIdx }); inHunk = true; }
    } else {
      leftLineNo++;
      rightLineNo++;
      leftLines.push({ type: 'ctx', no: leftLineNo, content: line.substring(1) || line, hunkIndex: hunkIdx });
      rightLines.push({ type: 'ctx', no: rightLineNo, content: line.substring(1) || line, hunkIndex: hunkIdx });
      inHunk = false;
    }
  }

  // 行内字符级差异：找到相邻的 del/add 行对，计算字符级 diff
  // 简单策略：从上到下扫描，如果左边一个 del 紧接着右边一个 add（或反之），尝试匹配
  applyWordDiff(leftLines, rightLines);

  const leftHtml = leftLines.map(l => {
    const cls = l.type === 'del' ? 'diff-line-del'
      : l.type === 'add' ? 'diff-line-add'
      : l.type === 'hunk' ? 'diff-line-hunk'
      : l.type === 'hdr' ? 'diff-line-hdr' : '';
    const content = l.wordHtml || escapeHtml(l.content);
    return `<div class="diff-line ${cls}">
      <span class="diff-lineno">${l.no || ''}</span>
      <span class="diff-line-content">${content}</span>
    </div>`;
  }).join('');

  const rightHtml = rightLines.map((l, lineIdx) => {
    const cls = l.type === 'del' ? 'diff-line-del'
      : l.type === 'add' ? 'diff-line-add'
      : l.type === 'hunk' ? 'diff-line-hunk'
      : l.type === 'hdr' ? 'diff-line-hdr' : '';
    const content = l.wordHtml || escapeHtml(l.content);

    // Hunk 头：渲染操作按钮或状态标记
    let actionsHtml = '';
    if (l.type === 'hunk' && typeof l.hunkIndex === 'number' && l.hunkIndex >= 0) {
      const status = diffHunkStatuses[l.hunkIndex] || 'pending';
      const hunkInfo = diffHunks.find(h => h.hunkIndex === l.hunkIndex);
      const adds = hunkInfo ? 0 : 0; // 统计信息从后端获取
      if (status === 'accepted') {
        actionsHtml = `<span class="hunk-status-badge hunk-status-accepted">✓ 已接受</span>`;
      } else if (status === 'rejected') {
        actionsHtml = `<span class="hunk-status-badge hunk-status-rejected">✕ 已拒绝</span>`;
      } else {
        actionsHtml = `
          <div class="hunk-actions">
            <button class="hunk-btn hunk-accept" data-hunk-index="${l.hunkIndex}" data-action="accept" title="接受此块改动">✓ 接受</button>
            <button class="hunk-btn hunk-reject" data-hunk-index="${l.hunkIndex}" data-action="reject" title="拒绝此块改动（回滚）">✕ 拒绝</button>
          </div>`;
      }
    }

    // 已拒绝的 hunk 加上淡化 class
    let hunkRejectedClass = '';
    if (typeof l.hunkIndex === 'number' && l.hunkIndex >= 0 && diffHunkStatuses[l.hunkIndex] === 'rejected') {
      hunkRejectedClass = ' diff-hunk-rejected';
    }

    return `<div class="diff-line ${cls}${hunkRejectedClass}" data-hunk-index="${l.hunkIndex ?? -1}">
      <span class="diff-lineno">${l.no || ''}</span>
      <span class="diff-line-content">${content}</span>
      ${actionsHtml}
    </div>`;
  }).join('');

  document.getElementById('diffLeftContent').innerHTML = leftHtml;
  document.getElementById('diffRightContent').innerHTML = rightHtml;
  diffCurrentHunk = -1;

  // 绑定 hunk 操作按钮
  bindHunkActionButtons();

  // 同步滚动
  const leftBody = document.querySelector('.diff-col-left .diff-col-body');
  const rightBody = document.querySelector('.diff-col-right .diff-col-body');
  let syncing = false;
  if (leftBody && rightBody) {
    leftBody.onscroll = () => {
      if (syncing) return;
      syncing = true;
      rightBody.scrollTop = leftBody.scrollTop;
      rightBody.scrollLeft = leftBody.scrollLeft;
      requestAnimationFrame(() => { syncing = false; });
    };
    rightBody.onscroll = () => {
      if (syncing) return;
      syncing = true;
      leftBody.scrollTop = rightBody.scrollTop;
      leftBody.scrollLeft = rightBody.scrollLeft;
      requestAnimationFrame(() => { syncing = false; });
    };
  }
}

// ===================== Hunk 级操作（逐块接受/拒绝） =====================

// 加载 diff 的 hunk 状态
async function loadHunkStatuses(diffId) {
  if (!state.convId || !diffId) return;
  try {
    const r = await fetch(`/api/diffs/${state.convId}/${diffId}/hunks?project_dir=${encodeURIComponent(state.projectDir)}`);
    const data = await r.json();
    if (data.ok && data.hunks) {
      diffHunkStatuses = data.hunks.map(h => h.status);
    } else {
      diffHunkStatuses = [];
    }
  } catch (e) {
    diffHunkStatuses = [];
  }
}

// 绑定 hunk 操作按钮点击事件
function bindHunkActionButtons() {
  const rightContent = document.getElementById('diffRightContent');
  if (!rightContent) return;

  rightContent.querySelectorAll('.hunk-btn').forEach(btn => {
    btn.onclick = async (e) => {
      e.stopPropagation();
      e.preventDefault();
      const hunkIndex = parseInt(btn.getAttribute('data-hunk-index'));
      const action = btn.getAttribute('data-action');
      if (isNaN(hunkIndex) || !action || !_currentDiffId) return;

      if (action === 'accept') {
        await acceptSingleHunk(hunkIndex);
      } else if (action === 'reject') {
        await rejectSingleHunk(hunkIndex);
      }
    };
  });
}

// 接受单个 hunk
async function acceptSingleHunk(hunkIndex) {
  if (!_currentDiffId || !state.convId) return;
  try {
    const r = await fetch(`/api/diffs/${state.convId}/${_currentDiffId}/hunks/${hunkIndex}/accept?project_dir=${encodeURIComponent(state.projectDir)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_dir: state.projectDir })
    });
    const data = await r.json();
    if (data.ok) {
      showToast(data.message || '已接受此 hunk', 'ok');
      // 更新本地状态
      diffHunkStatuses[hunkIndex] = 'accepted';
      // 更新 diff 元数据（stats 等可能变了）
      if (data.meta && diffPanelState.diffs[_currentDiffId]) {
        diffPanelState.diffs[_currentDiffId].status = data.meta.status || diffPanelState.diffs[_currentDiffId].status;
        diffPanelState.diffs[_currentDiffId].stats = data.meta.stats || diffPanelState.diffs[_currentDiffId].stats;
      }
      renderDiffPanel();
      // 重新渲染 diff 视图（刷新按钮状态）
      refreshDiffView();
    } else {
      showToast(data.message || '操作失败', 'error');
    }
  } catch (e) {
    showToast('网络错误', 'error');
  }
}

// 拒绝单个 hunk
async function rejectSingleHunk(hunkIndex) {
  if (!_currentDiffId || !state.convId) return;
  if (!confirm('确定要拒绝这一块改动吗？对应的代码变更会被回滚。')) return;
  try {
    const r = await fetch(`/api/diffs/${state.convId}/${_currentDiffId}/hunks/${hunkIndex}/reject?project_dir=${encodeURIComponent(state.projectDir)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_dir: state.projectDir })
    });
    const data = await r.json();
    if (data.ok) {
      showToast(data.message || '已拒绝此 hunk', 'ok');
      // 更新本地状态
      diffHunkStatuses[hunkIndex] = 'rejected';
      // 更新 diff 元数据
      if (data.meta && diffPanelState.diffs[_currentDiffId]) {
        diffPanelState.diffs[_currentDiffId].status = data.meta.status || diffPanelState.diffs[_currentDiffId].status;
        diffPanelState.diffs[_currentDiffId].stats = data.meta.stats || diffPanelState.diffs[_currentDiffId].stats;
      }
      renderDiffPanel();
      // 重新加载 diff 内容（因为文件被修改了，diff 也变了）
      refreshDiffView();
    } else {
      showToast(data.message || '操作失败', 'error');
    }
  } catch (e) {
    showToast('网络错误', 'error');
  }
}

// 刷新 diff 视图（重新拉取 diff 文本并渲染）
async function refreshDiffView() {
  if (!_currentDiffId || !state.convId) return;
  try {
    const r = await fetch(`/api/diffs/${state.convId}/${_currentDiffId}?project_dir=${encodeURIComponent(state.projectDir)}`);
    const data = await r.json();
    if (data.diff_text) {
      currentDiffText = data.diff_text;
      // 重新加载 hunk 状态（可能变了）
      await loadHunkStatuses(_currentDiffId);
      renderDiffText(data.diff_text);
    }
  } catch (e) {
    console.error('刷新 diff 失败', e);
  }
}

// 行内字符级 diff（基于 LCS 的简化版本）
function applyWordDiff(leftLines, rightLines) {
  // 收集所有 del 和 add 行的索引
  const delIdxs = leftLines.map((l, i) => l.type === 'del' ? i : -1).filter(i => i >= 0);
  const addIdxs = rightLines.map((l, i) => l.type === 'add' ? i : -1).filter(i => i >= 0);

  // 按顺序一一配对（如果数量不等，多出的不配对）
  const pairs = Math.min(delIdxs.length, addIdxs.length);
  for (let p = 0; p < pairs; p++) {
    const li = delIdxs[p];
    const ri = addIdxs[p];
    const oldStr = leftLines[li].content;
    const newStr = rightLines[ri].content;

    // 只有当两行有一定相似度时才做词级 diff
    if (oldStr.length > 0 && newStr.length > 0) {
      const { oldHtml, newHtml } = charDiff(oldStr, newStr);
      leftLines[li].wordHtml = oldHtml;
      rightLines[ri].wordHtml = newHtml;
    }
  }
}

// 基于字符的 LCS diff，返回带高亮的 HTML
function charDiff(oldStr, newStr) {
  const a = oldStr;
  const b = newStr;
  const m = a.length;
  const n = b.length;

  // 太短或太长不做
  if (m === 0 || n === 0) {
    return { oldHtml: escapeHtml(oldStr), newHtml: escapeHtml(newStr) };
  }

  // LCS DP 表（只在合理长度内计算，避免大文件卡顿）
  if (m > 500 || n > 500) {
    return { oldHtml: escapeHtml(oldStr), newHtml: escapeHtml(newStr) };
  }

  // 构建 LCS 表
  const dp = [];
  for (let i = 0; i <= m; i++) {
    dp[i] = new Array(n + 1).fill(0);
  }
  for (let i = 1; i <= m; i++) {
    for (let j = 1; j <= n; j++) {
      if (a[i-1] === b[j-1]) {
        dp[i][j] = dp[i-1][j-1] + 1;
      } else {
        dp[i][j] = Math.max(dp[i-1][j], dp[i][j-1]);
      }
    }
  }

  // 回溯生成 diff
  const oldOps = []; // [{type: 'same'|'del', char}]
  const newOps = []; // [{type: 'same'|'add', char}]
  let i = m, j = n;
  while (i > 0 && j > 0) {
    if (a[i-1] === b[j-1]) {
      oldOps.unshift({ type: 'same', char: a[i-1] });
      newOps.unshift({ type: 'same', char: b[j-1] });
      i--; j--;
    } else if (dp[i-1][j] >= dp[i][j-1]) {
      oldOps.unshift({ type: 'del', char: a[i-1] });
      i--;
    } else {
      newOps.unshift({ type: 'add', char: b[j-1] });
      j--;
    }
  }
  while (i > 0) { oldOps.unshift({ type: 'del', char: a[i-1] }); i--; }
  while (j > 0) { newOps.unshift({ type: 'add', char: b[j-1] }); j--; }

  // 合并连续相同类型，生成 HTML
  function opsToHtml(ops, diffType) {
    let html = '';
    let currentType = null;
    let currentBuf = '';
    for (const op of ops) {
      if (op.type !== currentType) {
        if (currentType) {
          if (currentType === 'same') html += escapeHtml(currentBuf);
          else if (currentType === diffType) html += `<span class="diff-word-${diffType === 'del' ? 'del' : 'add'}">${escapeHtml(currentBuf)}</span>`;
          else html += escapeHtml(currentBuf);
        }
        currentType = op.type;
        currentBuf = op.char;
      } else {
        currentBuf += op.char;
      }
    }
    if (currentType) {
      if (currentType === 'same') html += escapeHtml(currentBuf);
      else if (currentType === diffType) html += `<span class="diff-word-${diffType === 'del' ? 'del' : 'add'}">${escapeHtml(currentBuf)}</span>`;
      else html += escapeHtml(currentBuf);
    }
    return html;
  }

  return {
    oldHtml: opsToHtml(oldOps, 'del'),
    newHtml: opsToHtml(newOps, 'add'),
  };
}

function gotoDiffHunk(dir) {
  if (diffHunks.length === 0) return;
  if (dir > 0) {
    diffCurrentHunk = (diffCurrentHunk + 1) % diffHunks.length;
  } else {
    diffCurrentHunk = diffCurrentHunk <= 0 ? diffHunks.length - 1 : diffCurrentHunk - 1;
  }
  const hunk = diffHunks[diffCurrentHunk];
  const leftEl = document.querySelector('#diffLeftContent .diff-line:nth-child(' + (hunk.leftIdx + 1) + ')');
  const rightEl = document.querySelector('#diffRightContent .diff-line:nth-child(' + (hunk.rightIdx + 1) + ')');
  if (leftEl) leftEl.scrollIntoView({ block: 'center' });
  if (rightEl) rightEl.scrollIntoView({ block: 'center' });
  // 高亮当前块（简单闪烁）
  [leftEl, rightEl].forEach(el => {
    if (!el) return;
    el.style.boxShadow = '0 0 0 2px var(--primary)';
    setTimeout(() => { el.style.boxShadow = ''; }, 800);
  });
}

function setDiffMode(mode) {
  diffViewMode = mode;
  const split = document.getElementById('diffSplitView');
  const unified = document.getElementById('diffUnifiedView');
  if (mode === 'split') {
    split.hidden = false;
    unified.hidden = true;
  } else {
    split.hidden = true;
    unified.hidden = false;
  }
}

// 复制当前 diff 内容
let currentDiffText = '';
function copyDiff() {
  if (!currentDiffText) return;
  navigator.clipboard.writeText(currentDiffText).then(() => {
    const btn = document.getElementById('btnDiffCopy');
    if (btn) {
      btn.classList.add('copied');
      btn.textContent = '✓';
      btn.title = '已复制';
      setTimeout(() => {
        btn.classList.remove('copied');
        btn.textContent = '📋';
        btn.title = '复制 diff';
      }, 1500);
    }
  }).catch(() => {
    // 降级方案
    const ta = document.createElement('textarea');
    ta.value = currentDiffText;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    document.body.removeChild(ta);
  }).finally(() => {
    // 同步浮动按钮状态
    const floatBtn = document.getElementById('btnDiffCopyFloat');
    if (floatBtn) {
      floatBtn.classList.add('copied');
      floatBtn.textContent = '✓';
      floatBtn.title = '已复制';
      setTimeout(() => {
        floatBtn.classList.remove('copied');
        floatBtn.textContent = '📋';
        floatBtn.title = '复制 diff';
      }, 1500);
    }
  });
}

// 拖拽调整 diff 面板高度
function initDiffResize() {
  const handle = document.getElementById('diffResizeHandle');
  const panel = document.getElementById('diffPanel');
  if (!handle || !panel) return;

  let isResizing = false;
  let startY = 0;
  let startHeight = 0;

  handle.addEventListener('mousedown', (e) => {
    isResizing = true;
    startY = e.clientY;
    startHeight = panel.offsetHeight;
    handle.classList.add('active');
    document.body.style.cursor = 'ns-resize';
    document.body.style.userSelect = 'none';
    e.preventDefault();
  });

  document.addEventListener('mousemove', (e) => {
    if (!isResizing) return;
    const delta = startY - e.clientY;
    const newHeight = Math.max(120, Math.min(800, startHeight + delta));
    panel.style.height = newHeight + 'px';
  });

  document.addEventListener('mouseup', () => {
    if (!isResizing) return;
    isResizing = false;
    handle.classList.remove('active');
    document.body.style.cursor = '';
    document.body.style.userSelect = '';
  });
}

function toggleDiffPanel() {
  diffPanelState.collapsed = !diffPanelState.collapsed;
  renderDiffPanel();
}

function closeDiffPanel() {
  if (el.diffPanel) el.diffPanel.hidden = true;
  diffPanelState.collapsed = false;
  const floatCopy = document.getElementById('btnDiffCopyFloat');
  if (floatCopy) floatCopy.hidden = true;
}

function clearDiffPanel() {
  diffPanelState = { diffs: {}, selectedId: null, collapsed: false };
  if (el.diffPanel) el.diffPanel.hidden = true;
  if (el.diffViewer) el.diffViewer.hidden = true;
}

// 单文件接受/拒绝
async function acceptDiff(diffId) {
  if (!state.convId) return;
  try {
    const r = await fetch(`/api/diffs/${state.convId}/${diffId}/accept?project_dir=${encodeURIComponent(state.projectDir)}`, {
      method: 'POST',
    });
    const data = await r.json().catch(() => ({}));
    // 服务端失败时不要假装成功：否则 UI 显示"已接受"但文件其实没改动
    if (!r.ok || data.ok === false) {
      showToast(data.message || '接受失败，请稍后重试', 'error');
      return;
    }
    if (diffPanelState.diffs[diffId]) {
      diffPanelState.diffs[diffId].status = 'accepted';
    }
    renderDiffPanel();
    const hasPending = Object.values(diffPanelState.diffs).some(d => d.status === 'pending');
    if (!hasPending) setTimeout(closeDiffPanel, 400);
  } catch(e) { console.warn('accept diff failed', e); }
}
async function rejectDiff(diffId) {
  if (!state.convId) return;
  try {
    const r = await fetch(`/api/diffs/${state.convId}/${diffId}/reject?project_dir=${encodeURIComponent(state.projectDir)}`, {
      method: 'POST',
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok || data.ok === false) {
      showToast(data.message || '拒绝失败，请稍后重试', 'error');
      return;
    }
    if (diffPanelState.diffs[diffId]) {
      diffPanelState.diffs[diffId].status = 'rejected';
    }
    renderDiffPanel();
    const hasPending = Object.values(diffPanelState.diffs).some(d => d.status === 'pending');
    if (!hasPending) setTimeout(closeDiffPanel, 400);
  } catch(e) { console.warn('reject diff failed', e); }
}

// ===================== 时间线面板 =====================
let timelineItems = [];

function addTimelineItem(item) {
  if (!item) return;
  // ★ 人话化（2026-09-25 主人要求"全流程可视化"）：
  //   时间线是用户回看"AI 一路做了什么"的地方，写 `MultiEdit`/`Grep` 这种
  //   技术名对非技术用户等于天书。统一在**入口**翻译，3 个调用点自动受益，
  //   不用逐个改（改调用点会漏，将来新增也会悄悄失效）。
  //   技术细节仍留在 detail 里（`改「AI 聊天」` + 真实路径），两头都不丢。
  const it = { ...item, time: Date.now() };
  try {
    if (!it.plainName && it.name && typeof plainToolAction === 'function') {
      const p = plainToolAction(it.name, it.input || {});
      if (p && p.text) it.plainName = p.text;
    }
  } catch (e) { /* 翻译失败保持原技术名，绝不影响时间线渲染 */ }
  timelineItems.push(it);
  renderTimeline();
}

function updateTimelineItem(toolId, updates) {
  const item = timelineItems.find(t => t.tool_id === toolId);
  if (item) {
    Object.assign(item, updates);
    renderTimeline();
  }
}

function renderTimeline() {
  if (!el.timelineList) return;
  if (timelineItems.length === 0) {
    el.timelineList.innerHTML = '<div class="tl-empty">暂无操作记录</div>';
    return;
  }
  const iconMap = {
    Read: '📄', Edit: '✏️', Write: '📝', Bash: '⚡',
    Glob: '🔍', Grep: '🔍', WebSearch: '🌐', ImageGen: '🎨',
    checkpoint: '💾',
  };
  const html = timelineItems.map((item, idx) => {
    const icon = iconMap[item.name] || (item.type === 'checkpoint' ? '💾' : '⚙️');
    const statusClass = item.type === 'checkpoint' ? 'tl-checkpoint'
      : item.status === 'running' ? 'tl-running'
      : item.status === 'done' ? 'tl-done'
      : item.status === 'denied' ? 'tl-denied' : '';
    // 有人话翻译就优先显示（非技术用户看得懂），否则退回技术工具名
    const name = item.type === 'checkpoint' ? 'Checkpoint' : (item.plainName || item.name);
    const detail = item.detail || item.label || '';
    const t = item.time ? new Date(item.time).toLocaleTimeString() : '';
    const restoreBtn = item.type === 'checkpoint' && item.checkpoint_id
      ? `<button class="tl-restore" data-cp="${escapeHtml(item.checkpoint_id)}" title="回滚到此快照">↩ 回滚</button>`
      : '';
    return `<div class="tl-item ${statusClass}" data-idx="${idx}">
      <div class="tl-name"><span class="tl-icon">${icon}</span>${escapeHtml(name)}${restoreBtn}</div>
      ${detail ? `<div class="tl-detail">${escapeHtml(detail)}</div>` : ''}
      <div class="tl-time">${t}</div>
    </div>`;
  }).join('');
  el.timelineList.innerHTML = html;
  // 绑定回滚按钮
  el.timelineList.querySelectorAll('.tl-restore').forEach(btn => {
    btn.onclick = (e) => {
      e.stopPropagation();
      const cpId = btn.dataset.cp;
      showConfirm('回滚 Checkpoint', '确定回滚到这个 Checkpoint 吗？\n文件将恢复到快照时的状态。', () => {
        restoreCheckpoint(cpId);
      }, '回滚');
    };
  });
  el.timelineList.scrollTop = el.timelineList.scrollHeight;
}

function clearTimeline() {
  timelineItems = [];
  renderTimeline();
}

function restoreCheckpoint(cpId) {
  if (!state.convId || !cpId) return;
  fetch(`/api/checkpoints/${state.convId}/${cpId}/restore?project_dir=${encodeURIComponent(state.projectDir)}`, {
    method: 'POST',
  })
  .then(r => r.json())
  .then(data => {
    if (data.ok) {
      showToast('回滚成功，恢复了 ' + (data.restored_files ? data.restored_files.length : 0) + ' 个文件', 'ok');
      loadFileTree();
      addTimelineItem({
        type: 'checkpoint',
        name: '回滚',
        label: data.message,
      });
    } else {
      showToast('回滚失败：' + (data.message || '未知错误'), 'error');
    }
  })
  .catch(() => {
    showToast('回滚请求失败', 'error');
  });
}

// ===================== 文件树 =====================

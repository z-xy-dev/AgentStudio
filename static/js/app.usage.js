'use strict';
function renderUsageModal() {
  const rows = [];
  const ids = Object.keys(usageState.balances);
  if (!ids.length && !usageState.search) {
    // 没模型也没搜索额度可展示时才算空
    el.usageBody.innerHTML = '<div class="usage-empty">暂无已启用的模型</div>';
    return;
  }
  ids.forEach((mid) => {
    const b = usageState.balances[mid];
    const s = usageState.session[mid] || {};
    const t = usageState.totals[mid] || {};
    let balanceHtml, thrHtml;
    const curl = b.console_url;
    const linkHtml = curl
      ? '<a class="ub-link" href="' + escapeHtml(curl) + '" target="_blank" rel="noopener">控制台 ↗</a>'
      : '';
    if (!b.supported) {
      // 该服务商没提供余额接口：与其一行灰字"没数据"，
      // 不如把控制台直达入口做成主视觉（console_url 在 config 里都配了）
      balanceHtml = curl
        ? '<a class="ub-link ub-link-primary" href="' + escapeHtml(curl) +
          '" target="_blank" rel="noopener">控制台查余额 ↗</a>'
        : '<span class="ub-na">无余额 API</span>';
      thrHtml = '<span class="ub-na">—</span>';
    } else if (b.ok) {
      const sym = curSymbol(b.currency);
      // 余额为 null 时（如 xAI Grok 没公开余额端点但 team 没被锁）：
      // 显示「活跃」徽标，不参与阈值拦截（null 不能跟数字比）。
      if (b.balance === null || b.balance === undefined) {
        balanceHtml = '<span class="ub-bal ok">活跃</span>' +
          (b.note ? '<div class="ub-est">' + escapeHtml(b.note) + '</div>' : '');
        thrHtml = '<span class="ub-na">—</span>';
      } else {
        const low = b.currency === 'USD' ? 2 : 5;
        const mid2 = b.currency === 'USD' ? 10 : 20;
        const cls = b.balance <= low ? 'danger' : (b.balance <= mid2 ? 'warn' : 'ok');
        balanceHtml = `<span class="ub-bal ${cls}">${sym}${Number(b.balance).toFixed(2)}</span>` +
          (b.note ? '<div class="ub-est">' + escapeHtml(b.note) + '</div>' : '');
        const thr = usageState.thresholds[mid] || 0;
        const blocked = thr > 0 && Number(b.balance) < Number(thr);
        thrHtml = '<div class="ub-thr-wrap"><input class="ub-thr" type="number" step="0.1" min="0" value="' + thr +
          '" data-mid="' + escapeHtml(mid) + '" title="低于该余额时：不发送新消息，正在跑的任务也会停下并提醒充值"><span class="ub-cur">' + sym + '</span>' +
          (blocked ? '<span class="ub-blocked">已拦截</span>' : '') + '</div>';
      }
    } else {
      balanceHtml = '<span class="ub-na">查询失败</span>' +
        (b.error ? '<div class="ub-err">' + escapeHtml(b.error) + '</div>' : '');
      thrHtml = '<span class="ub-na">—</span>';
    }
    // 估算花费（token 用量 × 单价），只要有单价且产生过用量就显示
    let estHtml = '';
    if (b.pricing && t && (Number(t.total_tokens) || 0) > 0) {
      const cny = estCostCny(t, b.pricing);
      if (cny != null) estHtml = '<div class="ub-est">预估花费 ¥' + Number(cny).toFixed(2) + '</div>';
    }
    // 悬浮详情：价格 + 简要标签
    let detailHtml = '';
    const mFromState = (state.models || []).find(x => x.id === mid);
    if (mFromState || b.pricing) {
      const mForInsight = mFromState || { label: b.label, pricing: b.pricing, note: b.note || '' };
      const insights = getModelInsights(mForInsight, null);
      const priceText = b.pricing ? modelPriceShort(mForInsight) : '';
      const tagHtml = insights.tags.slice(0, 4).map(tg =>
        '<span class="ub-row-detail-tag">' + escapeHtml(tg.text) + '</span>'
      ).join('');
      detailHtml = '<div class="ub-row-detail">' +
        '<div class="ub-row-detail-title">' + escapeHtml(b.label || mid) + '</div>' +
        (priceText ? '<div class="ub-row-detail-price">' + escapeHtml(priceText) + '</div>' : '') +
        (tagHtml ? '<div class="ub-row-detail-tags">' + tagHtml + '</div>' : '') +
        '</div>';
    }
    rows.push(
      '<div class="ub-row">' +
        '<div class="ub-name">' + escapeHtml(b.label || mid) + '</div>' +
        '<div class="ub-balance">' + balanceHtml +
          (b.supported && b.ok ? linkHtml : '') + '</div>' +
        '<div class="ub-tok">会话 ' + fmtTokens(s.total) + ' · 累计 ' + fmtTokens(t.total_tokens) + ' · ' + (t.requests || 0) + ' 次' + estHtml + '</div>' +
        '<div class="ub-thr-col">' + thrHtml + '</div>' +
        detailHtml +
      '</div>'
    );
  });
  // 联网搜索额度（Tavily 等）：跟着模型余额一起展示，剩余次数一眼可见
  const sq = usageState.search;
  if (sq && sq.provider) {
    let sqVal = '<span class="ub-na">—</span>';
    let sqSub = '';
    if (sq.ok && sq.supported && sq.remaining !== null && sq.remaining !== undefined) {
      const pct = sq.limit ? Math.round((sq.used / sq.limit) * 100) : 0;
      const cls = (sq.remaining <= 50) ? 'danger' : (pct >= 80 ? 'warn' : 'ok');
      sqVal = '<span class="ub-bal ' + cls + '">剩 ' + sq.remaining + ' 次</span>';
      sqSub = '<div class="ub-est">已用 ' + sq.used + ' / ' + sq.limit + ' 次（本月）' +
              (sq.plan ? ' · ' + escapeHtml(sq.plan) : '') + '</div>';
    } else if (sq.ok && !sq.supported) {
      sqVal = '<span class="ub-na">无额度接口</span>';
      sqSub = '<div class="ub-est">' + escapeHtml(sq.note || '免 key 后端，不计费') + '</div>';
    } else {
      sqVal = '<span class="ub-na">查询失败</span>';
      if (sq.error) sqSub = '<div class="ub-err">' + escapeHtml(sq.error) + '</div>';
    }
    const sqLink = sq.console_url
      ? '<a class="ub-link" href="' + escapeHtml(sq.console_url) + '" target="_blank" rel="noopener">控制台 ↗</a>'
      : '';
    rows.unshift(
      '<div class="ub-row ub-row-search">' +
        '<div class="ub-name">🔍 联网搜索 <span class="ub-sub">' + escapeHtml(sq.provider) + '</span></div>' +
        '<div class="ub-balance">' + sqVal + sqLink + '</div>' +
        '<div class="ub-tok">' + (sqSub || '—') + '</div>' +
        '<div class="ub-thr-col"><span class="ub-na">—</span></div>' +
      '</div>'
    );
  }
  el.usageBody.innerHTML = rows.join('');
  el.usageHint.textContent = '最后更新 ' + new Date().toLocaleTimeString();
  // 绑定阈值输入
  el.usageBody.querySelectorAll('.ub-thr').forEach((inp) => {
    inp.addEventListener('change', () => setThreshold(inp.getAttribute('data-mid'), inp.value));
    inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); inp.blur(); } });
  });
}

async function setThreshold(mid, val) {
  let v = parseFloat(val);
  if (isNaN(v) || v < 0) v = 0;
  try {
    const r = await fetch('/api/model_threshold', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model_id: mid, threshold: v }),
    });
    if (r.ok) {
      usageState.thresholds[mid] = v;
      renderUsageBadge();
      renderUsageModal();
    }
  } catch (e) { /* ignore */ }
}

async function openUsageModal() {
  openModal('usageModal');
  await fetchTotals();
  await fetchBalances();
  await fetchTokenStats();
  if (usageState.timer) clearInterval(usageState.timer);
  usageState.timer = setInterval(() => { fetchBalances(); fetchTokenStats(); }, 30000);
}

// ★ 2026-09-23 省 token 优化 #3：ROI 看板。
//   聚合 data/traces 下所有历史运行，展示提示词缓存命中率、累计压缩/老化/移除
//   回收的上下文 token、以及按输入单价折算的预估节省。让"省了多少"可见，
//   而不是只看到余额在掉。后端 /api/token-stats 带 30s 进程内缓存。
async function fetchTokenStats() {
  const box = document.getElementById('tokenStatsBody');
  if (!box) return;
  try {
    const r = await fetch('/api/token-stats');
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const d = await r.json();
    const rate = (d.cache_hit_rate || 0).toFixed(1);
    const rateCls = d.cache_hit_rate >= 90 ? 'ok' : (d.cache_hit_rate >= 75 ? 'warn' : 'danger');
    const fmt = (n) => Number(n || 0).toLocaleString();
    box.innerHTML =
      '<div class="ts-grid">' +
        '<div class="ts-cell"><div class="ts-k">提示词缓存命中率</div>' +
          '<div class="ts-v ' + rateCls + '">' + rate + '%</div>' +
          '<div class="ts-sub">命中 ' + fmt(d.cache_hit_tokens) + ' / 输入 ' + fmt(d.prompt_tokens) + '</div></div>' +
        '<div class="ts-cell"><div class="ts-k">累计回收上下文</div>' +
          '<div class="ts-v">' + fmt(d.saved_tokens) + '</div>' +
          '<div class="ts-sub">由压缩/老化/移除/转存</div></div>' +
        '<div class="ts-cell"><div class="ts-k">预估节省</div>' +
          '<div class="ts-v">¥' + Number(d.est_saved_cost_cny || 0).toFixed(2) + '</div>' +
          '<div class="ts-sub">按输入单价折算（保守）</div></div>' +
        '<div class="ts-cell"><div class="ts-k">已记录运行</div>' +
          '<div class="ts-v">' + fmt(d.runs) + '</div>' +
          '<div class="ts-sub">预算动作 ' + fmt(d.budget_steps) + ' 次</div></div>' +
      '</div>' +
      '<div class="ts-note">提示词缓存命中率越高，重复发送的上下文越省；回收的上下文是已被压缩掉、不再每轮重发的部分。</div>';
  } catch (e) {
    box.innerHTML = '<div class="ts-note">ROI 数据加载失败：' + escapeHtml(String(e.message || e)) + '</div>';
  }
}
function closeUsageModal() {
  if (usageState.timer) { clearInterval(usageState.timer); usageState.timer = null; }
  closeModal('usageModal');
}

// ===================== 模型总台 =====================
let mdState = { filter: 'all', search: '' };

function openModelDash() {
  openModal('modelDashModal');
  renderModelDashGrid();
}

function renderModelDashGrid() {
  const models = state.models || [];
  const base = modelRateBase(models, state.modelRateBaseId);
  const activeId = state.activeModelId || '';

  let filtered = models.filter(m => m.enabled !== false);
  const f = mdState.filter;
  const q = mdState.search.trim().toLowerCase();

  if (q) {
    filtered = filtered.filter(m =>
      (m.label || '').toLowerCase().includes(q) ||
      (m.model || '').toLowerCase().includes(q) ||
      (m.note || '').toLowerCase().includes(q) ||
      (m.provider || '').toLowerCase().includes(q)
    );
  }

  if (f !== 'all') {
    filtered = filtered.filter(m => {
      const insights = getModelInsights(m, base);
      const tagTexts = insights.tags.map(t => t.text);
      const note = (m.note || '').toLowerCase();
      const p = blendedPriceUsd(m.pricing);
      const rate = (base && base > 0 && p && p > 0) ? (p / base) : null;

      switch (f) {
        case 'free': return p === 0;
        case 'cheap': return rate !== null && rate <= 0.6;
        case 'premium': return rate !== null && rate >= 5;
        case 'fast': return tagTexts.includes('速度快');
        case 'code': return tagTexts.includes('编码强');
        case 'agent': return tagTexts.includes('Agent 强');
        case 'longctx': return tagTexts.includes('超长上下文') || tagTexts.includes('长上下文');
        case 'proxy': return note.includes('代理') || note.includes('需代理');
        case 'single': return tagTexts.includes('仅单轮');
        default: return true;
      }
    });
  }

  if (el.mdStatCount) el.mdStatCount.textContent = filtered.length;
  if (!el.mdGrid) return;

  el.mdGrid.innerHTML = filtered.map(m => {
    const insights = getModelInsights(m, base);
    const rate = modelRateLabel(m, base);
    const isActive = m.id === activeId;
    const configured = !!m.api_key;
    const priceText = modelPriceShort(m);
    const tagHtml = insights.tags.slice(0, 5).map(t =>
      '<span class="md-card-tag ' + (t.type || '') + '">' + escapeHtml(t.text) + '</span>'
    ).join('');

    return (
      '<div class="md-card' + (isActive ? ' active' : '') + '" data-id="' + escapeHtml(m.id) + '">' +
        '<div class="md-card-head">' +
          '<div class="md-card-title">' + escapeHtml(m.label || m.model || m.id) + '</div>' +
          '<span class="md-card-status ' + (configured ? 'configured' : 'unconfigured') + '">' +
            (configured ? '● 已配置' : '○ 未配置') +
          '</span>' +
        '</div>' +
        '<div class="md-card-price">' + escapeHtml(priceText) + '</div>' +
        '<div class="md-card-price-note">' + (rate ? '综合倍率 ' + rate : '') + '</div>' +
        '<div class="md-card-tags">' + tagHtml + '</div>' +
        (m.note ? '<div class="md-card-note">' + escapeHtml(m.note) + '</div>' : '') +
        '<div class="md-card-bottom">' +
          '<span class="md-card-provider">' + escapeHtml(m.provider || '') + '</span>' +
          '<button class="md-card-use-btn" data-use="' + escapeHtml(m.id) + '"' +
            (isActive ? ' disabled' : '') + '>' + (isActive ? '使用中' : '切换') + '</button>' +
        '</div>' +
      '</div>'
    );
  }).join('');

  // 绑定切换按钮
  el.mdGrid.querySelectorAll('.md-card-use-btn').forEach(btn => {
    btn.onclick = async (e) => {
      e.stopPropagation();
      const id = btn.getAttribute('data-use');
      if (!id) return;
      try {
        await fetch('/api/config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ active_model_id: id }) });
        state.activeModelId = id;
        loadBadge();
        fetchBalances();
        renderModelDashGrid();
      } catch (err) {
        console.error('切换模型失败:', err);
        showToast('切换模型失败', 'error');
      }
    };
  });
}

// ===================== 工具函数 =====================
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function imageSrc(im) {
  if (im.data && String(im.data).startsWith('data:')) return im.data;
  if (im.url) return im.url;
  if (im.data && im.type) return `data:${im.type};base64,${im.data}`;
  return im.data || im.url || '';
}

// ===================== 终端面板 =====================
function setTerminalStatus(status, text) {
  if (!el.termStatus) return;
  el.termStatus.className = 'term-status term-' + status;
  el.termStatus.textContent = text;
}

function appendTerminalCommand(cmd) {
  if (!el.termOutput) return;
  // 清除欢迎信息
  const welcome = el.termOutput.querySelector('.term-welcome');
  if (welcome) welcome.remove();
  const line = document.createElement('div');
  line.className = 'term-line term-command';
  line.textContent = cmd;
  el.termOutput.appendChild(line);
  el.termOutput.scrollTop = el.termOutput.scrollHeight;
}

// 终端输出批量缓冲（requestAnimationFrame 合并，避免高频 DOM 操作）
let _termBuffer = [];
let _termRafPending = false;
const TERM_MAX_LINES = 500;  // 终端最多保留行数，超出自动删旧的

function _flushTerminalBuffer() {
  if (!el.termOutput || _termBuffer.length === 0) {
    _termRafPending = false;
    return;
  }
  // 批量创建 DocumentFragment，只触发一次 reflow
  const frag = document.createDocumentFragment();
  for (const { text, isError } of _termBuffer) {
    const line = document.createElement('div');
    line.className = 'term-line ' + (isError ? 'term-error-line' : 'term-output');
    line.innerHTML = parseAnsi(text);
    frag.appendChild(line);
  }
  el.termOutput.appendChild(frag);
  _termBuffer = [];

  // 超出最大行数时，一次性删除旧行
  const children = el.termOutput.children;
  if (children.length > TERM_MAX_LINES) {
    const removeCount = children.length - TERM_MAX_LINES;
    for (let i = 0; i < removeCount; i++) {
      el.termOutput.removeChild(children[0]);
    }
  }

  // 只滚动一次
  el.termOutput.scrollTop = el.termOutput.scrollHeight;
  _termRafPending = false;
}

function appendTerminalOutput(text, isError) {
  if (!el.termOutput) return;
  if (!text) return;
  _termBuffer.push({ text, isError: !!isError });
  if (!_termRafPending) {
    _termRafPending = true;
    requestAnimationFrame(_flushTerminalBuffer);
  }
}

// ANSI escape code 解析（支持基础颜色/粗体/下划线）
function parseAnsi(text) {
  if (!text) return '';
  // 先转义 HTML
  let html = escapeHtml(text);
  // 打开的标签栈
  const openTags = [];

  // 匹配 \x1b[...m 序列
  const ansiRe = /\x1b\[([0-9;]*)m/g;
  let result = '';
  let lastIdx = 0;
  let match;

  while ((match = ansiRe.exec(text)) !== null) {
    // 添加匹配前的普通文本
    result += escapeHtml(text.slice(lastIdx, match.index));
    lastIdx = match.index + match[0].length;

    const codes = match[1] ? match[1].split(';').map(Number) : [0];

    // 先关闭所有打开的标签（简化处理：每次 SGR 重置后重新打开需要的）
    while (openTags.length > 0) {
      result += openTags.pop();
    }

    if (codes.includes(0)) {
      // 重置，什么都不做
      continue;
    }

    // 按顺序应用样式
    let classes = [];
    let styles = [];

    codes.forEach(code => {
      if (code === 1) classes.push('ansi-bold');
      else if (code === 3) classes.push('ansi-italic');
      else if (code === 4) classes.push('ansi-underline');
      else if (code >= 30 && code <= 37) classes.push('ansi-fg-' + (code - 30));
      else if (code >= 40 && code <= 47) classes.push('ansi-bg-' + (code - 40));
      else if (code === 39) {} // 默认前景
      else if (code === 49) {} // 默认背景
      else if (code === 90) classes.push('ansi-fg-bright-0');
      else if (code >= 91 && code <= 97) classes.push('ansi-fg-bright-' + (code - 90));
      else if (code >= 100 && code <= 107) classes.push('ansi-bg-bright-' + (code - 100));
    });

    if (classes.length > 0 || styles.length > 0) {
      const clsAttr = classes.length ? ` class="${classes.join(' ')}"` : '';
      const styleAttr = styles.length ? ` style="${styles.join(';')}"` : '';
      result += `<span${clsAttr}${styleAttr}>`;
      openTags.push('</span>');
    }
  }

  // 添加剩余文本
  result += escapeHtml(text.slice(lastIdx));

  // 关闭剩余标签
  while (openTags.length > 0) {
    result += openTags.pop();
  }

  return result;
}

// ===================== 终端 Debug 一键修复 =====================
// 收集终端最近的错误输出，交给 AI 分析并自动修复

function showDebugBanner(exitCode) {
  if (!el.termDebugBanner) return;
  const textEl = el.termDebugBanner.querySelector('.tdb-text');
  if (textEl) {
    textEl.textContent = (exitCode === 'TIMEOUT')
      ? '检测到命令超时被终止'
      : `检测到命令执行失败（退出码 ${exitCode}）`;
  }
  el.termDebugBanner.hidden = false;
}

function hideDebugBanner() {
  if (el.termDebugBanner) el.termDebugBanner.hidden = true;
}

// 终端 bash_output 的 is_end 分支：把退出码翻译成「状态栏 + 错误提示条」。
// ★★ exit_code === null 表示「后台任务启动成功、还在跑」——exec_cmd._bash_background
//    在等 6 秒启动输出后会带 is_end:true、exit_code:null 推一批启动输出。
//    旧写法只认 0/-1/-2，其余一律当失败 → **每个正常启动的后台任务**都会
//    把终端状态置成 error 并弹出「检测到命令执行失败（退出码 null）」红条
//    （2026-09-19 截图实锤）。null/undefined 必须是"运行中"，不是失败。
function handleBashOutputEnd(ev) {
  if (!ev || !ev.is_end) return;
  const code = ev.exit_code;
  if (code === null || code === undefined) {
    setTerminalStatus('running', '后台运行中');
    hideDebugBanner();
  } else if (code === 0) {
    setTerminalStatus('done', '已完成');
    hideDebugBanner();
  } else if (code === -1) {
    setTerminalStatus('error', '已停止');
    hideDebugBanner();
  } else if (code === -2) {
    setTerminalStatus('error', '超时');
    showDebugBanner('TIMEOUT');
  } else {
    setTerminalStatus('error', `退出码 ${code}`);
    showDebugBanner(code);
  }
}

// 从终端输出中提取错误信息（最近 N 行，优先取错误行）
function collectTerminalErrorContext(maxLines) {
  if (!el.termOutput) return '';
  const lines = el.termOutput.querySelectorAll('.term-line');
  if (!lines.length) return '';

  maxLines = maxLines || 80;
  const total = lines.length;
  const start = Math.max(0, total - maxLines);

  const result = [];
  for (let i = start; i < total; i++) {
    const line = lines[i];
    // 获取纯文本（去掉 ANSI 颜色标签）
    const text = line.textContent || line.innerText || '';
    if (text.trim()) result.push(text);
  }
  return result.join('\n');
}

// 执行 AI 修复：收集终端错误 → 后台独立线程修复 → 完成后通知
// ★ 2026-09-27 重构：从"插话/排队"改为"独立后台任务"。
//   修复是一个有明确目标的独立小任务，不该跟主对话挤在一起。
//   开独立线程 + 独立会话，主对话完全不受影响，跑完即焚（保留会话记录）。
async function runDebugFix() {
  hideDebugBanner();
  const errorOutput = collectTerminalErrorContext(100);
  if (!errorOutput.trim()) {
    showToast('终端没有输出内容', 'error');
    return;
  }

  // 从终端状态里取当前命令（如果有的话）
  let currentCmd = '';
  try {
    const statusEl = document.querySelector('.term-status-text');
    if (statusEl) currentCmd = statusEl.textContent || '';
  } catch (_) {}

  try {
    const resp = await fetch('/api/debug/fix', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_dir: state.projectDir || '',
        error_output: errorOutput.slice(0, 4000),
        command: currentCmd,
        model_id: el.modelSelect ? el.modelSelect.value : undefined,
      }),
    });
    if (!resp.ok) {
      const txt = await resp.text();
      showToast('启动修复失败：' + (resp.status + ' ' + txt).slice(0, 80), 'error');
      return;
    }
    const data = await resp.json();
    showToast('🔧 修复任务已启动（后台独立运行，不影响当前对话）', 'success');
    // 在终端状态栏显示修复进度
    setTerminalStatus('fixing', 'AI 修复中…');
    // 存一下 task_id，完成时可以对应上
    window._currentFixTaskId = data.task_id;
  } catch (e) {
    showToast('启动修复失败：' + String(e).slice(0, 80), 'error');
  }
}

// 初始化终端 Debug 修复功能
function initTermDebugFix() {
  if (el.btnTermDebugFix) {
    el.btnTermDebugFix.addEventListener('click', () => runDebugFix());
  }
  if (el.btnTermDebugBannerFix) {
    el.btnTermDebugBannerFix.addEventListener('click', () => runDebugFix());
  }
  if (el.btnTermDebugBannerClose) {
    el.btnTermDebugBannerClose.addEventListener('click', () => hideDebugBanner());
  }
}

function clearTerminal() {
  if (!el.termOutput) return;
  el.termOutput.innerHTML = '<div class="term-welcome"><span class="term-info">💡 终端已就绪</span><br><span class="term-hint">Agent 执行的命令会在这里实时显示输出</span></div>';
  setTerminalStatus('idle', '空闲');
  hideDebugBanner();
}

// ===================== 文件面板 =====================

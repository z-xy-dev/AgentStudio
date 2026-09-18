'use strict';

// ===================== 状态 =====================
const state = {
  convId: '',
  turnId: null,          // 当前这轮的唯一 id（后端下发）；停止时带回，只停自己这轮
  messages: [],          // {role, content, images?, thinking?, tools?}
  images: [],            // 待发送附件 [{type,data,name}]
  projectDir: '',
  streaming: false,
  aborting: false,       // 用户已点击停止，等待流结束
  abortCtrl: null,       // 当前请求的 AbortController，用于即时中止网络读取
  activeBubble: null,    // 当前正在流式渲染的 DOM
  activeMsg: null,       // 当前助手消息对象
  activeRow: null,       // 当前正在流式渲染的行 DOM
  permId: null,
  planId: null,           // 当前待审批的 plan_id
  todos: [],              // 当前任务列表
  modelLabels: {},       // model_id -> label（用于消息模型徽章）
  backgroundMode: false, // 🚀 后台运行：本次发送转入后台线程，完成后通知
  tabComplete: true,     // ⌨ Tab 行内补全（可在设置里关闭）
};

let _streamGen = 0;      // 流代数计数器，防止跨流竞态条件

// ===================== DOM =====================
const $ = (sel) => document.querySelector(sel);
const el = {
  convList: $('#convList'),
  projectDir: $('#projectDir'),
  btnNew: $('#btnNew'),
  btnSettings: $('#btnSettings'),
  btnPickDir: $('#btnPickDir'),
  convTitle: $('#convTitle'),
  modelBadge: $('#modelBadge'),
  modelSelect: $('#modelSelect'),
  modelInfoChip: $('#modelInfoChip'),
  modelInfoRate: $('#modelInfoRate'),
  modelInfoTags: $('#modelInfoTags'),
  modelDetailPopover: $('#modelDetailPopover'),
  mdpTitle: $('#mdpTitle'),
  mdpSubtitle: $('#mdpSubtitle'),
  mdpPrice: $('#mdpPrice'),
  mdpPriceNote: $('#mdpPriceNote'),
  mdpTags: $('#mdpTags'),
  mdpNote: $('#mdpNote'),
  mdpNoteSection: $('#mdpNoteSection'),
  modelHint: $('#modelHint'),
  statusPill: $('#statusPill'),
  btnAbort: $('#btnAbort'),
  messages: $('#messages'),
  input: $('#input'),
  ghostSuggest: $('#ghostSuggest'),
  ghostHint: $('#ghostHint'),
  btnSend: $('#btnSend'),
  btnAttach: $('#btnAttach'),
  btnImgGen: $('#btnImgGen'),
  btnOptimize: $('#btnOptimize'),
  btnTranslate: $('#btnTranslate'),
  btnTranslatePanel: $('#btnTranslatePanel'),
  translatePopup: $('#translatePopup'),
  translateResult: $('#translateResult'),
  btnCloseTranslate: $('#btnCloseTranslate'),
  translatePanel: $('#translatePanel'),
  trSource: $('#trSource'),
  trTarget: $('#trTarget'),
  trInput: $('#trInput'),
  trOutput: $('#trOutput'),
  btnTrGo: $('#btnTrGo'),
  btnTrSwap: $('#btnTrSwap'),
  btnTrClear: $('#btnTrClear'),
  btnTrClose: $('#btnTrClose'),
  fileInput: $('#fileInput'),
  attachPreview: $('#attachPreview'),
  imgGenPanel: $('#imgGenPanel'),
  imgGenPrompt: $('#imgGenPrompt'),
  imgGenSize: $('#imgGenSize'),
  btnGenGo: $('#btnGenGo'),
  btnGenClose: $('#btnGenClose'),
  dropHint: $('#dropHint'),
  composer: $('#composer'),
  // modals
  settingsModal: $('#settingsModal'),
  dirModal: $('#dirModal'),
  permModal: $('#permModal'),
  permToolName: $('#permToolName'),
  permDetail: $('#permDetail'),
  // usage panel
  usageBadge: $('#usageBadge'),
  btnUsage: $('#btnUsage'),
  usageModal: $('#usageModal'),
  usageBody: $('#usageBody'),
  btnUsageRefresh: $('#btnUsageRefresh'),
  usageHint: $('#usageHint'),
  // 模型总台
  btnModelDash: $('#btnModelDash'),
  modelDashModal: $('#modelDashModal'),
  mdGrid: $('#mdGrid'),
  mdSearch: $('#mdSearch'),
  mdFilterTags: $('#mdFilterTags'),
  mdStatCount: $('#mdStatCount'),
  // 主题切换 & 清空全部
  btnTheme: $('#btnTheme'),
  // right panel
  termOutput: document.getElementById('terminalOutput'),
  termDebugBanner: document.getElementById('termDebugBanner'),
  btnTermDebugFix: document.getElementById('btnTermDebugFix'),
  btnTermDebugBannerFix: document.getElementById('btnTermDebugBannerFix'),
  btnTermDebugBannerClose: document.getElementById('btnTermDebugBannerClose'),
  termStatus: document.getElementById('termStatus'),
  btnTermClear: document.getElementById('btnTermClear'),
  fileList: document.getElementById('fileList'),
  filePreview: document.getElementById('filePreview'),
  fpName: document.getElementById('fpName'),
  fpEditor: document.getElementById('fpEditor'),
  fpFallback: document.getElementById('fpFallback'),
  fpDirty: document.getElementById('fpDirty'),
  fpStatus: document.getElementById('fpStatus'),
  fpSave: document.getElementById('fpSave'),
  fpClose: document.getElementById('fpClose'),
  fpTabs: document.getElementById('fpTabs'),
  fpAiEdit: document.getElementById('fpAiEdit'),
  inlineQuickBar: document.getElementById('inlineQuickBar'),
  // diff panel
  diffPanel: document.getElementById('diffPanel'),
  diffPanelHeader: document.getElementById('diffPanelHeader'),
  diffPanelBody: document.getElementById('diffPanelBody'),
  diffPanelCount: document.getElementById('diffPanelCount'),
  diffFileList: document.getElementById('diffFileList'),
  diffViewer: document.getElementById('diffViewer'),
  diffViewerName: document.getElementById('diffViewerName'),
  diffViewerStats: document.getElementById('diffViewerStats'),
  btnDiffToggle: document.getElementById('btnDiffToggle'),
  btnDiffAcceptAll: document.getElementById('btnDiffAcceptAll'),
  btnDiffRejectAll: document.getElementById('btnDiffRejectAll'),
  btnDiffClose: document.getElementById('btnDiffClose'),
  // timeline
  timelineList: document.getElementById('timelineList'),
  btnTimelineClear: document.getElementById('btnTimelineClear'),
  // file tree
  fileTree: document.getElementById('fileTree'),
  btnFileRefresh: document.getElementById('btnFileRefresh'),
  fileTreeView: document.getElementById('fileTreeView'),
  fileChangesView: document.getElementById('fileChangesView'),
  // plan modal
  planModal: document.getElementById('planModal'),
  planSummary: document.getElementById('planSummary'),
  planSteps: document.getElementById('planSteps'),
  btnPlanApprove: document.getElementById('btnPlanApprove'),
  btnPlanReject: document.getElementById('btnPlanReject'),
  // todo panel
  todoPanel: document.getElementById('todoPanel'),
  todoList: document.getElementById('todoList'),
  btnTodoClose: document.getElementById('btnTodoClose'),
  // @-mention dropdown
  mentionDropdown: document.getElementById('mentionDropdown'),
  mentionList: document.getElementById('mentionList'),
  // git panel
  gitStatus: null, // 旧版简陋 git 视图已移除，功能并入右侧「🔀 Git」工作台
  input: document.getElementById('input'),
  // token counter
  tokenCounter: document.getElementById('tokenCounter'),
  // slash command dropdown
  slashDropdown: document.getElementById('slashDropdown'),
  slashList: document.getElementById('slashList'),
  // command palette
  commandPalette: document.getElementById('commandPalette'),
  cmdInput: document.getElementById('cmdInput'),
  cmdResults: document.getElementById('cmdResults'),
  // confirm modal
  confirmModal: document.getElementById('confirmModal'),
  confirmTitle: document.getElementById('confirmTitle'),
  confirmText: document.getElementById('confirmText'),
  confirmOk: document.getElementById('confirmOk'),
  confirmCancel: document.getElementById('confirmCancel'),
  // conversation manage
  btnConvManage: document.getElementById('btnConvManage'),
  convManageModal: document.getElementById('convManageModal'),
  convManageList: document.getElementById('convManageList'),
  convManageSearch: document.getElementById('convManageSearch'),
  // session export & clear-all
  btnExport: document.getElementById('btnExport'),
  btnClearAll: document.getElementById('btnClearAll'),
  // 手机远程控制（微信助手设置页）
  btnWechat: document.getElementById('btnWechat'),
};

// ===================== 用量 / 余额 状态 =====================
const usageState = {
  session: {},     // model_id -> {prompt, completion, total, requests}  (本次页面会话)
  balances: {},    // model_id -> balance info from /api/balance
  thresholds: {},  // model_id -> balance threshold (in model's currency)
  totals: {},      // model_id -> cumulative from /api/usage (persisted)
  timer: null,     // auto-refresh timer for the modal
  search: null,    // 联网搜索额度（/api/search/usage）
};

function fmtTokens(n) {
  n = Number(n) || 0;
  if (n >= 1000) return (n / 1000).toFixed(1) + 'k';
  return String(n);
}
function curSymbol(c) { return c === 'CNY' ? '¥' : (c === 'USD' ? '$' : (c || '')); }
// 按 token 用量 × 单价 估算花费（单价来自 config.pricing，单位见 pricing.unit）
function estCost(t, pricing) {
  if (!pricing || !t) return null;
  const inT = Number(t.prompt_tokens) || 0;
  const outT = Number(t.completion_tokens) || 0;
  const unit = Number(pricing.unit) || 1000000;
  return (inT * (pricing.input || 0) + outT * (pricing.output || 0)) / unit;
}

// 统一以人民币展示花费：USD 单价按汇率折算，CNY 单价直接用。
// 用途：让气泡、会话徽标、用量弹窗、成本上限提示都用同一种货币（¥），消除"虚高"错觉。
function estCostCny(t, pricing) {
  const c = estCost(t, pricing);
  if (c == null) return null;
  if (String((pricing || {}).currency || '').toUpperCase() === 'CNY') return c;
  return c * USD_CNY_RATE;
}

// ===================== 模型价格 / 消耗倍率 =====================
// 配置里所有单价统一按 USD/百万 token 存（历史遗留的 CNY 混用已清理）：
// 币种不统一时，倍率必须猜汇率，把 ¥0.95 和 $0.95 当同一个数比就会得出完全错的结论。
// 但万一还有 CNY 的模型（用户自己新增的），这里仍按汇率折算兜底。
const USD_CNY_RATE = 7.2;

// 混合信号价：按「75% 输入 + 25% 输出」token 比例的每百万 token 单价（统一折 USD）。
// 只看输入价会低估推理模型（输出通常贵 3~4 倍），只看输出价又会高估长上下文场景。
function blendedPriceUsd(pricing) {
  if (!pricing) return null;
  const unit = Number(pricing.unit) || 1000000;
  const inp = (Number(pricing.input) || 0) / unit * 1000000;
  const out = (Number(pricing.output) || 0) / unit * 1000000;
  if (!inp && !out) return 0;   // 免费模型
  let p = inp * 0.75 + out * 0.25;
  if (String(pricing.currency || '').toUpperCase() === 'CNY') p /= USD_CNY_RATE;
  return p;
}

// 倍率基准 = 配置里指定的那档（model_rate_base_id，默认 deepseek Flash，即 1.00x）。
// 找不到指定档时自动回退到「所有在用模型里最便宜的非免费档」，
// 这样删掉基准模型/全部禁用配置也不会让倍率变成 NaN。
function modelRateBase(models, baseId) {
  const enabled = (models || []).filter(m => m && m.enabled !== false);
  const want = (baseId && baseId !== 'auto')
    ? enabled.find(m => m.id === baseId)
    : null;
  if (want) {
    const v = blendedPriceUsd(want.pricing);
    if (v !== null && v > 0) return v;
  }
  const vals = enabled
    .map(m => blendedPriceUsd(m.pricing))
    .filter(v => v !== null && v > 0);
  return vals.length ? Math.min.apply(null, vals) : null;
}

function fmtPriceNum(v) {
  const n = Number(v) || 0;
  if (n === 0) return '0';
  return n < 10 ? n.toFixed(2) : String(Math.round(n * 100) / 100);
}

// 下拉里那一行字：倍率放最前面，因为用户最先想知道的就是「贵几倍」
function modelRateLabel(m, base) {
  const p = blendedPriceUsd(m && m.pricing);
  if (p === null) return '';
  if (p === 0) return '免费';
  const cur = curSymbol((m.pricing || {}).currency) || '$';
  const unit = Number(m.pricing.unit) || 1000000;
  const inp = (Number(m.pricing.input) || 0) / unit * 1000000;
  const out = (Number(m.pricing.output) || 0) / unit * 1000000;
  const priceTxt = cur + fmtPriceNum(inp) + '/' + cur + fmtPriceNum(out);
  if (!base || base <= 0) return priceTxt;
  const r = p / base;
  return '×' + r.toFixed(2) + ' · ' + priceTxt;
}

function modelRateFull(m, base) {
  const p = blendedPriceUsd(m && m.pricing);
  if (p === null) return '';
  if (p === 0) return '免费模型，不产生费用';
  const cur = curSymbol((m.pricing || {}).currency) || '$';
  const unit = Number(m.pricing.unit) || 1000000;
  const inp = (Number(m.pricing.input) || 0) / unit * 1000000;
  const out = (Number(m.pricing.output) || 0) / unit * 1000000;
  const rel = (base && base > 0 && p !== base) ? ('约为基准的 ' + (p / base).toFixed(2) + ' 倍 · ') : '';
  return rel + '单价 ' + cur + fmtPriceNum(inp) + ' 输入 / ' + cur + fmtPriceNum(out)
    + ' 输出（每百万 token）。倍率按 75% 输入 + 25% 输出折算。';
}

// 根据模型特征自动生成推荐标签和场景洞察
function getModelInsights(m, base) {
  const tags = [];
  const name = ((m && m.label) || '').toLowerCase();
  const modelName = ((m && m.model) || '').toLowerCase();
  const note = (m && m.note) || '';
  const noteLow = note.toLowerCase();
  const p = blendedPriceUsd(m && m.pricing);
  const rate = (base && base > 0 && p && p > 0) ? (p / base) : null;

  // 价格档位标签
  if (p === 0) {
    tags.push({ text: '免费', type: 'good' });
  } else if (rate !== null) {
    if (rate >= 20) tags.push({ text: '旗舰档', type: 'premium' });
    else if (rate >= 5) tags.push({ text: '高端', type: 'premium' });
    else if (rate <= 0.3) tags.push({ text: '超便宜', type: 'good' });
    else if (rate <= 0.6) tags.push({ text: '性价比高', type: 'good' });
  }

  // 速度标签
  if (name.includes('flash') || modelName.includes('flash') || name.includes('groq') || name.includes('gptoss') || name.includes('gpt-oss')) {
    tags.push({ text: '速度快', type: 'info' });
  }

  // 能力标签
  if (name.includes('fable') || name.includes('sonnet') || name.includes('opus') || name.includes('gpt-5') || name.includes('grok') || name.includes('max') || name.includes('pro') || name.includes('glm-5') || name.includes('k2.7')) {
    tags.push({ text: '强推理', type: 'info' });
  }
  if (name.includes('code') || name.includes('fable') || modelName.includes('code')) {
    tags.push({ text: '编码强', type: 'info' });
  }
  if (name.includes('vision') || name.includes('vl') || name.includes('-v-') || name.includes('视觉') || modelName.includes('vl')) {
    tags.push({ text: '支持视觉', type: 'info' });
  }
  if (noteLow.includes('1m') || noteLow.includes('1024k') || noteLow.includes('1M') || note.includes('1024K') || note.includes('1M 上下文') || note.includes('1M上下文')) {
    tags.push({ text: '超长上下文', type: 'info' });
  } else if (noteLow.includes('256k') || noteLow.includes('200k') || noteLow.includes('128k')) {
    tags.push({ text: '长上下文', type: 'info' });
  }

  // Agent 能力
  if (noteLow.includes('agent') || name.includes('fable') || name.includes('hy4') || name.includes('hy-4') || name.includes('k2.7')) {
    tags.push({ text: 'Agent 强', type: 'info' });
  }

  // 警告标签
  if (noteLow.includes('thinking') || noteLow.includes('多轮不可用') || noteLow.includes('多轮') && noteLow.includes('400')) {
    tags.push({ text: '仅单轮', type: 'danger' });
  }
  if (noteLow.includes('需代理') || noteLow.includes('代理')) {
    tags.push({ text: '需代理', type: 'warn' });
  }
  if (noteLow.includes('timeout') || noteLow.includes('延迟较高') || noteLow.includes('慢')) {
    tags.push({ text: '偏慢', type: 'warn' });
  }
  if (noteLow.includes('preview')) {
    tags.push({ text: 'Preview', type: 'warn' });
  }

  // 推荐场景（从 note 和模型名推断）
  const scenarios = [];
  if (p === 0) scenarios.push('日常轻量任务、免费额度内使用');
  else if (rate && rate <= 0.6) scenarios.push('日常主力、批量处理');
  else if (rate && rate >= 20) scenarios.push('复杂推理、高难度编码、关键任务');
  else if (rate && rate >= 5) scenarios.push('中等难度任务、代码审查');
  else scenarios.push('通用对话、常规编码');

  if (name.includes('flash') || name.includes('groq') || name.includes('gptoss')) {
    scenarios.push('快速问答、实时交互');
  }
  if (noteLow.includes('agent') || name.includes('fable') || name.includes('k2.7')) {
    scenarios.push('多步骤 Agent 任务');
  }
  if (name.includes('code') || name.includes('fable') || name.includes('sonnet') || name.includes('mimo')) {
    scenarios.push('代码编写与调试');
  }
  if (noteLow.includes('1m') || noteLow.includes('1024k') || noteLow.includes('256k') || noteLow.includes('200k')) {
    scenarios.push('长文档分析、大上下文任务');
  }
  if (noteLow.includes('免费') && p === 0) {
    scenarios.push('零成本测试、学习用途');
  }

  return { tags, scenarios: scenarios.slice(0, 4) };
}

// 获取模型价格的简短描述（用于详情卡）
function modelPriceShort(m) {
  const p = blendedPriceUsd(m && m.pricing);
  if (p === null) return '未配置';
  if (p === 0) return '免费';
  const cur = curSymbol((m.pricing || {}).currency) || '$';
  const unit = Number(m.pricing.unit) || 1000000;
  const inp = (Number(m.pricing.input) || 0) / unit * 1000000;
  const out = (Number(m.pricing.output) || 0) / unit * 1000000;
  return cur + fmtPriceNum(inp) + ' / ' + cur + fmtPriceNum(out) + ' 每百万 token';
}

function handleUsage(ev) {
  const mid = ev.model_id || 'main';
  const u = ev.usage || {};
  const s = usageState.session[mid] || { prompt: 0, completion: 0, total: 0, requests: 0 };
  s.prompt += Number(u.prompt_tokens) || 0;
  s.completion += Number(u.completion_tokens) || 0;
  s.total += Number(u.total_tokens) || 0;
  s.requests += 1;
  usageState.session[mid] = s;
  saveSessionUsage();
  renderUsageBadge();
  if (!$('#usageModal').hidden) renderUsageModal();
}

// 会话用量按天持久化到 localStorage：刷新页面不清零，跨天自动归零
function usageDayKey() {
  const d = new Date();
  const p = (n) => (n < 10 ? '0' + n : String(n));
  return 'agentstudio_usage_' + d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate());
}
function loadSessionUsage() {
  try {
    // 清掉历史日期的残留，只保留今天的
    const today = usageDayKey();
    const stale = [];
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      if (k && k.startsWith('agentstudio_usage_') && k !== today) stale.push(k);
    }
    stale.forEach((k) => localStorage.removeItem(k));
    const raw = localStorage.getItem(today);
    if (raw) {
      const d = JSON.parse(raw);
      if (d && typeof d === 'object' && !Array.isArray(d)) usageState.session = d;
    }
  } catch (e) { /* localStorage 不可用时退化为内存态 */ }
}
function saveSessionUsage() {
  try { localStorage.setItem(usageDayKey(), JSON.stringify(usageState.session)); }
  catch (e) { /* ignore */ }
}
loadSessionUsage();

function activeModelId() {
  return el.modelSelect.value || '';
}

// 顶栏实时徽标：优先显示余额（若支持），否则显示本次会话 token
function renderUsageBadge() {
  const mid = activeModelId();
  const b = usageState.balances[mid];
  const s = usageState.session[mid] || {};
  const badge = el.usageBadge;
  badge.classList.remove('ok', 'warn', 'danger', 'na');
  if (b && b.supported && b.ok) {
    const sym = curSymbol(b.currency);
    const thr = usageState.thresholds[mid] || 0;
    const belowThr = thr > 0 && Number(b.balance) < Number(thr);
    badge.textContent = '💰 ' + sym + Number(b.balance).toFixed(2);
    // 低于用户阈值 → 直接标红（会被拦截）；否则按内置档位预警
    if (belowThr) badge.classList.add('danger');
    else {
      const low = b.currency === 'USD' ? 2 : 5;
      const mid2 = b.currency === 'USD' ? 10 : 20;
      if (b.balance <= low) badge.classList.add('danger');
      else if (b.balance <= mid2) badge.classList.add('warn');
      else badge.classList.add('ok');
    }
    badge.title = `${mid} 余额 ${sym}${Number(b.balance).toFixed(2)}`
      + (belowThr ? ' · 低于阈值，发送已拦截' : '')
      + ` · 本次会话 ${fmtTokens(s.total)} tok`;
  } else if (b && b.supported && !b.ok) {
    badge.textContent = '⚠️ 查询失败';
    badge.classList.add('warn');
    badge.title = '余额查询失败：' + (b.error || '');
  } else {
    badge.textContent = '🔢 ' + fmtTokens(s.total) + ' tok';
    badge.classList.add('na');
    const t = usageState.totals[mid] || {};
    let estTitle = '';
    if (b && b.pricing && t && (Number(t.total_tokens) || 0) > 0) {
      const cny = estCostCny(t, b.pricing);
      if (cny != null) estTitle = ' · 预估花费 ¥' + Number(cny).toFixed(2);
    }
    badge.title = (b && !b.supported ? '该服务商无余额 API（请在控制台查看）· ' : '') +
      `本次会话 ${fmtTokens(s.total)} tok（提示 ${fmtTokens(s.prompt)} / 补全 ${fmtTokens(s.completion)} / ${s.requests || 0} 次请求）` + estTitle;
  }
}

async function fetchSearchQuota() {
  try {
    const r = await fetch('/api/search/usage');
    usageState.search = await r.json();
  } catch (e) { usageState.search = null; }
}

async function fetchBalances() {
  try {
    const r = await fetch('/api/balance');
    const d = await r.json();
    usageState.balances = {};
    (d.balances || []).forEach((x) => { usageState.balances[x.id] = x; usageState.thresholds[x.id] = x.threshold || 0; });
  } catch (e) { /* ignore */ }
  renderUsageBadge();
  if (!$('#usageModal').hidden) { await fetchSearchQuota(); renderUsageModal(); }
}

async function fetchTotals() {
  try {
    const r = await fetch('/api/usage');
    const d = await r.json();
    usageState.totals = d.usage || {};
  } catch (e) { /* ignore */ }
}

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
  if (usageState.timer) clearInterval(usageState.timer);
  usageState.timer = setInterval(() => { fetchBalances(); }, 30000);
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
    textEl.textContent = `检测到命令执行失败（退出码 ${exitCode}）`;
  }
  el.termDebugBanner.hidden = false;
}

function hideDebugBanner() {
  if (el.termDebugBanner) el.termDebugBanner.hidden = true;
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

// 执行 AI 修复：收集终端错误 → 发送给 AI → AI 分析并应用修复
async function runDebugFix() {
  hideDebugBanner();
  const errorOutput = collectTerminalErrorContext(100);
  if (!errorOutput.trim()) {
    showToast('终端没有输出内容', 'error');
    return;
  }

  const prompt = `终端命令执行失败了，请分析下面的错误输出，找出原因并自动修复：

\`\`\`
${errorOutput.slice(0, 4000)}
\`\`\`

请按以下步骤处理：
1. 分析错误原因，定位到具体文件和代码行
2. 如果能确定修复方案，直接修改对应文件并生成 diff
3. 如果信息不足无法确定，请说明还需要什么信息

项目目录：${state.projectDir || '(未设置)'}`;

  await sendMessage(prompt, null, { debug_fix: true });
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
  timelineItems.push({ ...item, time: Date.now() });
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
    const name = item.type === 'checkpoint' ? 'Checkpoint' : item.name;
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
let fileTreeData = [];
let ftSelectedPath = '';

function loadFileTree() {
  if (!el.fileTree) return;
  el.fileTree.innerHTML = '<div class="ft-loading">加载中…</div>';
  fetch(`/api/fs/tree?project_dir=${encodeURIComponent(state.projectDir)}&depth=3`)
    .then(r => r.json())
    .then(data => {
      if (data.tree) {
        fileTreeData = data.tree;
        renderFileTree();
      } else {
        el.fileTree.innerHTML = `<div class="ft-empty">${data.error || '加载失败'}</div>`;
      }
    })
    .catch(() => {
      el.fileTree.innerHTML = '<div class="ft-empty">加载失败</div>';
    });
}

function renderFileTree() {
  if (!el.fileTree) return;
  if (!fileTreeData || fileTreeData.length === 0) {
    el.fileTree.innerHTML = '<div class="ft-empty">项目目录为空</div>';
    return;
  }
  const html = fileTreeData.map(item => renderTreeNode(item, 0)).join('');
  el.fileTree.innerHTML = html;

  // 绑定点击
  el.fileTree.querySelectorAll('.ft-item').forEach(item => {
    item.onclick = (e) => {
      e.stopPropagation();
      const path = item.dataset.path;
      const isDir = item.dataset.dir === 'true';
      if (isDir) {
        toggleFolder(item);
      } else {
        selectFile(path);
      }
    };
  });
}

function renderTreeNode(node, depth) {
  const isDir = node.dir;
  const hasChildren = isDir && node.children && node.children.length > 0;
  const icon = isDir ? '📁' : getFileIcon(node.name);
  const toggle = isDir ? (hasChildren ? '▸' : '') : '';
  const toggleClass = isDir && !hasChildren ? 'empty' : '';
  const childrenHtml = hasChildren
    ? `<div class="ft-children ${depth < 1 ? 'open' : ''}">${node.children.map(c => renderTreeNode(c, depth + 1)).join('')}</div>`
    : '';
  const selected = ftSelectedPath === node.path ? 'selected' : '';
  return `<div class="ft-node">
    <div class="ft-item ${selected}" data-path="${escapeHtml(node.path)}" data-dir="${isDir}">
      <span class="ft-toggle ${toggleClass}">${toggle}</span>
      <span class="ft-icon">${icon}</span>
      <span class="ft-name" title="${escapeHtml(node.path)}">${escapeHtml(node.name)}</span>
    </div>
    ${childrenHtml}
  </div>`;
}

function getFileIcon(name) {
  const ext = name.split('.').pop().toLowerCase();
  const map = {
    'js': '📜', 'jsx': '⚛️', 'ts': '📘', 'tsx': '⚛️', 'py': '🐍',
    'html': '🌐', 'css': '🎨', 'json': '📋', 'md': '📝', 'txt': '📄',
    'pyc': '⚙️', 'gitignore': '🚫', 'yml': '⚙️', 'yaml': '⚙️',
  };
  return map[ext] || '📄';
}

function toggleFolder(item) {
  const children = item.parentElement.querySelector('.ft-children');
  const toggle = item.querySelector('.ft-toggle');
  if (!children) return;
  if (children.classList.contains('open')) {
    children.classList.remove('open');
    toggle.textContent = '▸';
  } else {
    children.classList.add('open');
    toggle.textContent = '▾';
  }
}

function selectFile(path) {
  ftSelectedPath = path;
  // 更新高亮
  if (el.fileTree) {
    el.fileTree.querySelectorAll('.ft-item').forEach(i => {
      i.classList.toggle('selected', i.dataset.path === path);
    });
  }
  // 预览
  previewFile(path);
}

function renderImages(imgs) {
  if (!imgs || !imgs.length) return '';
  return '<div class="img-block">' + imgs.map((im) => {
    const src = escapeHtml(imageSrc(im));
    const viewHref = escapeHtml(im.url || imageSrc(im));
    const ext = escapeHtml((im.name && im.name.split('.').pop()) || 'png');
    const rawName = (im.prompt || 'image').replace(/[^\w\u4e00-\u9fa5]/g, '_').slice(0, 20) || 'image';
    const filename = escapeHtml(`generated_${rawName}.${ext}`);
    return `<div class="img-card">
      <img src="${src}" alt="" onerror="this.style.display='none'; this.parentNode.querySelector('.img-error').style.display='block';">
      <div class="img-error" style="display:none;">图片加载失败，可点击下方链接查看</div>
      <div class="img-actions">
        <a class="img-btn" href="${src}" download="${filename}" target="_blank" rel="noopener">⬇ 下载</a>
        <a class="img-btn" href="${viewHref}" target="_blank" rel="noopener">查看原图 ↗</a>
      </div>
    </div>`;
  }).join('') + '</div>';
}

// 链接协议白名单：只允许 http(s)、mailto、锚点和相对路径。
// markdown 的 [x](url) 里的 url 由模型/用户输入控制，不校验会有 javascript: 之类的 XSS。
function _safeUrl(u) {
  const s = String(u == null ? '' : u).trim();
  if (!s) return '#';
  if (/^(https?:\/\/|mailto:|#|\/|\.{1,2}\/)/i.test(s)) return s;
  if (/^data:image\/(png|jpe?g|gif|webp);/i.test(s)) return s;
  return '#';
}

function linkifyUrls(html) {
  return html.replace(/(https?:\/\/[^\s<>"{}|\\^`\[\]]+)/g, '<a href="$1" target="_blank" rel="noopener">$1</a>');
}

// 行内元素：粗体 / 斜体 / 删除线 / 行内代码 / 链接 / 自动链接
// 注意：先转义 HTML 再做 Markdown 替换，避免 XSS；链接与代码先占位再还原，
// 防止 linkifyUrls 把已经生成的 <a href="..."> 再链接化一次。
function _mdInline(raw) {
  let s = escapeHtml(String(raw == null ? '' : raw));
  const stash = [];
  const keep = (html) => { stash.push(html); return '\u0000S' + (stash.length - 1) + '\u0000'; };
  s = s.replace(/`([^`]+)`/g, (m, c) => keep('<code class="md-code">' + c + '</code>'));
  s = s.replace(/\[([^\]]*)\]\(([^)\s]+)\)/g, (m, t, u) => keep('<a href="' + _safeUrl(u) + '" target="_blank" rel="noopener">' + t + '</a>'));
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/__([^_]+)__/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^*\w])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  s = s.replace(/(^|[^_\w])_([^_\n]+)_/g, '$1<em>$2</em>');
  s = s.replace(/~~([^~]+)~~/g, '<del>$1</del>');
  s = linkifyUrls(s);
  s = s.replace(/\u0000S(\d+)\u0000/g, (m, i) => stash[Number(i)]);
  return s;
}

function _mdIsBlockStart(l) {
  return /^\s*#{1,6}\s+/.test(l) || /^\s*[-*+]\s+/.test(l) || /^\s*\d+[.)]\s+/.test(l)
    || /^\s*>/.test(l) || /^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(l);
}

function _mdSplitRow(l) {
  return l.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
}

function _mdTable(header, rows) {
  // 复制按钮导出 TSV（制表符分隔），粘贴进 Excel/WPS/文档直接分列成表
  let h = '<div class="md-table-wrap"><button class="md-table-copy-btn" title="复制表格（粘贴到 Excel 可直接分列）">📋</button><table class="md-table"><thead><tr>';
  header.forEach((c) => { h += '<th>' + _mdInline(c) + '</th>'; });
  h += '</tr></thead><tbody>';
  rows.forEach((r) => { h += '<tr>'; r.forEach((c) => { h += '<td>' + _mdInline(c) + '</td>'; }); h += '</tr>'; });
  h += '</tbody></table></div>';
  return h;
}

// 块级元素：标题 / 分割线 / 表格 / 引用 / 有序无序列表 / 段落
function _mdBlocks(str) {
  const lines = String(str).split('\n');
  let html = '';
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const h = line.match(/^\s*(#{1,6})\s+(.*)$/);
    if (h) {
      const lvl = h[1].length;
      html += '<h' + lvl + ' class="md-h md-h' + lvl + '">' + _mdInline(h[2]) + '</h' + lvl + '>';
      i++; continue;
    }
    if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { html += '<hr class="md-hr">'; i++; continue; }
    if (line.indexOf('|') !== -1 && i + 1 < lines.length && lines[i + 1].indexOf('-') !== -1
        && /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(lines[i + 1])) {
      const header = _mdSplitRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].indexOf('|') !== -1 && lines[i].trim()) { rows.push(_mdSplitRow(lines[i])); i++; }
      html += _mdTable(header, rows);
      continue;
    }
    if (/^\s*>/.test(line)) {
      const buf = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) { buf.push(lines[i].replace(/^\s*>\s?/, '')); i++; }
      // AI 的主动提醒（💡 建议 / ⚠️ 风险 / ❗ 注意）单独渲染成醒目卡片，
      // 普通引用仍按常规引用块处理。这样"AI 憋着不说"的建议能真正被用户看到。
      const joined = buf.join('\n').trim();
      const adv = joined.match(/^(💡|⚠️|❗|❗️|❕)/);
      if (adv) {
        const tone = adv[1] === '💡' ? 'tip' : (adv[1] === '⚠️' ? 'warn' : 'alert');
        html += '<div class="md-advice md-advice-' + tone + '"><span class="md-advice-icon">'
          + adv[1] + '</span><div class="md-advice-body">'
          + _mdBlocks(joined.replace(/^(💡|⚠️|❗|❗️|❕)\s*/, ''))
          + '</div></div>';
      } else {
        html += '<blockquote class="md-quote">' + _mdBlocks(joined) + '</blockquote>';
      }
      continue;
    }
    if (/^\s*[-*+]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) { items.push(lines[i].replace(/^\s*[-*+]\s+/, '')); i++; }
      html += '<ul class="md-ul">' + items.map((t) => '<li>' + _mdInline(t) + '</li>').join('') + '</ul>';
      continue;
    }
    if (/^\s*\d+[.)]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) { items.push(lines[i].replace(/^\s*\d+[.)]\s+/, '')); i++; }
      html += '<ol class="md-ol">' + items.map((t) => '<li>' + _mdInline(t) + '</li>').join('') + '</ol>';
      continue;
    }
    if (!line.trim()) { i++; continue; }
    const buf = [];
    while (i < lines.length && lines[i].trim() && !_mdIsBlockStart(lines[i])) { buf.push(lines[i]); i++; }
    if (buf.length) {
      html += '<p class="md-p">' + _mdInline(buf.join('\n')).replace(/\n/g, '<br>') + '</p>';
    } else {
      i++;
    }
  }
  return html;
}

function renderMarkdown(text, msg) {
  if (text == null) return '';
  // 代码块上带上消息时间戳，便于「应用到文件」时反查所属消息（用于推断默认路径）
  const tsAttr = (msg && msg._ts) ? ' data-msg-ts="' + escapeHtml(String(msg._ts)) + '"' : '';
  const segments = String(text).split(/```/);
  let html = '';
  segments.forEach((seg, i) => {
    if (i % 2 === 1) {
      const m = seg.match(/^(\w*)\n?([\s\S]*)$/);
      const lang = m ? m[1] : '';
      const code = m ? m[2] : seg;
      const langLabel = lang ? '<span class="code-lang">' + escapeHtml(lang) + '</span>' : '';
      const wrapperClass = lang ? 'code-block-wrapper has-lang' : 'code-block-wrapper';
      html += '<div class="' + wrapperClass + '"' + tsAttr + '>' + langLabel
        + '<button class="code-copy-btn" title="复制代码">📋</button>'
        + '<button class="code-apply-btn" title="把这段代码写入项目文件">📝 应用</button>'
        + '<pre class="code-block">' + highlightCode(code, lang) + '</pre></div>';
    } else if (seg.length) {
      html += _mdBlocks(seg);
    }
  });
  return html;
}

// ===================== 代码语法高亮（本地实现，不依赖 CDN） =====================
const HL_LANG_ALIAS = {
  js: 'js', jsx: 'js', javascript: 'js', ts: 'js', tsx: 'js', typescript: 'js', mjs: 'js', cjs: 'js',
  json: 'json', jsonc: 'json',
  py: 'py', python: 'py',
  html: 'html', htm: 'html', xml: 'html', vue: 'html', svg: 'html',
  css: 'css', scss: 'css', sass: 'css', less: 'css',
  sh: 'sh', bash: 'sh', shell: 'sh', zsh: 'sh', bat: 'sh', cmd: 'sh', ps1: 'sh', powershell: 'sh',
  java: 'java', kt: 'java', kotlin: 'java',
  go: 'go', golang: 'go',
  rs: 'rs', rust: 'rs',
  sql: 'sql',
  yml: 'yaml', yaml: 'yaml',
};

const HL_KEYWORDS = {
  js: 'const|let|var|function|return|if|else|for|while|do|switch|case|break|continue|new|class|extends|super|this|import|export|from|default|async|await|try|catch|finally|throw|typeof|instanceof|delete|in|of|yield|static|get|set|null|undefined|true|false|NaN|Infinity|void|interface|type|enum|implements|public|private|protected|readonly|as|satisfies|keyof|infer',
  py: 'def|class|return|if|elif|else|for|while|in|not|and|or|is|None|True|False|import|from|as|with|try|except|finally|raise|lambda|global|nonlocal|pass|break|continue|yield|async|await|self|del|assert|print',
  java: 'public|private|protected|class|interface|extends|implements|static|final|void|new|return|if|else|for|while|do|switch|case|break|continue|try|catch|finally|throw|throws|import|package|this|super|null|true|false|abstract|synchronized|instanceof|enum|var|record|sealed',
  go: 'func|package|import|return|if|else|for|range|var|const|type|struct|interface|map|chan|go|defer|select|switch|case|break|continue|fallthrough|nil|true|false|string|int|int64|float64|bool|error|byte|rune',
  rs: 'fn|let|mut|const|static|struct|enum|impl|trait|pub|use|mod|match|if|else|loop|while|for|in|return|break|continue|self|Some|None|Ok|Err|true|false|as|ref|move|crate|dyn|where|async|await',
  sh: 'if|then|else|elif|fi|for|while|do|done|case|esac|function|return|export|local|echo|cd|set|exit|source|alias|npm|npx|node|python|git|cd',
  sql: 'SELECT|FROM|WHERE|INSERT|INTO|VALUES|UPDATE|DELETE|CREATE|TABLE|DROP|ALTER|JOIN|LEFT|RIGHT|INNER|OUTER|ON|GROUP|BY|ORDER|HAVING|LIMIT|OFFSET|AS|AND|OR|NOT|NULL|DISTINCT|COUNT|SUM|AVG|MAX|MIN|INDEX|PRIMARY|KEY|DEFAULT|SET',
  json: 'true|false|null',
  yaml: 'true|false|null|yes|no|on|off',
  css: '',
  html: '',
};

function highlightCode(code, lang) {
  const text = String(code == null ? '' : code);
  const L = HL_LANG_ALIAS[String(lang || '').toLowerCase()] || '';
  const kw = HL_KEYWORDS[L];
  if (!L) return escapeHtml(text);

  const isHashCmt = (L === 'py' || L === 'sh' || L === 'yaml');
  const parts = [];

  if (L === 'html') {
    parts.push('(?<tag><\\/?[A-Za-z][\\w:-]*)');
    parts.push('(?<comment><!--[\\s\\S]*?-->)');
  } else {
    parts.push('(?<comment>\\/\\*[\\s\\S]*?\\*\\/|' + (isHashCmt ? '#[^\\n]*' : '\\/\\/[^\\n]*') + ')');
  }
  if (L === 'css') parts.push('(?<prop>[-a-zA-Z]+(?=\\s*:))');
  parts.push('(?<str>"""[\\s\\S]*?"""|\'\'\'[\\s\\S]*?\'\'\'|`(?:\\\\.|[^`\\\\])*`|"(?:\\\\.|[^"\\\\\\n])*"|\'(?:\\\\.|[^\'\\\\\\n])*\')');
  parts.push('(?<num>\\b0[xXbB][0-9a-fA-F_]+\\b|\\b\\d[\\d_]*(?:\\.\\d+)?(?:[eE][+-]?\\d+)?\\b)');
  if (kw) parts.push('(?<kw>\\b(?:' + kw + ')\\b)');
  parts.push('(?<fn>\\b[A-Za-z_$][\\w$]*(?=\\s*\\())');
  parts.push('(?<op>=>|===|!==|==|!=|<=|>=|&&|\\|\\||[=+\\-*/%<>!&|^~?]+)');

  let re;
  try {
    re = new RegExp(parts.join('|'), L === 'sql' ? 'gi' : 'g');
  } catch (e) {
    return escapeHtml(text);
  }

  let out = '';
  let last = 0;
  let m;
  while ((m = re.exec(text)) !== null) {
    if (m[0].length === 0) { re.lastIndex++; continue; }
    if (m.index > last) out += escapeHtml(text.slice(last, m.index));
    const g = m.groups || {};
    let cls = 'tok-op';
    if (g.tag) cls = 'tok-tag';
    else if (g.comment) cls = 'tok-comment';
    else if (g.prop) cls = 'tok-prop';
    else if (g.str) cls = 'tok-str';
    else if (g.num) cls = 'tok-num';
    else if (g.kw) cls = 'tok-kw';
    else if (g.fn) cls = 'tok-fn';
    out += '<span class="' + cls + '">' + escapeHtml(m[0]) + '</span>';
    last = m.index + m[0].length;
  }
  out += escapeHtml(text.slice(last));
  return out;
}

function fmtInput(obj) {
  try { return JSON.stringify(obj, null, 2); } catch (e) { return String(obj); }
}

// ===================== 对话渲染 =====================
let _scrollRafPending = false;
function scrollBottom() {
  if (_scrollRafPending) return;
  _scrollRafPending = true;
  requestAnimationFrame(() => {
    _scrollRafPending = false;
    if (el.messages) {
      // Smart scroll: only auto-scroll if user is near bottom
      if (_userScrolledUp) {
        // Show "new messages" indicator instead
        const indicator = document.getElementById('newMsgIndicator');
        if (indicator) indicator.hidden = false;
        _hasNewMsgWhileUp = true;
        return;
      }
      el.messages.scrollTop = el.messages.scrollHeight;
    }
  });
}
// ★ 强制滚动到底部（流式结束时使用，确保操作按钮和时间戳可见）
function forceScrollBottom() {
  _userScrolledUp = false;
  _hasNewMsgWhileUp = false;
  const indicator = document.getElementById('newMsgIndicator');
  if (indicator) indicator.hidden = true;
  if (el.messages) {
    const tryScroll = (count) => {
      if (!el.messages || count <= 0) return;
      el.messages.scrollTop = el.messages.scrollHeight;
      requestAnimationFrame(() => tryScroll(count - 1));
    };
    tryScroll(3);
  }
}

// Smart scroll tracking
let _userScrolledUp = false;
let _hasNewMsgWhileUp = false;

function setupSmartScroll() {
  if (!el.messages) return;
  el.messages.addEventListener('scroll', () => {
    const nearBottom = el.messages.scrollHeight - el.messages.scrollTop - el.messages.clientHeight < 60;
    if (!nearBottom && !_userScrolledUp) {
      _userScrolledUp = true;
    } else if (nearBottom && _userScrolledUp) {
      _userScrolledUp = false;
      const indicator = document.getElementById('newMsgIndicator');
      if (indicator) indicator.hidden = true;
      _hasNewMsgWhileUp = false;
    }
  });
}

// 消息操作按钮（复制 / 重新生成 / 分叉）
// 放到气泡【底部】：长回复读完就在手边，不用再翻回顶部
function createMsgActions(msg) {
  const actions = document.createElement('div');
  actions.className = 'msg-actions msg-actions-footer';
  actions.innerHTML = `
    <button class="msg-action-btn" data-act="copy" title="复制回复">📋 复制</button>
    <button class="msg-action-btn" data-act="regen" title="重新生成">🔄 重新生成</button>
    <button class="msg-action-btn" data-act="fork" title="分叉对话：把这条回复之前的内容复制成一个新会话，原对话保持不变（相当于给对话开分支，随时回来）">🌿 分叉</button>
  `;
  actions.querySelector('[data-act="copy"]').onclick = () => {
    navigator.clipboard.writeText(msg.content || '').then(() => showToast('已复制到剪贴板', 'ok'));
  };
  // ★ 索引在"点击时"再求值：行会被 renderAll 复用，渲染时捕获的 msgIndex
  //   在插入/删除消息后会过期，导致"重新生成/分叉"作用到别的消息上。
  actions.querySelector('[data-act="regen"]').onclick = () => {
    const i = state.messages.indexOf(msg);
    if (i >= 0) regenerateMessage(i);
  };
  actions.querySelector('[data-act="fork"]').onclick = () => {
    const i = state.messages.indexOf(msg);
    if (i >= 0) forkConversation(i);
  };
  return actions;
}

function buildRow(msg) {
  const row = document.createElement('div');
  row.className = 'msg-row ' + (msg.role === 'user' ? 'user' : (msg.role === 'queued' ? 'queued' : 'assistant'));
  // 隐藏行（如 role:'tool' 的原始结果）：保留行对象但完全不占位。
  // 这样 _rowOf 映射、行复用判据、_histCount 计数都不用动，风险最小。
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
    bubble.className = 'msg-bubble';
    row.appendChild(bubble);
    const content = document.createElement('div');
    content.className = 'bubble-content';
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
  if (state._histCount) state._histCount += 1;
  return row;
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
    turn = [];
  };
  for (let i = 0; i < msgs.length; i += 1) {
    const m = msgs[i];
    if (!m) continue;
    if (m.role === 'user') { flushTurn(); continue; }
    if (m.role === 'assistant') turn.push(m);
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
  // ★ 默认折叠：用户一般只看结果，工具的输入/输出细节想看再点开。
  //   展开状态记录在 msg._toolsExpanded（key 用稳定的 tool_id），流式重渲染不丢失。
  const key = String(t.tool_id || (t.name + '_' + (msg ? (msg.tools || []).indexOf(t) : 0)));
  const expanded = !!((msg && msg._toolsExpanded) || {})[key];
  const collapsedCls = expanded ? '' : ' tool-collapsed';
  const ts = (msg && msg._ts) ? msg._ts : '';
  return `<div class="tool-block tool-${t.status || 'done'}${collapsedCls}" data-tool-id="${toolId}" data-tool-key="${escapeHtml(key)}" data-tool-ts="${escapeHtml(ts)}">
    <div class="tool-header" data-toggle="tool">
      <span class="tool-status-icon">${statusIcon}</span>
      <span class="tool-name">🔧 ${escapeHtml(t.name)}</span>
      ${summary ? '<span class="tool-summary">' + escapeHtml(summary) + '</span>' : ''}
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
  const _page = state._histPage || (state._histPage = 80);
  const _total = state.messages.length;
  if (!state._histCount || state._histCount <= 0) {
    state._histCount = Math.min(_page, _total);
  }
  if (state._histCount > _total) state._histCount = _total;
  const _start = Math.max(0, _total - state._histCount);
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
  const total = state.messages.length;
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

async function sendMessage(text, images, opts) {
  text = (text || '').trim();
  if (!text && (!images || !images.length)) return;

  // 如果正在运行，加入队列
  if (state.streaming) {
    const queued = { text, images: images ? images.map(i => ({...i})) : [], opts };
    messageQueue.push(queued);
    const qMsg = { role: 'queued', content: text, queue_pos: messageQueue.length };
    state.messages.push(qMsg);
    _appendMessageRow(qMsg);   // 只追加本行，不再全量重建
    scrollBottom();
    return;
  }

  // 余额低于阈值 → 客户端预拦截
  const blk = checkBalanceBlock(activeModelId());
  if (blk) { showBalanceBlock(blk); return; }

  // 流代数：本次 sendMessage 的唯一标识。
  // 如果 processNextQueued 启动了新的 sendMessage，_streamGen 会自增，
  // 旧 sendMessage 末尾的 finishStream 调用会被跳过，避免竞态条件。
  state.streaming = true;
  _lastRenderedContent = '';
  state.aborting = false;
  state.turnId = null;   // 新一轮开始：旧 turn 作废，等 conv_created 下发新的
  el.btnSend.disabled = true;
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
function connectNotifications() {
  if (window._notifyES) return;
  try {
    const es = new EventSource('/api/notifications');
    window._notifyES = es;
    es.onmessage = (e) => {
      try {
        const ev = JSON.parse(e.data);
        if (ev && ev.type === 'background_done') handleBackgroundDone(ev);
      } catch (_) { /* ignore malformed */ }
    };
    es.onerror = () => { /* 浏览器会自动重连，无需处理 */ };
  } catch (_) { /* EventSource 不可用时静默降级 */ }
}

function handleBackgroundDone(ev) {
  try { startDoneBlink('✅'); } catch (_) {}
  try { playDoneBeep(false); } catch (_) {}
  const sum = (ev.summary || '').trim();
  const fromPhone = ev.via === 'wechat';
  // 来源标签：手机侧跑完的要说清"是手机上那条"，否则用户不知道这条通知指哪来的
  const label = fromPhone ? `📱 ${ev.source || '手机'}跑完了` : '✅ 后台任务完成';
  showToast(`${label}${sum ? '：' + sum.slice(0, 80) : ''}`, 'success');
  // 无论是不是当前会话，都要刷新列表 —— 手机侧新建的会话得立刻出现，
  // 不然用户得手动刷新页面才能看见（2026-09-16 反馈）。
  try { refreshConvList(); } catch (_) {}
  // 手机侧那条可能属于别的项目，当前列表刷不出来 → 单独把它取回来并给出跳转
  if (fromPhone) {
    try { announcePhoneConversation(ev); } catch (_) {}
  }
  // 完成的正是当前会话，且当前不在流式输出 → 刷新载入结果；否则仅提示，避免打断前台
  if (ev.conversation_id === state.convId && !state.streaming) {
    loadConversation(ev.conversation_id);
  }
}

// ===================== Tab 行内补全（本地轻量版） =====================
// 输入框停顿 → 廉价模型预测续写 → 灰色幽灵文本 → Tab 采用 / Esc 取消
let _ghostTimer = null;
let _ghostText = '';
let _ghostSeq = 0;

function clearGhost() {
  _ghostText = '';
  if (el.ghostSuggest) el.ghostSuggest.textContent = '';
  if (el.ghostHint) el.ghostHint.hidden = true;
}

function renderGhost() {
  if (!el.ghostSuggest) return;
  if (!_ghostText) { clearGhost(); return; }
  const typed = document.createElement('span');
  typed.className = 'ghost-typed';
  typed.textContent = el.input.value;
  const tail = document.createElement('span');
  tail.textContent = _ghostText;
  el.ghostSuggest.textContent = '';
  el.ghostSuggest.appendChild(typed);
  el.ghostSuggest.appendChild(tail);
  el.ghostSuggest.scrollTop = el.input.scrollTop;
  if (el.ghostHint) el.ghostHint.hidden = false;
}

async function fetchGhost() {
  if (!state.tabComplete) return;
  const v = el.input.value;
  if (v.trim().length < 8) return;          // 太短不预测，省请求
  if (v.startsWith('/')) return;             // 斜杠命令走自己的下拉
  if (!el.mentionDropdown.hidden || !el.slashDropdown.hidden) return;
  const mySeq = ++_ghostSeq;
  try {
    const r = await fetch('/api/complete', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: v }),
    });
    const d = await r.json();
    if (mySeq !== _ghostSeq) return;         // 已有更新的请求
    const c = (d.completion || '').replace(/\r/g, '');
    if (!c) return;
    if (el.input.value !== v) return;        // 用户又改了文本，丢弃
    _ghostText = c;
    renderGhost();
  } catch (_) { /* 静默失败，绝不打扰输入 */ }
}

function setupTabCompletion() {
  if (!el.input || !el.ghostSuggest) return;
  // 读取开关（设置里可关）
  try {
    fetch('/api/config').then((r) => r.json()).then((cfg) => {
      const tc = cfg && cfg.tab_complete ? cfg.tab_complete.enabled !== false : true;
      state.tabComplete = !!tc;
    }).catch(() => {});
  } catch (_) {}
  el.input.addEventListener('input', () => {
    clearGhost();
    if (_ghostTimer) clearTimeout(_ghostTimer);
    if (!state.tabComplete) return;
    _ghostTimer = setTimeout(fetchGhost, 800);   // 停顿 0.8s 才请求
  });
  el.input.addEventListener('scroll', () => {
    if (el.ghostSuggest) el.ghostSuggest.scrollTop = el.input.scrollTop;
  });
  el.input.addEventListener('keydown', (e) => {
    if (e.key === 'Tab' && _ghostText) {
      e.preventDefault();
      const ta = el.input;
      const s = ta.selectionStart, en = ta.selectionEnd;
      const v = ta.value;
      ta.value = v.slice(0, s) + _ghostText + v.slice(en);
      const pos = s + _ghostText.length;
      ta.selectionStart = ta.selectionEnd = pos;
      clearGhost();
      try { ta.dispatchEvent(new Event('input', { bubbles: true })); } catch (_) {}
      ta.selectionStart = ta.selectionEnd = pos;
      return;
    }
    if (e.key === 'Escape' && _ghostText) { e.preventDefault(); clearGhost(); }
  });
}

function handleEvent(ev) {
  const m = state.activeMsg;
  switch (ev.type) {
    case 'conv_created':
      // 会话 id 第一时间下发，便于立即中止（新建会话也能立刻停止）
      // turn_id 同时记录：停止时只中止自己这一轮，多标签同会话互不干扰
      if (ev.conversation_id) { state.convId = ev.conversation_id; refreshConvList(); }
      state.turnId = ev.turn_id || null;
      break;
    case 'background_started':
      // 后台任务已转入独立线程：记录 task_id，状态栏提示，UI 不阻塞
      if (ev.task_id) { window._bgTaskId = ev.task_id; }
      setStatus('🚀 后台运行中…（可继续聊天）', 'thinking');
      break;
    case 'text':
      clearTimeout(window._toolDoneTimer);
      setStatus('✍️ 正在回复…', 'writing');
      if (m) {
        m.content += ev.text;
        m._phase = 'writing';
        // 流式文本：增量更新内容区，不重建整个气泡
        updateActiveContent();
      }
      break;
    case 'thinking':
      clearTimeout(window._toolDoneTimer);
      if (m) {
        m.thinking += ev.text;
        if (!m._phase || m._phase === 'thinking') m._phase = 'thinking';
        // 思考内容也用增量更新（只更新思考块）
        updateActiveThinking();
      }
      setStatus(formatThinkingStatus(m ? m.thinking : ''), 'thinking');
      break;
    case 'narr_break':
      // 后端在一轮叙述说完、工具开始前打的切分点：把此刻的正文长度记下来，
      // 渲染时照它把正文切开，让「说明 → 这次动作」交错排布。
      if (m) {
        m._narrBreaks = m._narrBreaks || [];
        m._narrBreaks.push({ len: (m.content || '').length, tids: ev.tool_ids || [] });
      }
      break;
    case 'tool': {
      if (ev.status === 'running') {
        // 新工具开始：清除之前的"工具完成"定时器
        clearTimeout(window._toolDoneTimer);
        setStatus(formatToolStatus(ev), 'tool');
        if (m) m._phase = 'working';
        // Bash工具：终端面板显示命令
        if (ev.name === 'Bash' && ev.input && ev.input.command) {
          appendTerminalCommand(ev.input.command);
          setTerminalStatus('running', '运行中…');
        }
        // 时间线
        addTimelineItem({
          name: ev.name,
          status: 'running',
          tool_id: ev.tool_id,
          detail: formatToolDetail(ev),
        });
      }
      else if (ev.status === 'done') {
        // 工具完成：短暂显示完成状态，然后切回"思考中"（等待下一轮LLM生成）
        // 避免底部"工具完成"和气泡"正在生成"状态不一致
        setStatus('✅ 工具执行完成', 'done');
        clearTimeout(window._toolDoneTimer);
        window._toolDoneTimer = setTimeout(() => {
          if (state.streaming) {
            setStatus('🤔 模型思考中…', 'thinking');
          }
        }, 800);
        // 同时把气泡 phase 切回 thinking，等待下一轮输出
        if (m && m._phase === 'working') {
          m._phase = 'thinking';
          try { renderActive(); } catch (e) { /* ignore */ }
        }
        // Bash工具：终端面板显示输出
        if (ev.name === 'Bash' && ev.output) {
          const out = String(ev.output);
          const lines = out.split('\n').filter(l => l.trim());
          lines.forEach(line => appendTerminalOutput(line));
          setTerminalStatus('done', '已完成');
        }
        // 时间线
        updateTimelineItem(ev.tool_id, { status: 'done', detail: formatToolResult(ev) });
      }
      else if (ev.status === 'denied') {
        setStatus('⛔ 工具已拒绝', 'stopped');
        if (ev.name === 'Bash') {
          setTerminalStatus('error', '已拒绝');
        }
        // 时间线
        updateTimelineItem(ev.tool_id, { status: 'denied', detail: '用户拒绝' });
      }
      if (!m) break;
      m.activities = m.activities || [];
      m.files = m.files || {};
      const tid = ev.tool_id || (ev.name + '_' + (m.tools.length));
      // 工具详情块（已完成时展示完整输出）
      let t = m.tools.find((x) => x.tool_id === tid) || null;
      if (!t) { t = { tool_id: tid, name: ev.name, input: ev.input, status: ev.status, output: '' }; m.tools.push(t); }
      else { t.status = ev.status; if (ev.output != null) t.output = ev.output; if (ev.input) t.input = ev.input; }
      // 实时活动条目（带加载图标）
      let a = m.activities.find((x) => x.tool_id === tid) || null;
      if (!a) { a = { tool_id: tid, name: ev.name, input: ev.input || {}, status: ev.status, output: '' }; m.activities.push(a); }
      else { a.status = ev.status; if (ev.output != null) a.output = ev.output; if (ev.input) a.input = ev.input; }
      // 解析 Edit 影响的行数（工具输出形如“影响 3→5 行”）
      if (ev.name === 'Edit' && ev.output) {
        const out = String(ev.output);
        const mm = out.match(/影响\s*(\d+)\s*→\s*(\d+)\s*行/);
        const diffMm = out.match(/行数变化：([+-]?\d+)\s*行/);
        if (mm) {
          a.lineInfo = mm[1] + '→' + mm[2];
          if (diffMm) a.lineDiff = diffMm[1];
        }
      }
      // 右侧面板：把本轮 Read/Edit/Bash 创建/操作、Glob/Grep 命中的文件路径都列出来
      updateFilesFromTool(m, ev, a, tid);
      try { renderActive(); } catch (e) { /* ignore */ }
      break;
    }
    case 'image':
      setStatus('🎨 正在生成图片…', 'tool');
      if (m) { m.images.push({ url: ev.url, data: ev.data }); try { renderActive(); } catch (e) { /* ignore */ } }
      break;
    case 'permission_request':
      // 检查白名单，命中则自动允许
      if (checkPermWhitelist(ev)) {
        // 修复: 添加 .catch() 错误处理
        fetch('/api/permission', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ perm_id: ev.perm_id, decision: 'allow' }),
        }).catch((e) => { console.error('自动授权失败:', e); });
        break;
      }
      setStatus('⏳ 等待你授权…', 'tool');
      startDoneBlink('🔑');
      playDoneBeep(true);
      showPermission(ev);
      break;
    case 'diff_ready':
      // 收到新的 diff 记录（保持 pending 状态，等用户审查）
      if (ev.diff) {
        addDiff(ev.diff);
        // 同时添加到消息对象以便内联渲染
        if (m) {
          m._diffs = m._diffs || [];
          m._diffs.push(ev.diff);
          // 同步更新右侧"打开的文件"面板：写入 diff 行数与 diffId
          if (m.files && ev.diff.file_path) {
            const p = normalizePath(ev.diff.file_path);
            const stats = ev.diff.stats || {};
            setFileEntry(m.files, p, 'edit', 'done', null, null, {
              id: ev.diff.id,
              additions: stats.additions,
              deletions: stats.deletions
            });
          }
          try { renderActive(); } catch (e) { /* ignore */ }
        }
        // 编辑后自动 Lint 检查
        if (ev.diff.file_path) {
          autoLintFile(ev.diff.file_path, m);
        }
      }
      break;
    case 'plan_ready':
      // Agent 提交了实施计划，等待用户审批
      setStatus('📋 等待计划审批…', 'tool');
      showPlan(ev);
      break;
    case 'todo_update':
      // Agent 更新了任务列表
      state.todos = ev.todos || [];
      renderTodos();
      // 同时更新消息对象以便内联渲染
      if (m) {
        m._todos = ev.todos || [];
        try { renderActive(); } catch (e) { /* ignore */ }
      }
      break;
    case 'checkpoint_created':
      // checkpoint 创建记录
      addTimelineItem({
        type: 'checkpoint',
        name: 'Checkpoint',
        label: ev.label || '快照已创建',
        checkpoint_id: ev.checkpoint_id,
      });
      break;
    case 'bash_output':
      // 终端流式输出
      if (ev.line && ev.line.trim()) {
        appendTerminalOutput(ev.line);
      }
      if (ev.is_end) {
        const code = ev.exit_code;
        if (code === 0) {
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
      } else if (ev.line && !ev.is_end) {
        // 命令开始有输出时，隐藏上一次的错误提示条
        hideDebugBanner();
      }
      break;
    case 'error':
      setStatus('❌ 出错了', 'error');
      startDoneBlink('❌');
      playDoneBeep(true);
      state.streaming = false;
      state.aborting = false;
      state._streamEnded = true;
      el.btnSend.disabled = false;
      el.btnAbort.hidden = true;
      el.btnAbort.classList.remove('btn-continue');
      if (m) {
        m._phase = 'error';
        m._error = true;
        // Show user-friendly error message with retry hint
        const errHint = ev.message.includes('timeout') || ev.message.includes('Timeout')
          ? '（模型响应超时，请重试或切换模型）'
          : ev.message.includes('Connection') || ev.message.includes('ConnectionError')
          ? '（网络连接失败，请检查网络后重试）'
          : '';
        m.content += `\n\n❌ ${ev.message}${errHint ? '\n\n💡 ' + errHint : ''}`;
        try { renderActive(); } catch (e) { /* ignore */ }
        try { _finalizeBubbleStatus(state.activeRow, 'error'); } catch (e) { /* ignore */ }
      }
      break;
    case 'preview_url': {
      // ★ AI 启动 dev server 后自动把地址填进预览面板并加载
      const pvInput = document.getElementById('previewUrl');
      const pvFrame = document.getElementById('previewFrame');
      const pvEmpty = document.getElementById('previewEmpty');
      if (pvInput && ev.url) {
        pvInput.value = ev.url;
        try { localStorage.setItem('agentstudio_preview_url', ev.url); } catch (e) { /* ignore */ }
        if (pvEmpty) pvEmpty.hidden = true;
        if (pvFrame) { pvFrame.hidden = false; pvFrame.src = ev.url; }
        showToast('🌐 检测到本地服务 ' + ev.url + '，已在预览面板打开', 'ok');
      }
      break;
    }
    case 'turn_usage': {
      // ★ 单条任务成本：任务结束时后端汇总本轮全部请求的 token，
      //   直接显示在气泡底部，让用户清楚"这一条烧了多少"。
      if (m) {
        const p = Number(ev.prompt_tokens) || 0;
        const c = Number(ev.completion_tokens) || 0;
        const hit = Number(ev.cache_hit_tokens) || 0;
        if (p || c) {
          const b = usageState.balances[ev.model_id || activeModelId()];
          let costTxt = '';
          // 优先用后端下发的权威人民币成本（与成本上限提示、trace 同源，
          // 已按"缓存命中/未命中"分档计价），旧字段缺失时回退到前端估算。
          if (ev.cost_cny != null) {
            costTxt = ' · 约 ¥' + Number(ev.cost_cny).toFixed(2);
          } else if (b && b.pricing) {
            const cost = estCost({ prompt_tokens: p, completion_tokens: c }, b.pricing);
            if (cost != null) {
              costTxt = ' · 约 ' + curSymbol(b.pricing.currency) + cost.toFixed(4);
            }
          }
          // 缓存命中率：Agent 每轮重发相同前缀，命中率就是省钱率（DeepSeek 命中价约为全价 1/30）。
          let hitTxt = '';
          if (hit > 0 && p > 0) {
            const pct = Math.round((hit / p) * 100);
            hitTxt = ' · 缓存命中 ' + pct + '%（' + fmtTokens(hit) + ' token 走了低价档）';
          }
          m._turnUsage = {
            prompt: p, completion: c,
            text: '📊 本条任务消耗：输入 ' + fmtTokens(p) + ' + 输出 ' + fmtTokens(c)
              + ' token（' + fmtTokens(p + c) + ' 合计）' + costTxt + hitTxt,
          };
          try { renderActive(); } catch (e) { /* ignore */ }
        }
      }
      break;
    }
    case 'notice':
      // ★ 修复：notice（Lint 警告等）不再直接拼入 m.content，
      //   否则 done 事件覆盖 content 时虽然能清除，但流式过程中用户会看到
      //   这些提示混在正文里；且如果覆盖逻辑有变就可能泄漏到最终输出。
      //   改为存入 _notices 数组，由 buildInner 在工具列表下方单独渲染。
      if (m) {
        m._notices = m._notices || [];
        m._notices.push(ev.text);
        try { renderActive(); } catch (e) { /* ignore */ }
      }
      break;
    case 'aborted':
      setStatus('⏹ 已停止', 'stopped');
      if (m) { m._phase = 'stopped'; m._stopped = true; if (!m.content) m.content = '⏹ 已停止生成'; else m.content += '\n\n⏹ 已停止生成'; try { renderActive(); } catch (e) { /* ignore */ } }
      break;
    case 'saved':
      if (ev.conversation_id) { state.convId = ev.conversation_id; refreshConvList(); }
      break;
    case 'usage':
      handleUsage(ev);
      break;
    case 'stream_end':
      // 后端明确通知流结束。设置标记并触发 finishStream（确保滚动和状态清理）
      state._streamEnded = true;
      setTimeout(() => { if (!state.streaming) finishStream(); }, 50);
      updateTokenCounter();   // 回合结束：本回合消息已收全，刷新上下文占用
      // DSH Trace：运行结束后若轨迹面板打开则自动刷新列表
      if (!document.getElementById('traceModal').hidden) {
        setTimeout(refreshTraceList, 300);
      }
      break;
    case 'done':
      // 后端 agent 循环完成，立即标记为 done
      // ★ 先清理仍卡在 running 的文件条目，避免"打开的文件"面板永久转圈
      if (m && m.files) {
        Object.values(m.files).forEach(f => { if (f.status === 'running') f.status = 'done'; });
      }
      // ★ 检测是否因为达到最大执行轮次而结束（注意与软截止期"即将用尽"区分）
      const turnsExhausted = m && m._notices && m._notices.some(n => /已达到最大执行轮次/.test(n));
      if (turnsExhausted) {
        m._turnsExhausted = true;
        m._stopped = true;
        setStatus('⏳ 执行轮次已用尽，可发送「继续」继续', 'stopped');
      } else {
        // ★ 先更新底部状态栏，再渲染气泡（防止 renderActive 抛异常导致状态栏不更新）
        setStatus('✅ 已回答完成', 'done');
      }
      if (m) {
        m._phase = turnsExhausted ? 'exhausted' : 'done';
        // ★ 关键修复：done 事件携带模型完整最终文本，始终作为权威来源同步到 content。
        //   原来只有 m.content 为空时才用 ev.text，但此时 content 已包含 notice/初始文本，
        //   导致最终回复被丢弃。现在无条件覆盖，保证用户一定看到完整回答。
        if (ev.text) {
          m.content = ev.text;
        }
        // 最终兜底：后端 _force_summary 也失败时，前端显示简短提示
        if (!m.content) {
          const count = (m.tools || []).length;
          m.content = count
            ? `AI 执行了 ${count} 项操作但未能生成文字总结。可以在下方继续追问了解详情。`
            : '（已完成处理）';
        }
        // 全量重建气泡，确保状态栏从"正在生成回答"切换为"回答完成"
        try { renderActive(); } catch (e) { console.error('renderActive in done:', e); }
        // ★ 显式更新气泡状态栏（防止 renderActive 中 buildRow 出错时状态不更新）
        try { _finalizeBubbleStatus(state.activeRow, m._phase); } catch (e) { /* ignore */ }
      }
      // ★ 完成提醒：页面不在前台时闪烁标题 + 提示音，切回来就能发现
      startDoneBlink('✅');
      playDoneBeep(false);
      // ★ 延迟安全网：300ms 后修复任何卡住的气泡状态并滚动到底
      setTimeout(() => { _fixAllStuckBubbles(m && m._phase ? m._phase : 'done'); forceScrollBottom(); }, 300);
      // ★ 二次滚动：1000ms 后再滚一次（Markdown 渲染/代码高亮可能延迟完成）
      setTimeout(() => { forceScrollBottom(); }, 1000);
      // ★ 三次滚动：2000ms 后最终确认
      setTimeout(() => { forceScrollBottom(); }, 2000);
      break;
  }
}

function renderActive() {
  if (!state.activeMsg) { scrollBottom(); return; }

  // ★ 如果 activeRow 已脱离 DOM（renderAll 重建过），查映射表重新定位
  // （旧实现用 children[idx]，welcome 常驻 children[0] 会导致索引偏移 1）
  if (state.activeRow && !state.activeRow.isConnected) {
    const r = _rowOf.get(state.activeMsg);
    state.activeRow = (r && r.isConnected) ? r : null;
  }

  if (state.activeRow) {
    // 重建整行（气泡 + 右侧文件面板），保证活动列表与文件面板随事件实时刷新
    const fresh = _makeRow(state.activeMsg);
    state.activeRow.replaceWith(fresh);
    state.activeRow = fresh;
    state.activeBubble = fresh.querySelector('.bubble-content');
  } else {
    // activeRow 不存在或未找到，直接追加新行
    const fresh = _makeRow(state.activeMsg);
    el.messages.appendChild(fresh);
    state.activeRow = fresh;
    state.activeBubble = fresh.querySelector('.bubble-content');
  }
  // 同步更新右侧文件面板
  if (state.activeMsg.files) {
    updateFilePanel(state.activeMsg.files);
  }
  scrollBottom();
}

// 增量更新：流式文本时只更新内容区，不重建整个气泡（性能优化）
let _contentRafPending = false;
let _contentDirty = false;
let _thinkingDirty = false;
// Markdown + 语法高亮是整篇重解析，较长回复每帧都跑会卡，限制最小重绘间隔
const CONTENT_MIN_INTERVAL_MS = 70;
let _lastContentRenderAt = 0;
let _lastRenderedContent = '';

// 流式重绘间隔：内容越长，单帧 Markdown 解析越贵，间隔从 70ms 线性放大到 320ms。
// 短回复保持 70ms 的跟手感，长回复牺牲一点实时性换流畅度。
function _contentIntervalMs(len) {
  if (len <= 4000) return CONTENT_MIN_INTERVAL_MS;
  if (len >= 60000) return 320;
  return Math.round(CONTENT_MIN_INTERVAL_MS + (len - 4000) / (60000 - 4000) * 250);
}

function updateActiveContent() {
  _contentDirty = true;
  _scheduleActiveUpdate();
}

function updateActiveThinking() {
  _thinkingDirty = true;
  _scheduleActiveUpdate();
}

function _scheduleActiveUpdate() {
  if (_contentRafPending) return;
  _contentRafPending = true;
  requestAnimationFrame(() => {
    _contentRafPending = false;
    // ★ 如果流已结束或状态已清空，不更新（防止覆盖 finishStream 的 done 状态）
    if (!state.streaming || !state.activeRow || !state.activeMsg) return;

    // ★ 如果 activeRow 已脱离 DOM，跳过增量更新（renderActive 会处理全量重建）
    if (!state.activeRow.isConnected) return;

    // 更新内容区（时间节流：MD + 高亮全量重解析较贵，限制最小重绘间隔）
    if (_contentDirty) {
      const now = (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now();
      // ★ 只重绘"最后一个切分点之后"的正文段：它前面的工具卡片/叙述段是稳定的，
      //   每帧重写会把它们一起推倒重建（也会丢卡片内部的展开态与滚动位置）。
      const content = _narrTail(state.activeMsg);
      // 间隔随内容长度放大：Markdown 全量重解析是 O(n)，长回复若仍按 70ms 重绘会明显卡顿
      const wait = _contentIntervalMs(content.length) - (now - _lastContentRenderAt);
      if (wait > 0) {
        // 未到最小间隔则推迟；思考块等其余更新照常往下走
        setTimeout(_scheduleActiveUpdate, wait);
      } else {
        _contentDirty = false;
        if (content !== _lastRenderedContent) {
          _lastRenderedContent = content;
          _lastContentRenderAt = now;
          const contentEl = state.activeRow.querySelector('.msg-content');
          if (contentEl) {
            contentEl.innerHTML = renderMarkdown(content);
          } else {
            // ★ 没有 msg-content 说明气泡还是"思考中"占位符状态
            // （showThinkingPlaceholder 替换了整个 bubble-content）
            // 需要全量重建气泡才能正确显示内容
            try { renderActive(); } catch (e) { /* ignore */ }
            return;
          }
        }
      }
    }

    // 更新思考块（增量更新，保留折叠状态）
    if (_thinkingDirty) {
      _thinkingDirty = false;
      const thinkBlock = state.activeRow.querySelector('.think-block');
      if (thinkBlock) {
        // 移除进入动画类（只播放一次）
        thinkBlock.classList.remove('_entering');
        // 只更新 body 文本和 snippet，不重建整个块
        const bodyEl = thinkBlock.querySelector('.think-body');
        if (bodyEl) {
          const newThinking = state.activeMsg.thinking || '';
          if (bodyEl.textContent !== newThinking) {
            bodyEl.textContent = newThinking;
          }
        }
        const snippetEl = thinkBlock.querySelector('.think-snippet');
        if (snippetEl) {
          snippetEl.textContent = truncate(state.activeMsg.thinking || '', 80);
        }
        // 状态过渡：thinking → done 时切换类名
        const isThinking = state.activeMsg._phase === 'thinking';
        const wasActive = thinkBlock.classList.contains('think-active');
        if (isThinking && !wasActive) {
          thinkBlock.classList.remove('think-done');
          thinkBlock.classList.add('think-active');
        } else if (!isThinking && wasActive) {
          thinkBlock.classList.remove('think-active');
          thinkBlock.classList.add('think-done');
          // 切换图标
          const iconEl = thinkBlock.querySelector('.think-icon');
          if (iconEl) iconEl.textContent = '💭';
          const labelEl = thinkBlock.querySelector('.think-label');
          if (labelEl) labelEl.textContent = '思考过程';
        }
      } else if (state.activeMsg.thinking) {
        // 思考块不存在时，全量重建（首次出现）
        try { renderActive(); } catch (e) { /* ignore */ }
        return;
      }
    }

    // 更新状态栏文本
    const statusTextEl = state.activeRow.querySelector('.bubble-status-text');
    if (statusTextEl) {
      const phase = state.activeMsg._phase || 'thinking';
      if (phase === 'writing') {
        statusTextEl.textContent = '正在生成回答…';
      } else if (phase === 'thinking') {
        statusTextEl.textContent = 'AI 正在思考…';
      } else if (phase === 'done') {
        statusTextEl.textContent = '回答完成';
        // 同步更新徽章
        const badgeEl = state.activeRow.querySelector('.bubble-status-badge');
        if (badgeEl) {
          badgeEl.textContent = '已完成';
          badgeEl.className = 'bubble-status-badge badge-done';
        }
        // 更新图标
        const iconEl = state.activeRow.querySelector('.bubble-status-icon');
        if (iconEl) iconEl.innerHTML = '✓';
        // 更新状态栏 class
        const barEl = state.activeRow.querySelector('.bubble-status-bar');
        if (barEl) barEl.className = 'bubble-status-bar done';
      } else if (phase === 'stopped') {
        statusTextEl.textContent = '已停止生成';
        const barEl = state.activeRow.querySelector('.bubble-status-bar');
        if (barEl) barEl.className = 'bubble-status-bar stopped';
      } else if (phase === 'exhausted') {
        statusTextEl.textContent = '执行轮次已用尽';
        const badgeEl = state.activeRow.querySelector('.bubble-status-badge');
        if (badgeEl) { badgeEl.textContent = '可继续'; badgeEl.className = 'bubble-status-badge badge-stopped'; }
        const iconEl = state.activeRow.querySelector('.bubble-status-icon');
        if (iconEl) iconEl.innerHTML = '⏳';
        const barEl = state.activeRow.querySelector('.bubble-status-bar');
        if (barEl) barEl.className = 'bubble-status-bar exhausted';
      }
    }

    scrollBottom();
  });
}
// 「还没归入任何轮次」的实时正文（最后一个切分点之后的部分）。
// 流式增量更新只重绘这一段，所以它前面的工具卡片不会被反复重建。
function _narrTail(msg) {
  const content = msg.content || '';
  const breaks = Array.isArray(msg._narrBreaks) ? msg._narrBreaks : [];
  if (!breaks.length) return content;
  let last = 0;
  for (let i = 0; i < breaks.length; i += 1) {
    const n = Number(breaks[i] && breaks[i].len) || 0;
    if (n > last) last = n;
  }
  return content.slice(Math.min(last, content.length));
}

// ---------- 跨块表格续接 ----------
// 模型经常在表格中途插一次工具调用（表头写一半 → Skill/Bash → 表格后半），
// 切分点把正文劈开、各片段独立渲染，表格就碎了（用户看到的是一行行裸管道符）。
// 下面三个判定 + 一个就地拼接函数，在渲染前把被切开的表格拼回一块。

// 表格数据行：含 | 且不是分隔行/空白行
function _mdIsRowLine(l) {
  const s = String(l == null ? '' : l).trim();
  return s.length > 0 && s.indexOf('|') !== -1 && !/^[|\s:-]+$/.test(s);
}
// 表头下的分隔行，如 |---|---|（与 _mdBlocks 里的表格判定保持一致）
function _mdIsSepLine(l) {
  const s = String(l == null ? '' : l);
  return /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(s) && s.indexOf('|') !== -1;
}

// 文本是否以「还没写完的表格块」结尾。是则返回 {start, needSep}，否则 null。
// needSep=false：表头+分隔行已写好（可能已有数据行），等下一块的续行；
// needSep=true ：表头刚写完、分隔行还没出现，等下一块的分隔行。
function _openTableAt(text) {
  const s = String(text == null ? '' : text);
  const fences = s.match(/```/g);
  if (fences && fences.length % 2 === 1) return null;   // 停在代码块里，表格判定不适用
  const lines = s.split('\n');
  let end = lines.length - 1;
  while (end >= 0 && !lines[end].trim()) end -= 1;      // 跳过末尾空行
  if (end < 0) return null;
  if (_mdIsSepLine(lines[end])) {
    // 表头+分隔行、还没有数据行
    return (end >= 1 && _mdIsRowLine(lines[end - 1])) ? { start: end - 1, needSep: false } : null;
  }
  if (!_mdIsRowLine(lines[end])) return null;
  let start = end;
  while (start >= 1 && _mdIsRowLine(lines[start - 1])) start -= 1;
  if (start >= 2 && _mdIsSepLine(lines[start - 1]) && _mdIsRowLine(lines[start - 2])) {
    return { start: start - 2, needSep: false };
  }
  if (start === end) return { start, needSep: true };   // 孤零零一行表头，等分隔行
  return null;
}

// 文本开头是否是「上一块表格的续行」（跳过空行后的连续表格行）。
// 行块下面紧跟分隔行说明它是另一张新表格的表头，不能续。
// 是则返回续行结束下标（不含），否则 -1。
function _tableContinuationEnd(text) {
  const lines = String(text == null ? '' : text).split('\n');
  let i = 0;
  while (i < lines.length && !lines[i].trim()) i += 1;
  if (i >= lines.length || !_mdIsRowLine(lines[i])) return -1;
  let j = i;
  while (j < lines.length && _mdIsRowLine(lines[j])) j += 1;
  if (j < lines.length && _mdIsSepLine(lines[j])) return -1;
  return j;
}

// 就地把各正文片段拼接：片段以未写完表格结尾、后续片段以表格续行（或分隔行）开头 → 并回前段。
// 被整段吸收的片段变空串；只吸收了一部分的片段保留剩余内容，仍在原位置渲染。
function _stitchTableFragments(segs) {
  for (let i = 0; i < segs.length - 1; i += 1) {
    let s = segs[i];
    if (!s || !s.trim()) continue;
    let k = i + 1;
    while (k < segs.length) {
      const open = _openTableAt(s);
      if (!open) break;
      const kLines = segs[k].split('\n');
      let take = 0;   // 从第 k 段开头吸收的行数
      if (open.needSep) {
        // 表头刚写完：下一块开头（跳过空行）必须是分隔行才续
        let n = 0;
        while (n < kLines.length && !kLines[n].trim()) n += 1;
        if (n >= kLines.length || !_mdIsSepLine(kLines[n])) break;
        take = n + 1;
      } else {
        const cont = _tableContinuationEnd(segs[k]);
        if (cont < 0) break;
        take = cont;
      }
      s = s.replace(/\s+$/, '') + '\n' + kLines.slice(0, take).join('\n').replace(/^\s+/, '');
      segs[k] = kLines.slice(take).join('\n');
      if (segs[k].trim()) break;   // 该段还剩非表格内容，留在原位
      k += 1;                       // 整段被吸收；表格若仍未写完，继续看再下一段
    }
    segs[i] = s;
  }
}

// ★ 叙述与动作交错：后端每轮叙述说完会打一个 narr_break（记下当时的正文长度 +
//   这一轮要调的工具），这里照它把正文切片，渲染成
//   「说明一句 → 跟着这次动作 → 再说一句 → 再跟着动作 … 」的流水账。
//   没有切分标记的（旧会话、后台任务回填）保持"过程在上、结论在下"的原样。
function buildNarrationFlow(msg) {
  const tools = msg.tools || [];
  const byId = new Map();
  tools.forEach((t) => {
    const k = String((t && t.tool_id) || '');
    if (!byId.has(k)) byId.set(k, t);
  });
  const content = msg.content || '';
  const breaks = (Array.isArray(msg._narrBreaks) ? msg._narrBreaks : [])
    .filter((b) => b && typeof b === 'object');
  const placed = new Set();
  let h = '';

  const emitTool = (t) => {
    const k = String((t && t.tool_id) || '');
    if (placed.has(k)) return;   // 同一个工具只出现一次
    placed.add(k);
    if (t.status !== 'running') h += renderTool(t, msg);
    // running 的工具卡片不渲染，但它已经打开的文件要显示
    h += renderFileChips(msg.files, t.tool_id, msg);
  };
  const tailHtml = (text) => {
    const isStreaming = msg._phase === 'writing' || (msg._phase === 'thinking' && msg.content);
    return '<div class="msg-content' + (isStreaming ? ' is-streaming' : '') + '">'
      + renderMarkdown(text || '', msg) + '</div>';
  };

  if (breaks.length === 0) {
    tools.forEach(emitTool);
    h += tailHtml(content);
  } else {
    // ① 先照切分点把正文切片（与切分点的绝对位置严格对应）
    const segs = [];
    let segCursor = 0;
    for (let i = 0; i < breaks.length; i += 1) {
      const cut = Math.max(segCursor, Math.min(Number(breaks[i].len) || 0, content.length));
      segs.push(content.slice(segCursor, cut));
      segCursor = cut;
    }
    segs.push(content.slice(segCursor));
    // ② 被工具卡片切开的表格在渲染前拼回一块
    _stitchTableFragments(segs);
    // ③ 渲染：被吸收成空串的片段不再单独渲染
    for (let i = 0; i < breaks.length; i += 1) {
      const seg = segs[i];
      if (seg.trim()) h += '<div class="flow-text">' + renderMarkdown(seg, msg) + '</div>';
      const tids = breaks[i].tids || [];
      for (let j = 0; j < tids.length; j += 1) {
        const t = byId.get(String(tids[j]));
        if (t) emitTool(t);
      }
    }
    // 最后一个切分点之后的正文（正在流式输出的那一轮 / 最终回答）
    h += tailHtml(segs[breaks.length]);
    // 兜底：切分标记漏掉的工具（异常中断、并发写入等）
    tools.forEach(emitTool);
  }

  // 兜底文件卡片：归属为空（旧会话）或指向本轮未出现的工具
  h += renderFileChips(msg.files, null, msg);
  const orphans = new Set();
  Object.keys(msg.files || {}).forEach((p) => {
    const tid = msg.files[p] && msg.files[p].toolId;
    if (tid && !byId.has(String(tid))) orphans.add(String(tid));
  });
  orphans.forEach((tid) => { h += renderFileChips(msg.files, tid, msg); });
  return h;
}

function buildInner(msg) {
  let h = '';
  // 气泡顶部状态栏：只要助手消息有 phase 或活动就显示，确保用户始终能看到 AI 当前状态
  // （_quiet：刷新后同一轮的中间几条不再重复显示"✓ 回答完成"，只有末条显示）
  if (msg.role === 'assistant' && !msg._quiet && (msg._phase || (msg.activities && msg.activities.length))) {
    h += renderBubbleStatusBar(msg);
  }
  // 大思考动画（只有思考阶段且没有工具调用时展示）
  if (msg._phase === 'thinking' && (!msg.activities || msg.activities.length === 0) && !msg.content) {
    h += renderBigThinking(msg);
  }
  // 思考过程块（可折叠）
  if (msg.thinking) h += renderThinkingBlock(msg.thinking, msg._phase, msg);
  // 实时活动列表
  if (msg.activities && msg.activities.length) h += renderActivityList(msg.activities);
  // ★ 叙述 + 动作交错流（工具卡片、内嵌文件卡片、正文都在这一块里按顺序排）
  h += buildNarrationFlow(msg);
  // 内联 Diff 预览
  if (msg._diffs && msg._diffs.length) h += renderInlineDiffs(msg._diffs, msg);
  // 内联 Lint 结果
  if (msg._lintResults && msg._lintResults.length) h += renderInlineLint(msg._lintResults);
  // 内联 Todo 列表
  if (msg._todos && msg._todos.length) h += renderInlineTodos(msg._todos);
  // ★ Notice 提示（Lint 警告等）— 单独渲染在内容上方，不混入正文
  if (msg._notices && msg._notices.length) {
    h += '<div class="notice-list">';
    for (let i = 0; i < msg._notices.length; i++) {
      h += '<div class="notice-item">ℹ️ ' + escapeHtml(msg._notices[i]) + '</div>';
    }
    h += '</div>';
  }
  // 正文已经在 buildNarrationFlow 里跟着叙述流排好了，这里不再单独渲染
  h += renderImages(msg.images || msg._images || []);
  // 本条任务的成本小字（任务结束时由 turn_usage 事件写入）
  if (msg._turnUsage && msg._phase !== 'thinking' && msg._phase !== 'writing') {
    h += '<div class="turn-usage">' + escapeHtml(msg._turnUsage.text) + '</div>';
  }
  return h;
}

// 可折叠思考块
function renderThinkingBlock(thinking, phase, msg) {
  const isThinking = phase === 'thinking';
  const id = 'think_' + Math.random().toString(36).slice(2, 8);
  // 默认折叠；用户手动展开后记在消息对象上，避免重渲染时被重置
  const expanded = !!(msg && msg._thinkExpanded);
  const collapsedCls = expanded ? '' : ' think-collapsed';
  // ★ 思考结束且折叠时进入「极简态」：整张卡片缩成一行淡色小字，自动隐藏不占地方。
  //   用户一般只看结果；想看过程随时点这一行展开。流式思考中仍保留完整卡片作为反馈。
  const minCls = (!isThinking && !expanded) ? ' think-min' : '';
  const words = (thinking || '').length;
  const label = isThinking ? '思考中…' : ('已思考 · ' + words.toLocaleString() + ' 字');
  const ts = (msg && msg._ts) ? msg._ts : '';
  return `<div class="think-block _entering ${isThinking ? 'think-active' : 'think-done'}${collapsedCls}${minCls}" data-think-id="${id}" data-think-ts="${ts}">
    <div class="think-header" data-toggle="think">
      <span class="think-icon">${isThinking ? '🧠' : '💭'}</span>
      <span class="think-label">${escapeHtml(label)}</span>
      <span class="think-chevron">▼</span>
    </div>
    <div class="think-body">${escapeHtml(thinking)}</div>
  </div>`;
}

// 内联 Diff 预览：在消息流中渲染文件变更卡片，可展开查看红绿 diff 行
// 说明：diffs 里的对象与 diffPanelState.diffs 里的对象是同一引用，
//       因此在一处改 status，另一处同步生效；_diffText 缓存在对象上，重渲染不用重新拉取。
function renderInlineDiffs(diffs, msg) {
  if (!diffs || !diffs.length) return '';
  let totalAdd = 0, totalDel = 0, pending = 0;
  for (const d of diffs) {
    const s = d.stats || {};
    totalAdd += s.additions || 0;
    totalDel += s.deletions || 0;
    if ((d.status || 'pending') === 'pending') pending++;
  }
  const expandedMap = (msg && msg._diffExpanded) || {};
  const msgTs = (msg && msg._ts) ? msg._ts : '';

  let h = '<div class="inline-diffs">';
  h += '<div class="inline-diffs-header">'
    + '<span class="idh-title">📝 文件变更 · ' + diffs.length + ' 个文件</span>'
    + '<span class="inline-diff-stats">'
    + '<span class="diff-add-text">+' + totalAdd + '</span>'
    + '<span class="diff-del-text">-' + totalDel + '</span>'
    + '</span>'
    + (pending ? '<span class="inline-diff-pending">' + pending + ' 待审查</span>' : '<span class="idc-status s-accepted">全部已处理</span>')
    + '</div>';

  for (const d of diffs) {
    const stats = d.stats || {};
    const status = d.status || 'pending';
    const isPending = status === 'pending';
    const fp = d.file_path || d.label || 'file';
    const shortName = fp.split(/[\\/]/).pop();
    const dirPath = fp.split(/[\\/]/).slice(0, -1).join('/');
    const open = !!expandedMap[d.id];
    // 用独立的 _diffLoaded 标记，避免 diff 文本为空串时被误判成"未加载"而反复显示加载中
    const loaded = !!d._diffLoaded;
    const cached = d._diffText || '';
    const statusTxt = status === 'pending' ? '待审查' : (status === 'rejected' ? '已拒绝' : '已接受');
    const statusHtml = isPending
      ? '<span class="inline-diff-pending">待审查</span>'
      : '<span class="idc-status s-' + escapeHtml(status) + '">' + statusTxt + '</span>';
    h += '<div class="inline-diff-card' + (open ? ' is-open' : '') + ' s-' + escapeHtml(status) + '"'
      + ' data-diff-id="' + escapeHtml(d.id || '') + '" data-msg-ts="' + escapeHtml(String(msgTs)) + '">'
      + '<div class="idc-head" data-action="inline-diff-toggle" title="点击展开 / 收起 diff">'
      + '<span class="idc-chevron">' + (open ? '▼' : '▶') + '</span>'
      + '<span class="inline-diff-icon">' + getFileIcon(fp) + '</span>'
      + '<span class="inline-diff-name" title="' + escapeHtml(fp) + '">' + escapeHtml(shortName) + '</span>'
      + '<span class="inline-diff-path" title="' + escapeHtml(fp) + '">' + escapeHtml(dirPath) + '</span>'
      + '<span class="inline-diff-stats">'
      + '<span class="diff-add-text">+' + (stats.additions || 0) + '</span>'
      + '<span class="diff-del-text">-' + (stats.deletions || 0) + '</span>'
      + '</span>'
      + statusHtml
      + '</div>'
      + '<div class="idc-body"' + (open ? '' : ' hidden') + ' data-loaded="' + (loaded ? '1' : '0') + '">'
      + (open ? (loaded ? renderUnifiedDiffLines(cached) : '<div class="idc-loading">加载 diff…</div>') : '')
      + '</div>'
      + (isPending
        ? '<div class="idc-actions">'
          + '<button class="idc-btn idc-accept" data-action="inline-diff-accept" type="button">✓ 接受</button>'
          + '<button class="idc-btn idc-reject" data-action="inline-diff-reject" type="button">✕ 拒绝</button>'
          + '<button class="idc-btn idc-open" data-action="inline-diff-open" type="button">在 Diff 面板打开</button>'
          + '</div>'
        : '')
      + '</div>';
  }
  h += '</div>';
  return h;
}

// 把 unified diff 文本渲染成红绿行（内联展示，限制行数避免刷屏）
const IDC_MAX_LINES = 200;
function renderUnifiedDiffLines(text) {
  const all = String(text || '').split('\n');
  const more = all.length > IDC_MAX_LINES ? all.length - IDC_MAX_LINES : 0;
  const lines = more ? all.slice(0, IDC_MAX_LINES) : all;
  let h = '<div class="idc-diff">';
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    let cls = '', sign = ' ', txt = line;
    if (line.startsWith('+') && !line.startsWith('+++')) { cls = 'dl-add'; sign = '+'; txt = line.slice(1); }
    else if (line.startsWith('-') && !line.startsWith('---')) { cls = 'dl-del'; sign = '-'; txt = line.slice(1); }
    else if (line.startsWith('@@')) { cls = 'dl-hunk'; }
    else if (line.startsWith('+++') || line.startsWith('---')) { cls = 'dl-meta'; }
    h += '<div class="dl ' + cls + '"><span class="dl-sign">' + escapeHtml(sign) + '</span>'
      + '<span class="dl-text">' + escapeHtml(txt) + '</span></div>';
  }
  if (more) h += '<div class="dl dl-more">… 还有 ' + more + ' 行，请在右侧 Diff 面板查看</div>';
  h += '</div>';
  return h;
}

// 展开 / 收起内联 diff（首次展开时懒加载 diff 文本）
async function toggleInlineDiff(head) {
  const card = head.closest('.inline-diff-card');
  if (!card) return;
  const body = card.querySelector('.idc-body');
  if (!body) return;
  const diffId = card.dataset.diffId || '';
  const willOpen = body.hidden;
  body.hidden = !willOpen;
  card.classList.toggle('is-open', willOpen);
  const chev = card.querySelector('.idc-chevron');
  if (chev) chev.textContent = willOpen ? '▼' : '▶';
  // 记住展开状态
  const ts = card.dataset.msgTs;
  if (ts) {
    const m = state.messages.find((x) => String(x._ts) === String(ts));
    if (m) {
      m._diffExpanded = m._diffExpanded || {};
      m._diffExpanded[diffId] = willOpen;
    }
  }
  if (!willOpen) return;
  if (body.dataset.loaded === '1') return;
  // 懒加载
  if (!diffId || !state.convId) {
    body.innerHTML = '<div class="idc-loading">diff 已失效，请在右侧 Diff 面板查看</div>';
    return;
  }
  const diffObj = (diffPanelState.diffs && diffPanelState.diffs[diffId]) || null;
  try {
    const r = await fetch('/api/diffs/' + encodeURIComponent(state.convId) + '/' + encodeURIComponent(diffId)
      + '?project_dir=' + encodeURIComponent(state.projectDir));
    const data = await r.json().catch(() => ({}));
    const text = data.diff_text || '';
    if (diffObj) { diffObj._diffText = text; diffObj._diffLoaded = true; }
    body.innerHTML = text ? renderUnifiedDiffLines(text) : '<div class="idc-loading">' + escapeHtml(data.error || '无 diff 内容') + '</div>';
    body.dataset.loaded = '1';
  } catch (e) {
    body.innerHTML = '<div class="idc-loading">加载失败</div>';
  }
}

// 内联 Todo 列表：在消息流中渲染任务进度
function renderInlineTodos(todos) {
  if (!todos || !todos.length) return '';
  const priorityIcon = { high: '🔴', medium: '🟡', low: '🟢' };
  const statusHtml = {
    pending: '<span class="inline-todo-status-pending"></span>',
    in_progress: '<span class="inline-todo-status-spinner"></span>',
    completed: '<span class="inline-todo-status-check">✓</span>'
  };
  const completed = todos.filter(t => t.status === 'completed').length;
  const total = todos.length;
  const progress = total > 0 ? Math.round(completed / total * 100) : 0;
  let h = '<div class="inline-todos">';
  h += `<div class="inline-todos-header">📋 任务进度 (${completed}/${total}) ${progress}%`;
  h += `<div class="inline-todos-progress"><div class="inline-todos-bar" style="width:${progress}%"></div></div>`;
  h += '</div>';
  h += '<div class="inline-todos-list">';
  for (const t of todos) {
    h += `<div class="inline-todo-item inline-todo-${t.status || 'pending'}">
      <span class="inline-todo-status">${statusHtml[t.status] || statusHtml.pending}</span>
      <span class="inline-todo-priority">${priorityIcon[t.priority] || '🟡'}</span>
      <span class="inline-todo-content ${t.status === 'completed' ? 'inline-todo-done' : ''}">${escapeHtml(t.content || '')}</span>
    </div>`;
  }
  h += '</div></div>';
  return h;
}

// 气泡顶部状态栏
function renderBubbleStatusBar(msg) {
  const acts = msg.activities || [];
  const phase = msg._phase || 'thinking';
  const total = acts.length;
  const done = acts.filter((a) => a.status === 'done' || a.status === 'denied').length;
  const running = acts.find((a) => a.status === 'running');

  let statusText = 'AI 正在思考…';
  let badgeText = 'AI 思考中';
  let badgeClass = 'badge-thinking';
  let iconHtml = '<span class="spin"></span>';

  if (phase === 'writing') {
    statusText = '正在生成回答…';
    badgeText = '生成回答';
    badgeClass = 'badge-writing';
    iconHtml = '<span class="typing-dots"><span></span><span></span><span></span></span>';
  } else if (phase === 'working' || (running && running.status === 'running')) {
    const meta = activityMeta(running || { name: 'tool', input: {}, status: 'running' });
    statusText = meta.label;
    badgeText = '使用工具中';
    badgeClass = 'badge-working';
    iconHtml = '<span class="spin"></span>';
  } else if (phase === 'done') {
    statusText = '回答完成';
    badgeText = '已完成';
    badgeClass = 'badge-done';
    iconHtml = '✓';
  } else if (phase === 'stopped') {
    statusText = '已停止生成';
    badgeText = '已停止';
    badgeClass = 'badge-stopped';
    iconHtml = '⏹';
  } else if (phase === 'exhausted') {
    statusText = '执行轮次已用尽';
    badgeText = '可继续';
    badgeClass = 'badge-stopped';
    iconHtml = '⏳';
  } else if (phase === 'error') {
    statusText = '出错了';
    badgeText = '错误';
    badgeClass = 'badge-stopped';
    iconHtml = '✕';
  }

  const progressHtml = total > 1 ? `<span class="bubble-status-progress">（${done}/${total} 步）</span>` : '';
  // ★ 活动阶段显示实时用时，秒数在走 = 没卡死
  const isActivePhase = phase === 'thinking' || phase === 'writing' || phase === 'working';
  const elapsedHtml = isActivePhase ? '<span class="think-elapsed"></span>' : '';

  return `<div class="bubble-status-bar ${phase}">
    <div class="bubble-status-left">
      <div class="bubble-status-icon">${iconHtml}</div>
      <span class="bubble-status-text">${escapeHtml(statusText)}</span>
      ${progressHtml}
      ${elapsedHtml}
    </div>
    <span class="bubble-status-badge ${badgeClass}">${badgeText}</span>
  </div>`;
}

// 大思考动画
function renderBigThinking(msg) {
  const thinkingSnippet = msg.thinking ? truncate(msg.thinking, 60) : '正在理解你的问题…';
  return `<div class="big-thinking">
    <div class="thinking-orb">
      <div class="thinking-ring"></div>
      <div class="thinking-ring ring-2"></div>
      <div class="thinking-core">🤖</div>
    </div>
    <div class="big-thinking-title">AI 正在思考…</div>
    <div class="big-thinking-sub">${escapeHtml(thinkingSnippet)}</div>
    <div class="big-thinking-dots"><span></span><span></span><span></span></div>
  </div>`;
}

// 继续生成（在被停止后继续AI回答）
function handleContinue() {
  if (!state.convId) return;
  // 重置按钮为停止状态
  el.btnAbort.classList.remove('btn-continue');
  el.btnAbort.innerHTML = '<span class="abort-icon"></span>停止';
  // 找到最后一条被停止的助手消息，清除停止标记
  const lastAsstIdx = findLastStoppedAssistantIndex();
  if (lastAsstIdx < 0) return;
  const lastAsstMsg = state.messages[lastAsstIdx];
  // 移除末尾的"已停止"文字
  if (lastAsstMsg.content) {
    lastAsstMsg.content = lastAsstMsg.content.replace(/\n*⏹\s*已停止生成.*$/, '');
  }
  lastAsstMsg._stopped = false;
  lastAsstMsg._turnsExhausted = false;
  // ★ 关键修复：清空累积的 notice（含旧的"已达到最大执行轮次"），
  //   否则继续生成后即使正常完成，done 事件仍会因命中旧 notice 正则而误判为轮次耗尽。
  lastAsstMsg._notices = [];
  lastAsstMsg._phase = 'thinking';
  state.activeMsg = lastAsstMsg;
  // 找到对应的行元素
  const rows = el.messages.querySelectorAll('.msg-row.assistant');
  const targetRow = rows[rows.length - 1];
  if (targetRow) {
    state.activeRow = targetRow;
    state.activeBubble = targetRow.querySelector('.bubble-content');
  }
  // 发送"继续"请求到后端
  sendContinueRequest();
}

function findLastStoppedAssistantIndex() {
  for (let i = state.messages.length - 1; i >= 0; i--) {
    if (state.messages[i].role === 'assistant' && state.messages[i]._stopped) {
      return i;
    }
  }
  return -1;
}

function sendContinueRequest() {
  state.streaming = true;
  _lastRenderedContent = '';
  state.aborting = false;
  state.turnId = null;   // 新一轮开始：旧 turn 作废，等 conv_created 下发新的
  el.btnSend.disabled = true;
  el.btnAbort.hidden = false;
  el.btnAbort.disabled = false;
  setStatus('🤔 继续生成中…', 'thinking');
  renderActive();
  const payload = {
    conversation_id: state.convId,
    project_dir: state.projectDir,
    model_id: el.modelSelect.value,
    continue: true,
  };
  const ctrl = new AbortController();
  state.abortCtrl = ctrl;
  const myGen = ++_streamGen;
  fetch('/api/chat/agent', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    signal: ctrl.signal,
  }).then(async (resp) => {
    if (!resp.ok) { handleEvent({ type: 'error', message: `HTTP ${resp.status}` }); if (myGen === _streamGen) finishStream(); return; }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = '';
    state._streamEnded = false;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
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
      if (state._streamEnded) break;
    }
  }).catch((e) => {
    if (e && e.name === 'AbortError') {
      if (state.activeMsg) {
        state.activeMsg._stopped = true;
        state.activeMsg._phase = 'stopped';
        state.activeMsg.content += '\n\n⏹ 已停止生成';
        renderActive();
      }
      setStatus('⏹ 已停止', 'stopped');
    } else {
      handleEvent({ type: 'error', message: String(e) });
    }
  }).finally(() => {
    if (myGen === _streamGen) finishStream();
  });
}

function finishStream() {
  // 防重入
  if (!state.streaming && !state.activeRow) return;
  state.streaming = false;
  state.aborting = false;
  el.btnSend.disabled = false;

  // ★ 取消所有 pending RAF，防止 RAF 在 finishStream 之后覆盖状态栏
  _contentRafPending = false;
  _contentDirty = false;
  _thinkingDirty = false;

  const wasStopped = state.activeMsg && (state.activeMsg._stopped || state.activeMsg._phase === 'stopped' || state.activeMsg._phase === 'exhausted');
  const turnsExhausted = state.activeMsg && state.activeMsg._turnsExhausted;

  // ★ 先更新底部状态栏（无论渲染是否出错，状态栏必须正确）
  if (wasStopped) {
    if (turnsExhausted) {
      setStatus('⏳ 执行轮次已用尽，可发送「继续」继续', 'stopped');
    } else {
      setStatus('⏹ 已停止', 'stopped');
    }
  } else {
    setStatus('✅ 已回答完成', 'done');
  }

  if (wasStopped) {
    el.btnAbort.hidden = false;
    el.btnAbort.disabled = false;
    el.btnAbort.innerHTML = '▶ 继续生成';
    el.btnAbort.classList.add('btn-continue');
    if (state.activeMsg) {
      state.activeMsg._phase = turnsExhausted ? 'exhausted' : 'stopped';
      try { renderActive(); } catch (e) { console.error('renderActive(stopped):', e); }
    }
  } else {
    el.btnAbort.hidden = true;
    el.btnAbort.disabled = false;
    el.btnAbort.innerHTML = '<span class="abort-icon"></span>停止';
    el.btnAbort.classList.remove('btn-continue');
    if (state.activeMsg) {
      state.activeMsg._phase = 'done';
      try { renderActive(); } catch (e) { console.error('renderActive(done):', e); }
      try { _finalizeBubbleStatus(state.activeRow, 'done'); } catch (e) { /* ignore */ }
    }
  }

  // ★ 安全网：清除所有残留的"思考中"占位符（防止 renderActive 失败时代价符还在）
  stopThinkTimer();
  document.querySelectorAll('.thinking-placeholder').forEach((ph) => {
    const bubble = ph.closest('.bubble-content');
    if (bubble && state.activeMsg && state.activeMsg.content) {
      bubble.innerHTML = '<div class="msg-content">' + renderMarkdown(state.activeMsg.content) + '</div>';
    } else if (bubble) {
      bubble.innerHTML = '<div class="msg-content">' + (wasStopped ? '⏹ 已停止生成' : '（已完成处理）') + '</div>';
    }
  });

  // ★ 安全网：100ms 后扫描所有气泡，修复任何卡在"正在生成回答"的状态
  _fixAllStuckBubbles(turnsExhausted ? 'exhausted' : (wasStopped ? 'stopped' : 'done'));

  // ★ 二次安全网：500ms 后再扫一遍（防止 RAF 或其他回调在 100ms 后覆盖）
  setTimeout(() => {
    _fixAllStuckBubbles(turnsExhausted ? 'exhausted' : (wasStopped ? 'stopped' : 'done'));
    forceScrollBottom();
  }, 500);

  // ★ 三次安全网：1000ms 后强制 renderAll + forceScrollBottom，确保操作按钮和时间戳显示
  setTimeout(() => {
    if (!state.streaming) {
      try { renderAll(); } catch (e) { /* ignore */ }
      forceScrollBottom();
    }
  }, 1000);

  // ★ 四次安全网：2000ms 后再滚一次（长回答渲染可能延迟）
  setTimeout(() => {
    if (!state.streaming) forceScrollBottom();
  }, 2000);

  state.abortCtrl = null;
  state.activeBubble = null;
  state.activeRow = null;
  state.activeMsg = null;
  if (turnsExhausted) {
    // 轮次用尽时保持提示可见，不自动清除
  } else if (el.statusPill && !el.statusPill.textContent.includes('已停止')) {
    setStatus('✅ 已回答完成', 'done');
    setTimeout(() => { if (!state.streaming) setStatus(''); }, 3000);
  } else {
    setTimeout(() => { if (!state.streaming) setStatus(''); }, 2000);
  }
  state.images = [];
  renderAttachPreview();
  refreshConvList();

  processNextQueued();
}

// 扫描所有气泡状态栏，修复卡在 writing/thinking/working 的状态
function _fixAllStuckBubbles(targetPhase) {
  const isDone = targetPhase !== 'stopped' && targetPhase !== 'exhausted';
  const isExhausted = targetPhase === 'exhausted';
  document.querySelectorAll('.bubble-status-text').forEach((txtEl) => {
    const bar = txtEl.closest('.bubble-status-bar');
    if (!bar) return;
    // 如果已经是目标状态，跳过
    if (bar.classList.contains(targetPhase)) return;
    // 只修复活跃状态（writing/thinking/working）
    if (!bar.classList.contains('writing') && !bar.classList.contains('thinking') && !bar.classList.contains('working')) return;
    bar.classList.remove('writing', 'thinking', 'working');
    bar.classList.add(targetPhase);
    if (isExhausted) {
      txtEl.textContent = '执行轮次已用尽';
    } else {
      txtEl.textContent = isDone ? '回答完成' : '已停止生成';
    }
    const badge = bar.querySelector('.bubble-status-badge');
    if (badge) {
      if (isExhausted) {
        badge.textContent = '可继续';
        badge.className = 'bubble-status-badge badge-stopped';
      } else {
        badge.textContent = isDone ? '已完成' : '已停止';
        badge.className = 'bubble-status-badge ' + (isDone ? 'badge-done' : 'badge-stopped');
      }
    }
    const icon = bar.querySelector('.bubble-status-icon');
    if (icon) icon.innerHTML = isExhausted ? '⏳' : (isDone ? '✓' : '⏹');
  });
}

// 显式更新气泡状态栏 DOM
function _finalizeBubbleStatus(rowEl, phase) {
  if (!rowEl) return;
  const bar = rowEl.querySelector('.bubble-status-bar');
  if (!bar) return;
  bar.classList.remove('thinking', 'writing', 'working');
  bar.classList.add(phase);
  const textEl = bar.querySelector('.bubble-status-text');
  if (textEl) {
    if (phase === 'done') textEl.textContent = '回答完成';
    else if (phase === 'stopped') textEl.textContent = '已停止生成';
    else if (phase === 'exhausted') textEl.textContent = '执行轮次已用尽';
  }
  if (phase === 'done') {
    const badge = bar.querySelector('.bubble-status-badge');
    if (badge) { badge.textContent = '已完成'; badge.className = 'bubble-status-badge badge-done'; }
    const icon = bar.querySelector('.bubble-status-icon');
    if (icon) icon.innerHTML = '✓';
  } else if (phase === 'exhausted') {
    const badge = bar.querySelector('.bubble-status-badge');
    if (badge) { badge.textContent = '可继续'; badge.className = 'bubble-status-badge badge-stopped'; }
    const icon = bar.querySelector('.bubble-status-icon');
    if (icon) icon.innerHTML = '⏳';
  }
}

function processNextQueued() {
  if (messageQueue.length === 0) return;
  if (state.streaming) return;
  const next = messageQueue.shift();
  // 修复: 只移除第一条排队提示消息，而不是全部
  const firstQueuedIdx = state.messages.findIndex(m => m.role === 'queued');
  if (firstQueuedIdx !== -1) state.messages.splice(firstQueuedIdx, 1);
  // 更新剩余排队消息的位置
  state.messages.forEach((m, i) => {
    if (m.role === 'queued') m.queue_pos = messageQueue.length;
  });
  renderAll();
  // 发送
  sendMessage(next.text, next.images, next.opts);
}

// ---- 工作/思考状态提示 ----
function setStatus(text, kind) {
  if (!el.statusPill) return;
  if (!text) { el.statusPill.hidden = true; el.statusPill.className = 'status-pill'; return; }
  el.statusPill.hidden = false;
  const isActive = ['thinking', 'working', 'tool', 'writing'].indexOf(kind) >= 0;
  el.statusPill.className = 'status-pill' + (kind ? ' status-' + kind : '') + (isActive ? ' status-active' : '');
  const spinner = isActive ? '<span class="status-spinner"></span>' : '';
  el.statusPill.innerHTML = spinner + '<span class="status-text">' + escapeHtml(text) + '</span>';
}

function truncate(str, n) {
  const s = String(str || '').replace(/\s+/g, ' ').trim();
  return s.length > n ? s.slice(0, n) + '…' : s;
}

// 把工具调用事件翻译成人类可读的实时状态，让用户知道 AI 到底在干什么
function formatToolStatus(ev) {
  const name = ev.name || 'tool';
  const input = ev.input || {};
  const base = `🔧 ${name}`;
  switch (name) {
    case 'Bash':
      return `${base}：${truncate(input.command, 60)}`;
    case 'Read':
      return `📄 读取文件：${truncate(input.path, 60)}`;
    case 'Edit': {
      const hint = input.path ? `：${truncate(input.path, 45)}` : '';
      return `✏️ 编辑文件${hint}`;
    }
    case 'Glob':
      return `🔍 查找文件：${truncate(input.pattern, 60)}`;
    case 'Grep':
      return `🔍 搜索代码：${truncate(input.pattern, 60)}`;
    case 'WebSearch':
      return `🌐 联网搜索：${truncate(input.query, 60)}`;
    case 'ImageGen':
      return `🎨 生成图片：${truncate(input.prompt, 60)}`;
    default:
      return `${base}…`;
  }
}

function formatToolDetail(ev) {
  const input = ev.input || {};
  switch (ev.name) {
    case 'Bash': return truncate(input.command, 50);
    case 'Read': return truncate(input.path, 50);
    case 'Edit': return truncate(input.path, 50);
    case 'Write': return truncate(input.path, 50);
    case 'Glob': return truncate(input.pattern, 50);
    case 'Grep': return truncate(input.pattern, 50);
    case 'WebSearch': return truncate(input.query, 50);
    case 'ImageGen': return truncate(input.prompt, 50);
    default: return '';
  }
}

function formatToolResult(ev) {
  const out = String(ev.output || '');
  const firstLine = out.split('\n')[0];
  return truncate(firstLine, 50);
}

function formatThinkingStatus(thinking) {
  const snippet = truncate(thinking, 55);
  if (!snippet) return '💭 正在思考…';
  return `💭 思考：${snippet}`;
}

// 发送后立即在气泡里显示“思考中”占位符（首个 token 到达前给用户明确反馈）
function showThinkingPlaceholder() {
  if (!state.activeBubble) return;
  if (state.activeMsg && !state.activeMsg._phase) state.activeMsg._phase = 'thinking';
  state.activeBubble.innerHTML =
    '<div class="thinking-placeholder"><span class="dot"></span><span class="dot"></span><span class="dot"></span>' +
    '<span class="thinking-text">AI 正在思考中</span>' +
    '<span class="think-elapsed">0s</span></div>';
  startThinkTimer();
  scrollBottom();
}

// ★ 思考计时器：每秒刷新所有 .think-elapsed 元素，秒数在走 = AI 没卡死，
//   用户再也不用猜"是在思考还是挂了"。
function startThinkTimer() {
  stopThinkTimer();
  state._thinkStart = Date.now();
  const tick = () => {
    const sec = Math.floor((Date.now() - state._thinkStart) / 1000);
    const txt = sec >= 60 ? Math.floor(sec / 60) + 'm' + (sec % 60) + 's' : sec + 's';
    document.querySelectorAll('.think-elapsed').forEach((n) => { n.textContent = txt; });
  };
  tick();
  state._thinkTimer = setInterval(tick, 1000);
}
function stopThinkTimer() {
  if (state._thinkTimer) { clearInterval(state._thinkTimer); state._thinkTimer = null; }
}

// ===================== 权限弹窗 =====================
// 权限白名单（会话级）
const permWhitelist = {
  files: new Set(),   // 总是允许的文件路径
  allWrite: false,    // 所有写操作自动允许
  allExec: false,     // 所有命令自动允许
};

function showPermission(ev) {
  state.permId = ev.perm_id;
  // 成本上限询问复用同一个授权弹窗：换个标题与按钮文案，读起来更像"询问"而非"授权"
  const headLabel = document.getElementById('permHeadLabel');
  const btnAllow = document.getElementById('btnPermAllow');
  const btnDeny = document.getElementById('btnPermDeny');
  const isCostCap = ev.tool === '__cost_cap__';
  if (isCostCap) {
    if (headLabel) headLabel.textContent = '💰 成本上限：';
    el.permToolName.textContent = '本任务是否继续执行？';
    el.permDetail.textContent = Object.entries(ev.input || {})
      .map(([k, v]) => k + '：' + v).join('\n');
    if (btnAllow) btnAllow.textContent = '继续执行';
    if (btnDeny) btnDeny.textContent = '停止并总结';
  } else {
    if (headLabel) headLabel.textContent = '⚠ 需要授权：';
    el.permToolName.textContent = ev.tool || '';
    el.permDetail.textContent = fmtInput(ev.input || {});
    if (btnAllow) btnAllow.textContent = '允许';
    if (btnDeny) btnDeny.textContent = '拒绝';
  }

  // 风险原因提示：破坏性/高风险操作逐次确认，且不提供"总是允许"
  const reasonBox = document.getElementById('permReason');
  if (reasonBox) {
    if (ev.reason) { reasonBox.textContent = '⚠ ' + ev.reason; reasonBox.hidden = false; }
    else { reasonBox.textContent = ''; reasonBox.hidden = true; }
  }
  const opts = document.querySelector('#permModal .perm-options');
  if (opts) opts.style.display = ev.force ? 'none' : '';

  // 重置勾选
  document.getElementById('permAlwaysFile').checked = false;
  document.getElementById('permAllowAllWrite').checked = false;
  document.getElementById('permAllowAllExec').checked = false;

  // 显示/隐藏"总是允许此文件"（仅文件编辑类工具显示）
  const isFileTool = ev.tool === 'file_write' || ev.tool === 'file_edit' || ev.tool === 'Edit' || ev.tool === 'Write';
  document.getElementById('permAlwaysFile').parentElement.style.display = isFileTool ? '' : 'none';

  openModal('permModal');
}
async function resolvePermission(decision) {
  const pid = state.permId;
  const tool = el.permToolName.textContent;
  const input = el.permDetail.textContent;
  state.permId = null;
  closeModal('permModal');

  if (decision === 'allow') {
    // 检查勾选
    if (document.getElementById('permAllowAllWrite').checked) permWhitelist.allWrite = true;
    if (document.getElementById('permAllowAllExec').checked) permWhitelist.allExec = true;
    if (document.getElementById('permAlwaysFile').checked) {
      // 从 input 中提取文件路径
      const m = input.match(/file_path:\s*(.+)/) || input.match(/path:\s*(.+)/);
      if (m) permWhitelist.files.add(m[1].trim());
    }
  }

  if (pid) {
    await fetch('/api/permission', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ perm_id: pid, decision }),
    });
  }
}

// 检查是否在白名单内（SSE事件来时直接自动允许）
function checkPermWhitelist(ev) {
  // force=true 表示破坏性/高风险操作：即使是"总是允许"白名单也必须逐次确认
  if (ev.force) return false;
  const tool = ev.tool || '';
  const input = ev.input || {};
  const isExec = tool === 'bash' || tool === 'Bash' || tool === 'shell';
  const isWrite = !isExec && (tool.includes('file') || tool.includes('File') || tool === 'Edit' || tool === 'Write');

  if (isExec && permWhitelist.allExec) return true;
  if (isWrite && permWhitelist.allWrite) return true;

  // 文件白名单
  if (isWrite && input.file_path && permWhitelist.files.has(input.file_path)) return true;
  if (isWrite && input.path && permWhitelist.files.has(input.path)) return true;

  return false;
}

// ===================== Plan 审批 =====================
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

// ===================== Todo 列表 =====================
function renderTodos() {
  if (!state.todos || state.todos.length === 0) {
    el.todoPanel.hidden = true;
    return;
  }
  el.todoPanel.hidden = false;
  const priorityIcon = { high: '🔴', medium: '🟡', low: '🟢' };
  const statusHtml = {
    pending: '<span class="todo-status-pending"></span>',
    in_progress: '<span class="todo-status-spinner"></span>',
    completed: '<span class="todo-status-check">✓</span>'
  };
  el.todoList.innerHTML = state.todos.map((t, i) => `
    <div class="todo-item todo-${t.status || 'pending'}" draggable="true" data-todo-idx="${i}">
      <span class="todo-drag-handle" title="拖拽排序">⠿</span>
      <span class="todo-status">${statusHtml[t.status] || statusHtml.pending}</span>
      <span class="todo-priority">${priorityIcon[t.priority] || '🟡'}</span>
      <span class="todo-content ${t.status === 'completed' ? 'todo-done' : ''}">${escapeHtml(t.content || '')}</span>
    </div>
  `).join('');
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
let _ctxRealTokens = null;   // 最近一次请求的真实 prompt_tokens（含 system+tools，比估算准）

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
        }),
      });
      const data = await r.json();
      let tokens = data.estimated_tokens || 0;
      // 字符估算覆盖不到 system prompt 和工具 schema；真实 prompt_tokens
      // （usage 事件）比它准，取大者显示
      if (_ctxRealTokens && _ctxRealTokens > tokens) tokens = _ctxRealTokens;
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
  _ctxRealTokens = null;             // 换会话后旧上下文数据作废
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
      return m;
    });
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
  } catch (e) {
    // 修复: 添加错误处理
    console.error('加载会话失败:', e);
    showToast('加载会话失败: ' + (e.message || e), 'error');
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
    try { $('#setHooks').value = JSON.stringify(cfg.hooks || { post_edit: [], on_done: [] }, null, 2); }
    catch (_) { $('#setHooks').value = '{\n  "post_edit": [],\n  "on_done": []\n}'; }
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
  const base = modelRateBase(models, baseId);
  // 下拉列表精简：只显示模型名 + 状态点（●已配置/○未配置）
  // 详细价格、倍率、推荐场景等放在旁边的信息条 + 悬浮详情卡里
  (models || []).forEach((m) => {
    state.modelLabels[m.id] = m.label || m.model || m.id;
    const rate = modelRateLabel(m, base);
    state.modelRates[m.id] = rate;
    state.modelInsightsCache[m.id] = getModelInsights(m, base);
    const opt = document.createElement('option');
    opt.value = m.id;
    const isFree = blendedPriceUsd(m.pricing) === 0;
    opt.textContent = m.label + (m.api_key ? ' ●' : ' ○') + (isFree ? '  免费' : '');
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
    sendMessage(text, imgs, { background: state.backgroundMode });
  };
  el.input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); el.btnSend.click(); }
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
  ['settingsModal', 'dirModal', 'usageModal', 'planModal'].forEach((id) => {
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

async function init() {
  // ★ 版本标识：标题栏会显示 v9，方便确认浏览器加载的是最新前端代码
  const APP_VER = 'v20260917v2';
  document.title = 'AgentStudio ' + APP_VER;
  console.log('%c[AgentStudio] 前端版本 ' + APP_VER + '（工具卡片默认折叠）', 'color:#4a9eff;font-weight:bold');
  // ★ 陈旧版本自检：解决"刷新了没用"——页面被浏览器缓存住时用户根本无从判断。
  // 拿服务端的版本号跟自己比，不一致就在顶部挂一条可点击的横幅，点一下强制取新页面。
  (function checkStaleVersion() {
    let tries = 0;
    const check = () => {
      fetch('/api/version').then((r) => r.json()).then((d) => {
        if (!d || !d.ok || !d.ver || d.ver === APP_VER) return;
        if (document.getElementById('staleVerBanner')) return;
        const b = document.createElement('div');
        b.id = 'staleVerBanner';
        b.className = 'stale-ver-banner';
        b.innerHTML = '🆕 检测到新版本 <b>' + String(d.ver).replace(/[<>&]/g, '') +
          '</b>（当前页面还是 ' + APP_VER + '）——<u>点这里刷新</u>';
        b.onclick = () => { location.replace('/?_cb=' + Date.now()); };
        document.body.insertBefore(b, document.body.firstChild);
      }).catch(() => {});
    };
    check();
    // 服务刚重启时第一次可能打不通，隔一会儿再试一次
    const timer = setInterval(() => { if (++tries >= 2) { clearInterval(timer); return; } check(); }, 8000);
  })();
  // 默认项目目录
  const r = await fetch('/api/config');
  const cfg = await r.json();
  // 配置读取失败时后端会挂 _config_error（回退默认配置并隔离坏文件）。
  // 必须大声告诉用户"你的设置没被加载"，否则表现为"设置全没了"却无从排查。
  if (cfg && cfg._config_error) {
    try {
      const banner = document.createElement('div');
      banner.className = 'cfg-error-banner';
      banner.textContent = '⚠️ 配置读取失败，正在使用默认配置！\n' + String(cfg._config_error);
      document.body.insertBefore(banner, document.body.firstChild);
    } catch (_) {}
  }
  state.projectDir = (cfg.server && cfg.server.default_project_dir) || '';
  el.projectDir.value = state.projectDir;
  loadBadge();
  bind();
  bindTrace();
  initTheme();
  initShortcuts();
  initCmdPaletteInput();
  initInlineQuickBar();
  initTermDebugFix();
  newChat();
  refreshConvList();
  loadFileTree();
  fetchTotals();
  fetchBalances();
}

init();

// ═══════════════════════════════════════════════════════════════════
// DSH Trace 面板（Every run is traceable）
// 参考 DeepSeek Harness (DSH) 的 "Agent = Model + Harness" 与运行全轨迹可追溯理念：
// 每次 agent 运行的模型调用 / 工具调用 / 上下文预算动作与成本都会被后端记录，
// 这里只负责把轨迹可视化出来。
// ═══════════════════════════════════════════════════════════════════
function bindTrace() {
  const b = document.getElementById('btnTrace');
  const r = document.getElementById('btnTraceRefresh');
  if (b) b.onclick = openTraceModal;
  if (r) r.onclick = refreshTraceList;
}

function openTraceModal() {
  openModal('traceModal');
  refreshTraceList();
}

function refreshTraceList() {
  const list = document.getElementById('traceList');
  if (!list) return;
  if (!state.convId) { list.innerHTML = '<div class="trace-empty">请先开始一个对话</div>'; return; }
  list.innerHTML = '<div class="trace-loading">加载中…</div>';
  fetch('/api/traces?conv_id=' + encodeURIComponent(state.convId))
    .then(function (r) { return r.json(); })
    .then(function (d) {
      const runs = (d.runs || []);
      if (!runs.length) { list.innerHTML = '<div class="trace-empty">本次对话暂无运行记录</div>'; return; }
      list.innerHTML = runs.map(function (r) {
        const t = r.start ? new Date(r.start * 1000) : null;
        const ts = t ? t.toLocaleString('zh-CN', { hour12: false }) : '-';
        const cost = (r.cost || 0);
        const cur = r.currency || 'USD';
        const sym = cur === 'CNY' ? '¥' : '$';
        const st = r.status || '';
        const statusCls = st === 'error' ? 'tr-err' : (st === 'aborted' ? 'tr-abort' : 'tr-ok');
        return '<div class="trace-item" data-run="' + r.run_id + '">' +
          '<div class="trace-item-top"><span class="trace-run-id">' + r.run_id + '</span>' +
          '<span class="trace-status ' + statusCls + '">' + st + '</span></div>' +
          '<div class="trace-item-meta">' + ts + ' · ' + (r.model_id || '') + '</div>' +
          '<div class="trace-item-stats">' +
            '<span>⏱ ' + (r.duration != null ? r.duration + 's' : '-') + '</span>' +
            '<span>🔢 ' + (r.total_tokens || 0).toLocaleString() + '</span>' +
            '<span>💲 ' + sym + cost.toFixed(4) + '</span>' +
            '<span>🔧 ' + (r.tool_calls || 0) + '</span>' +
            (r.errors ? '<span class="trace-err-badge">⚠ ' + r.errors + '</span>' : '') +
          '</div></div>';
      }).join('');
      list.querySelectorAll('.trace-item').forEach(function (it) {
        it.onclick = function () { loadTraceDetail(it.getAttribute('data-run')); };
      });
    })
    .catch(function (e) { list.innerHTML = '<div class="trace-empty">加载失败：' + e + '</div>'; });
}

function loadTraceDetail(runId) {
  const det = document.getElementById('traceDetail');
  if (!det || !state.convId) return;
  det.innerHTML = '<div class="trace-loading">加载中…</div>';
  fetch('/api/traces/' + encodeURIComponent(state.convId) + '/' + encodeURIComponent(runId))
    .then(function (r) { return r.json(); })
    .then(function (r) {
      if (r.error) { det.innerHTML = '<div class="trace-empty">' + r.error + '</div>'; return; }
      det.innerHTML = renderTraceDetail(r);
    })
    .catch(function (e) { det.innerHTML = '<div class="trace-loading">加载失败：' + e + '</div>'; });
}

function renderTraceDetail(r) {
  const t = r.totals || {};
  const cur = t.currency || 'USD';
  const sym = cur === 'CNY' ? '¥' : '$';
  const steps = (r.steps || []).map(function (s, i) {
    if (s.kind === 'model') {
      return '<div class="tr-step tr-step-model">' +
        '<div class="tr-step-head">🤖 模型调用 #' + (i + 1) + ' · <b>' + s.model + '</b></div>' +
        '<div class="tr-step-body">' +
          '<span>🔢 ' + (s.total_tokens || 0) + ' tokens (in ' + (s.prompt_tokens || 0) + ' / out ' + (s.completion_tokens || 0) + ')</span>' +
          '<span>💲 ' + sym + (s.cost || 0).toFixed(5) + '</span>' +
          '<span>⏱ ' + (s.latency || 0) + 's</span>' +
          (s.finish_reason ? '<span>· ' + s.finish_reason + '</span>' : '') +
        '</div></div>';
    } else if (s.kind === 'tool') {
      const st = s.status || '';
      const stCls = st === 'error' ? 'tr-err' : (st === 'denied' ? 'tr-deny' : 'tr-ok');
      return '<div class="tr-step tr-step-tool">' +
        '<div class="tr-step-head">🔧 <b>' + s.name + '</b> <span class="trace-status ' + stCls + '">' + st + '</span></div>' +
        '<div class="tr-step-body">' +
          (s.duration != null ? '<span>⏱ ' + s.duration + 's</span>' : '') +
          (s.error ? '<span class="tr-err-text">⚠ ' + escapeHtml(s.error) + '</span>' : '') +
        '</div></div>';
    } else if (s.kind === 'budget') {
      const label = { evict: '上下文老化压缩', drop: '移除旧工具输出', summarize: 'LLM 摘要压缩', overflow: '超出预算' }[s.action] || s.action;
      return '<div class="tr-step tr-step-budget"><div class="tr-step-head">🧹 上下文预算：<b>' + label + '</b></div></div>';
    }
    return '';
  }).join('');
  const t0 = r.start ? new Date(r.start * 1000).toLocaleString('zh-CN', { hour12: false }) : '-';
  return '<div class="tr-detail-head">' +
      '<div class="tr-dh-row"><span class="tr-dh-label">运行 ID</span><span>' + r.run_id + '</span></div>' +
      '<div class="tr-dh-row"><span class="tr-dh-label">时间</span><span>' + t0 + '</span></div>' +
      '<div class="tr-dh-row"><span class="tr-dh-label">模型</span><span>' + (r.model_id || '-') + '</span></div>' +
      '<div class="tr-dh-row"><span class="tr-dh-label">耗时</span><span>' + (r.duration != null ? r.duration + 's' : '-') + '</span></div>' +
      '<div class="tr-dh-row"><span class="tr-dh-label">用户请求</span><span class="tr-user">' + escapeHtml(r.user_text || '(空)') + '</span></div>' +
    '</div>' +
    '<div class="tr-totals">' +
      '<span>🔢 总 tokens <b>' + ((t.prompt_tokens || 0) + (t.completion_tokens || 0)) + '</b></span>' +
      '<span>💲 总成本 <b>' + sym + (t.cost || 0).toFixed(4) + ' ' + cur + '</b></span>' +
      '<span>🔧 工具调用 <b>' + (t.tool_calls || 0) + '</b></span>' +
      '<span>⚠ 错误 <b>' + (t.errors || 0) + '</b></span>' +
    '</div>' +
    '<div class="tr-steps-title">执行轨迹（' + (r.steps || []).length + ' 步）</div>' +
    '<div class="tr-steps">' + (steps || '<div class="trace-empty">无步骤</div>') + '</div>';
}


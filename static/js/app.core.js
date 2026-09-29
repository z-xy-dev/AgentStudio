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
  modelBlocked: {},      // model_id -> true（thinking 档，多轮必然失败；仅提示不自动切换）
  backgroundMode: false, // 🚀 后台运行：本次发送转入后台线程，完成后通知
  tabComplete: true,     // ⌨ Tab 行内补全（可在设置里关闭）
  // 🌗 服务商峰值计价窗口（北京时间），来自后端 /api/balance 的 peak_windows。
  //    后端 harness._peak_now() 是唯一真源，前端不重复实现时段判断
  //    （两处各写一份"9-12 算高峰"迟早会漂移）。
  peakWindows: [],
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
  btnShutdown: document.getElementById('btnShutdown'),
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

// 现在是否处于服务商高峰计价时段。
// ★ 判定依据来自后端下发的窗口（state.peakWindows），不在前端硬编码时段：
//   ① 后端 harness._peak_now() 是唯一真源，改时段只改一处；
//   ② 前端时钟可能是错的（用户机器时区/时间不准），跟着它算会错判。
//   拿不到窗口（老后端/请求失败）时返回 false → 退回"不加倍"，宁可低报也不虚报。
// 窗口形如 [{start:9,end:12},{start:14,end:18}]，小时为北京时间、end 不含。
function _isPeakByServerWindows() {
  const ws = state.peakWindows;
  if (!ws || !ws.length) return false;
  const bjHour = new Date(Date.now() + (new Date().getTimezoneOffset() + 480) * 60000).getHours();
  return ws.some(w => bjHour >= Number(w.start) && bjHour < Number(w.end));
}
// 按 token 用量 × 单价 估算花费（单价来自 config.pricing，单位见 pricing.unit）
// ★ 缓存分档计价（2026-09-23）：prompt_tokens 里有一部分是**命中 prompt 缓存**的
//   （t.cache_hit_tokens），命中价远低于全价（deepseek 实测 input=1.5、
//   cache_input=0.02，相差 75 倍）。旧版把全部输入按全价算，累积花费被严重高估。
//   这里与后端 harness._cost 保持同一套口径：输入拆 命中/未命中 两段计价；
//   pricing 没配 cache_input 时回退全价（= 老行为，不会算错成负数或乱价）。
// ★ 峰值倍率（2026-09-23 补）：后端 _cost 在高峰时段会整体乘 pricing.peak_multiplier
//   （DeepSeek 峰谷 2x）。前端旧版完全没这个逻辑 → 白天 9-12/14-18 显示的花费
//   只有真实值的一半（低报）。峰值判定不在这里做（前端时钟不可信），而是取后端
//   /api/balance 下发的 state.peakWindows，由上面新增的 _isPeakByServerWindows() 判断。
function estCost(t, pricing) {
  if (!pricing || !t) return null;
  const inT = Number(t.prompt_tokens) || 0;
  const outT = Number(t.completion_tokens) || 0;
  const unit = Number(pricing.unit) || 1000000;
  const rawHit = Number(t.cache_hit_tokens) || 0;
  // 命中量夹到总输入内（上游偶发错报不能算出负数输入）
  const hit = Math.min(Math.max(rawHit, 0), Math.max(inT, 0));
  const miss = inT - hit;
  // 未配 cache_input → 命中部分也按 input 全价（向后兼容）
  const cachePrice = (pricing.cache_input === null || pricing.cache_input === undefined)
    ? (pricing.input || 0)
    : pricing.cache_input;
  let cost = (miss * (pricing.input || 0) + hit * cachePrice + outT * (pricing.output || 0)) / unit;
  // 峰值倍率：与后端 `if price.get("peak_multiplier", 1) and _peak_now(...)` 同语义
  // （倍率为 1 或未配 = 无峰谷，乘不乘都一样）
  const pm = Number(pricing.peak_multiplier) || 1;
  if (pm !== 1 && _isPeakByServerWindows()) cost *= pm;
  return cost;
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
  // 记录最近一次请求的真实 prompt_tokens。它由服务商返回，**天然包含**
  // system prompt + 工具 schema + 全部历史（缓存命中部分也计入），
  // 是"上下文现在到底多大"最准的尺子。前端字符估算只是兜底。
  if (u.prompt_tokens) {
    const real = Number(u.prompt_tokens) || 0;
    if (real > 0) {
      const root = (typeof window !== 'undefined') ? window : globalThis;
      root._ctxRealTokens = real;
    }
  }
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
    // 峰值时段由后端下发（唯一真源）；拿不到时保留上一次的值，别把已知窗口清成空
    if (Array.isArray(d.peak_windows)) state.peakWindows = d.peak_windows;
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


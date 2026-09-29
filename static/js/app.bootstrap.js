'use strict';
async function init() {
  // ★ 版本标识：标题栏会显示 v9，方便确认浏览器加载的是最新前端代码
  const APP_VER = 'v20260930v2';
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
  initModeSwitch(cfg);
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
      const label = { evict: '上下文老化压缩', drop: '移除旧工具输出', summarize: 'LLM 摘要压缩', overflow: '超出预算',
                      overhead_exceeds_budget: '固定开销超预算（已跳过压缩）' }[s.action] || s.action;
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
      (t.cache_hit_rate != null ? '<span>💾 缓存命中 <b>' + t.cache_hit_rate + '%</b>' + (t.cache_hit_tokens ? ' (' + t.cache_hit_tokens.toLocaleString() + ' tok)' : '') + '</span>' : '') +
    '</div>' +
    '<div class="tr-steps-title">执行轨迹（' + (r.steps || []).length + ' 步）</div>' +
    '<div class="tr-steps">' + (steps || '<div class="trace-empty">无步骤</div>') + '</div>';
}



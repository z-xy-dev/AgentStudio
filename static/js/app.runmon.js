// ═══════════════════════════════════════════════════════════════════
// 长任务实时监控（2026-09-23）
// 配套后端 /api/runs/live（agent/observability.py）：
//   - 状态药丸：有任务在跑时常驻显示 耗时/工具数/成本/当前工具，点开看详情
//   - 卡住告警：空闲过久 / 工具连续失败 / 同参数打转，直接顶到药丸上
// 设计约束：无任务在跑时 UI 完全隐藏（不占视觉）；自包含模块，只依赖 fetch。
// ═══════════════════════════════════════════════════════════════════
(function () {
  'use strict';

  var POLL_MS = 3000;
  var root = null, pill = null, panel = null, panelOpen = false;

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function fmtDur(sec) {
    sec = Math.max(0, Math.round(sec || 0));
    if (sec < 60) return sec + 's';
    var m = Math.floor(sec / 60), s = sec % 60;
    if (m < 60) return m + 'm' + (s ? s + 's' : '');
    return Math.floor(m / 60) + 'h' + (m % 60) + 'm';
  }

  function ensureDom() {
    if (root) return;
    root = document.createElement('div');
    root.id = 'runmonRoot';
    root.innerHTML =
      '<button id="runmonPill" class="runmon-pill" hidden></button>' +
      '<div id="runmonPanel" class="runmon-panel" hidden></div>';
    document.body.appendChild(root);
    pill = root.querySelector('#runmonPill');
    panel = root.querySelector('#runmonPanel');
    pill.onclick = function () {
      panelOpen = !panelOpen;
      panel.hidden = !panelOpen;
      if (panelOpen) renderPanel(lastRuns); // 打开时立刻用最近数据渲染
    };
    // 样式按需注入：不塞进 app.css，避免改公共样式文件
    var st = document.createElement('style');
    st.textContent = CSS_TEXT;
    document.head.appendChild(st);
  }

  var CSS_TEXT = [
    '#runmonRoot{position:fixed;right:16px;bottom:16px;z-index:90;display:flex;flex-direction:column;align-items:flex-end;gap:8px;}',
    '.runmon-pill{display:flex;align-items:center;gap:8px;padding:6px 12px;border-radius:999px;',
    '  border:1px solid var(--border);background:var(--panel);color:var(--text);',
    '  font-size:12px;cursor:pointer;box-shadow:0 2px 10px rgba(0,0,0,.25);white-space:nowrap;}',
    '.runmon-pill:hover{border-color:var(--primary);}',
    '.runmon-pill .rp-dot{width:8px;height:8px;border-radius:50%;background:#2ecc71;',
    '  animation:runmonBlink 1.6s ease-in-out infinite;}',
    '@keyframes runmonBlink{0%,100%{opacity:1}50%{opacity:.35}}',
    '.runmon-pill.rp-warn{border-color:#e6a23c;}',
    '.runmon-pill.rp-crit{border-color:#e74c3c;}',
    '.runmon-pill .rp-alert{color:#e6a23c;font-weight:600;}',
    '.runmon-panel{width:420px;max-height:60vh;overflow:auto;padding:12px;border-radius:10px;',
    '  border:1px solid var(--border);background:var(--panel);color:var(--text);',
    '  font-size:12px;box-shadow:0 6px 24px rgba(0,0,0,.3);}',
    '.runmon-run{margin-bottom:12px;padding-bottom:10px;border-bottom:1px solid var(--border);}',
    '.runmon-run:last-child{margin-bottom:0;border-bottom:none;}',
    '.runmon-head{display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:6px;}',
    '.runmon-task{font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
    '.runmon-meta{color:var(--muted);margin-bottom:6px;}',
    '.runmon-stats{display:flex;flex-wrap:wrap;gap:10px;margin-bottom:6px;}',
    '.runmon-alerts{margin:6px 0;}',
    '.runmon-alert{padding:4px 8px;border-radius:6px;margin-bottom:4px;background:rgba(230,162,60,.12);color:#e6a23c;}',
    '.runmon-alert.rp-crit{background:rgba(231,76,60,.12);color:#e74c3c;}',
    '.runmon-current{color:var(--primary);margin-bottom:6px;}'
  ].join('');

  var lastRuns = [];

  function stepHtml(s) {
    if (s.kind === 'model') {
      return '<div class="tr-step tr-step-model"><div class="tr-step-head">🤖 模型 #' +
        (s.total_tokens || 0) + ' tok · ⏱ ' + (s.latency || 0) + 's</div></div>';
    }
    if (s.kind === 'tool') {
      var cls = s.status === 'error' ? 'tr-err' : (s.status === 'denied' ? 'tr-deny' : 'tr-ok');
      return '<div class="tr-step tr-step-tool"><div class="tr-step-head">🔧 <b>' + esc(s.name) +
        '</b> <span class="trace-status ' + cls + '">' + esc(s.status || '') + '</span>' +
        (s.duration != null ? ' <span style="color:var(--muted)">' + s.duration + 's</span>' : '') +
        '</div></div>';
    }
    if (s.kind === 'budget') {
      return '<div class="tr-step tr-step-budget"><div class="tr-step-head">🧹 ' +
        esc(s.action || '') + '</div></div>';
    }
    return '';
  }

  function renderPanel(runs) {
    if (!panelOpen || !panel) return;
    if (!runs.length) { panel.hidden = true; panelOpen = false; return; }
    panel.innerHTML = runs.map(function (r) {
      var cur = r.current_tool
        ? '<div class="runmon-current">▶ 正在执行 <b>' + esc(r.current_tool.name) + '</b>（已 ' +
          fmtDur(r.current_tool.for_secs) + '）</div>'
        : '';
      var alerts = (r.stuck || []).map(function (a) {
        return '<div class="runmon-alert ' + (a.level === 'crit' ? 'rp-crit' : '') + '">' +
          (a.level === 'crit' ? '⛔ ' : '⚠ ') + esc(a.reason) + '</div>';
      }).join('');
      var recent = (r.recent || []).map(stepHtml).join('') || '<div class="trace-empty">暂无步骤</div>';
      return '<div class="runmon-run">' +
        '<div class="runmon-head"><span class="runmon-task" title="' + esc(r.user_text) + '">' +
          esc(r.user_text || '(无文本)') + '</span>' +
          '<span style="color:var(--muted)">⏱ ' + fmtDur(r.elapsed) + '</span></div>' +
        '<div class="runmon-meta">' + esc(r.model_id) + ' · ' + r.turns + ' 轮推理 · 空闲 ' +
          fmtDur(r.idle_secs) + '</div>' +
        '<div class="runmon-stats">' +
          '<span>🔢 ' + ((r.tokens.prompt || 0) + (r.tokens.completion || 0)).toLocaleString() + ' tok</span>' +
          '<span>💲 ¥' + (r.cost_cny || 0).toFixed(4) + '</span>' +
          '<span>🔧 ' + (r.tool_calls || 0) + '</span>' +
          (r.errors ? '<span class="trace-err-badge">⚠ ' + r.errors + '</span>' : '') +
        '</div>' + cur +
        (alerts ? '<div class="runmon-alerts">' + alerts + '</div>' : '') +
        '<div class="tr-steps-title">最近动作</div><div class="tr-steps">' + recent + '</div>' +
        '</div>';
    }).join('');
  }

  function renderPill(runs) {
    if (!runs.length) { pill.hidden = true; return; }
    var worst = 'ok';
    runs.forEach(function (r) {
      (r.stuck || []).forEach(function (a) {
        if (a.level === 'crit') worst = 'crit';
        else if (worst !== 'crit') worst = 'warn';
      });
    });
    var r0 = runs[0]; // elapsed 最大的排最前
    var alertTxt = worst === 'ok' ? '' :
      ' <span class="rp-alert">' + (worst === 'crit' ? '⛔' : '⚠') + '</span>';
    var curTxt = r0.current_tool ? ' · ' + esc(r0.current_tool.name) + ' ' + fmtDur(r0.current_tool.for_secs) : '';
    pill.className = 'runmon-pill' + (worst === 'warn' ? ' rp-warn' : worst === 'crit' ? ' rp-crit' : '');
    pill.innerHTML = '<span class="rp-dot"></span>▶ ' + fmtDur(r0.elapsed) + curTxt +
      ' · 🔧' + r0.tool_calls + ' · ¥' + (r0.cost_cny || 0).toFixed(2) + alertTxt +
      (runs.length > 1 ? ' +' + (runs.length - 1) : '');
    pill.hidden = false;
  }

  function poll() {
    fetch('/api/runs/live')
      .then(function (r) { return r.json(); })
      .then(function (d) {
        lastRuns = d.runs || [];
        renderPill(lastRuns);
        if (panelOpen) renderPanel(lastRuns);
        if (!lastRuns.length && panel) { panel.hidden = true; panelOpen = false; }
      })
      .catch(function () { /* 本地轮询失败静默：下一轮再试 */ });
  }

  function init() {
    ensureDom();
    poll();
    setInterval(poll, POLL_MS);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();

/* ============================================================
 * app.compact.js — 手动压缩上下文
 * ------------------------------------------------------------
 * 对照 Claude Code 的 `/compact Focus on X`。
 *
 * 设计取舍（为什么是"预览 → 确认 → 执行"三步，而不是一键压）：
 *   压缩是**不可逆**的信息损失。用户按下按钮之前必须能看见代价：
 *   压掉多少条、被压的是工具结果还是对话本身、原文归档到哪。
 *   本项目既有原则是"先给数字再给动作"，压缩这种会把历史换成摘要的
 *   操作尤其不能一键了事。
 *
 * 依赖：全局 state（app.core.js 里以普通 script 声明的 const，与本文件共享
 *       全局作用域）、$()、showToast()、openModal()/closeModal()
 * ============================================================ */

(function () {
  'use strict';

  var _ctx = null;           // 预览结果缓存
  var _busy = false;

  function _el(id) { return document.getElementById(id); }

  // app.core.js 用 `const state = {...}` 声明在全局作用域（普通 script，非 module），
  // 本文件是 IIFE，直接引用名字可能触发 TDZ 报错，所以用 try 包住并走 window 兜底。
  function _st() {
    try { if (typeof state !== 'undefined' && state) return state; } catch (e) {}
    return window.state || {};
  }

  function _convId() { return _st().convId || ''; }
  function _projectDir() { return _st().projectDir || ''; }

  // 数字带千分位，避免 1234567 这种读不出量级
  function _n(v) {
    var s = String(v == null ? 0 : v);
    return s.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }

  function _roleLabel(r) {
    return ({ user: '用户消息', assistant: 'AI 回复', tool: '工具结果', system: '系统' })[r] || r;
  }

  function _renderPreview(d) {
    var box = _el('compactPreview');
    if (!box) return;
    if (!d) { box.textContent = '无法读取会话信息。'; return; }

    var parts = [];
    parts.push('<div><b>将压缩 ' + _n(d.will_compress) + ' 条</b>，保留最后 '
      + _n(d.will_keep_tail) + ' 条不压缩（共 ' + _n(d.total_messages) + ' 条）。</div>');

    var roles = [];
    Object.keys(d.by_role || {}).forEach(function (r) {
      roles.push(_roleLabel(r) + ' ' + _n(d.by_role[r]));
    });
    if (roles.length) {
      parts.push('<div style="margin-top:6px">被压缩的内容构成：' + roles.join('、') + '</div>');
    }

    parts.push('<div style="margin-top:6px">送给压缩模型的原文：<b>'
      + _n(d.transcript_chars) + '</b> 字符'
      + (d.tool_args_chars
        ? '（其中工具调用参数 ' + _n(d.tool_args_chars) + ' 字符 —— 这些是"AI 到底写了什么代码"，会完整保留）'
        : '')
      + '。</div>');

    if (d.has_custom) {
      parts.push('<div style="margin-top:6px">✅ 已加载项目自定义必留项（.agentstudio/compaction.md）。</div>');
    }
    parts.push('<div style="margin-top:6px;color:var(--text-muted)">压缩前原文归档到：<code>'
      + (d.archive_dir || '') + '</code></div>');

    box.innerHTML = parts.join('');

    var warn = _el('compactWarn');
    if (warn) {
      // 太短的会话压缩收益极低、损失相对更大，明确提示但**不阻止**（用户可能有自己的判断）
      warn.textContent = (d.will_compress < 6)
        ? '⚠️ 这次只压缩 ' + d.will_compress + ' 条，收益很小；建议等上下文快满时再压。'
        : '';
    }
  }

  function _setBusy(on, label) {
    _busy = !!on;
    var b = _el('btnCompactRun');
    var p = _el('btnCompact');
    if (b) { b.disabled = !!on; b.textContent = on ? (label || '压缩中…') : '开始压缩'; }
    if (p) { p.disabled = !!on; }
  }

  function openCompactDialog() {
    if (_busy) return;
    var cid = _convId();
    if (!cid) { showToast('请先选择一个会话', 'error'); return; }

    _ctx = null;
    var box = _el('compactPreview');
    if (box) box.textContent = '正在统计…';
    var warn = _el('compactWarn');
    if (warn) warn.textContent = '';
    var run = _el('btnCompactRun');
    if (run) run.disabled = true;

    openModal('compactModal');

    var keep = parseInt((_el('compactKeepTail') || {}).value, 10);
    if (isNaN(keep)) keep = 12;

    fetch('/api/compact/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        conv_id: cid,
        project_dir: _projectDir(),
        keep_tail: keep
      })
    })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.error) {
          _renderPreview(null);
          if (box) box.textContent = '无法预览：' + d.error;
          return;
        }
        _ctx = d;
        _renderPreview(d);
        if (run) run.disabled = !(d && d.will_compress > 0);
      })
      .catch(function (e) {
        if (box) box.textContent = '请求失败：' + e;
      });
  }

  function runCompact() {
    if (_busy) return;
    var cid = _convId();
    if (!cid) { showToast('请先选择一个会话', 'error'); return; }

    var focus = ((_el('compactFocus') || {}).value || '').trim();
    var keep = parseInt((_el('compactKeepTail') || {}).value, 10);
    if (isNaN(keep)) keep = 12;

    _setBusy(true);

    fetch('/api/compact', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        conv_id: cid,
        project_dir: _projectDir(),
        focus: focus,
        keep_tail: keep
      })
    })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        _setBusy(false);
        var d = res.d || {};
        if (!res.ok || d.error) {
          // 失败必须让用户看到原因，且要说清"会话没被动过"
          showToast('压缩失败：' + (d.error || '未知错误') + '（会话保持原样）', 'error');
          return;
        }
        closeModal('compactModal');
        showToast('已压缩 ' + d.compressed_messages + ' 条 → 摘要 '
          + _n(d.summary_chars) + ' 字符，保留最近 ' + d.kept_tail + ' 条。原文已归档。', 'ok');
        // 刷新会话与 token 计数，让用户立刻看到窗口腾出来了
        try { if (typeof loadConversation === 'function') loadConversation(cid); } catch (e) {}
        try { if (typeof updateTokenCounter === 'function') updateTokenCounter(); } catch (e) {}
      })
      .catch(function (e) {
        _setBusy(false);
        showToast('压缩请求失败：' + e + '（会话保持原样）', 'error');
      });
  }

  function init() {
    var btn = _el('btnCompact');
    if (btn) btn.addEventListener('click', openCompactDialog);
    var run = _el('btnCompactRun');
    if (run) run.addEventListener('click', runCompact);
    // 改"保留条数"要重新预览：否则用户改了数字，看到的仍是旧统计
    var keepEl = _el('compactKeepTail');
    if (keepEl) {
      keepEl.addEventListener('change', function () {
        if (_el('compactModal') && !_el('compactModal').hidden) openCompactDialog();
      });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  window.openCompactDialog = openCompactDialog;
  window.runCompact = runCompact;
})();

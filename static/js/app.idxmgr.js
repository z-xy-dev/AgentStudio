'use strict';
/* 索引管理（多仓库台账）：GET /api/codebase/repos + POST /api/codebase/repos/delete。
   设计约束：简单、固定、不出错——只读 meta 展示 + 一个带确认的删索引动作，
   删除后下次检索自动重建，不提供同步重建（重建可达半小时，不该挂在请求里）。 */

async function loadIdxRepos() {
  const body = document.getElementById('idxBody');
  const hint = document.getElementById('idxHint');
  body.innerHTML = '<div class="usage-empty">加载中…</div>';
  try {
    const r = await fetch('/api/codebase/repos');
    const j = await r.json();
    const repos = j.repos || [];
    if (!repos.length) {
      body.innerHTML = '<div class="usage-empty">还没有已知的仓库（先在某仓库上跑一次检索/任务）</div>';
      return;
    }
    const rows = repos.map((rp) => {
      const short = rp.project_dir.replace(/[\\/]+$/, '');
      const name = short.split(/[\\/]/).pop() || short;
      let statHtml;
      if (!rp.indexed) {
        statHtml = '<span class="ub-na">未建索引（首次检索时自动构建）</span>';
      } else {
        const files = rp.num_files != null ? rp.num_files : '—';
        const chunks = rp.chunked_files != null ? rp.chunked_files : '—';
        const vec = rp.vectors_count != null ? rp.vectors_count : '—';
        const trunc = rp.chunks_truncated
          ? ' <span class="ub-bal warn" title="撞过预算上限，部分文件未入索引">截断</span>' : '';
        const builtAt = rp.built_at ? new Date(rp.built_at * 1000).toLocaleString() : '—';
        statHtml = `<div>文件 <b>${files}</b> · chunked <b>${chunks}</b> · 向量 <b>${vec}</b>${trunc}</div>` +
          `<div class="ub-est">${rp.pkl_mb != null ? rp.pkl_mb + ' MB · ' : ''}构建于 ${builtAt}` +
          (rp.emb_backend ? ' · ' + escapeHtml(rp.emb_backend) : '') + '</div>';
      }
      const delBtn = rp.indexed
        ? `<button class="ub-link ub-del-idx" data-dir="${escapeHtml(rp.project_dir)}" ` +
          `title="删除索引文件（移入 .trash 可恢复）。下次检索该仓库时自动重建">删索引</button>`
        : '';
      return `<div class="usage-row"><div class="ub-model"><div><b>${escapeHtml(name)}</b></div>` +
        `<div class="ub-est" title="${escapeHtml(rp.project_dir)}">${escapeHtml(short)}</div></div>` +
        `<div class="ub-bal-wrap">${statHtml}</div><div>${delBtn}</div></div>`;
    });
    body.innerHTML = rows.join('');
    body.querySelectorAll('.ub-del-idx').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const dir = btn.getAttribute('data-dir');
        if (!confirm('删除该仓库的索引文件？\n' + dir + '\n\n下次检索该仓库时会自动全量重建（大仓库可能需要较长时间）。')) return;
        btn.disabled = true;
        try {
          const r2 = await fetch('/api/codebase/repos/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ project_dir: dir }),
          });
          const j2 = await r2.json();
          if (!j2.ok) throw new Error(j2.error || '删除失败');
          hint.textContent = '已删除 ' + (j2.removed || []).length + ' 个索引文件';
        } catch (e) {
          hint.textContent = '删除失败: ' + e.message;
        }
        loadIdxRepos();
      });
    });
    hint.textContent = '共 ' + repos.length + ' 个仓库 · ' + new Date().toLocaleTimeString();
  } catch (e) {
    body.innerHTML = '<div class="usage-empty">加载失败: ' + escapeHtml(String(e)) + '</div>';
  }
}

function openIdxModal() {
  openModal('idxModal');
  loadIdxRepos();
}

document.getElementById('btnOpenIdxMgr').addEventListener('click', openIdxModal);
document.getElementById('btnIdxRefresh').addEventListener('click', loadIdxRepos);

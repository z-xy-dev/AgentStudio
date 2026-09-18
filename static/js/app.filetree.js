'use strict';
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


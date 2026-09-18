/* ============================================================
   Agent Studio - Extended Panels
   MCP 管理、Skills 管理、后台任务、Diff 分组
   ============================================================ */

(function () {
  'use strict';

  // ---- 工具函数 ----
  function $(sel) { return document.querySelector(sel); }
  function $$(sel) { return document.querySelectorAll(sel); }

  function api(path, options) {
    options = options || {};
    return fetch(path, Object.assign({
      headers: { 'Content-Type': 'application/json' }
    }, options)).then(function (r) {
      if (!r.ok) {
        throw new Error('HTTP ' + r.status + ': ' + r.statusText);
      }
      return r.json();
    });
  }

  function openModal(id) {
    var el = document.getElementById(id);
    if (el) el.hidden = false;
  }
  function closeModal(id) {
    var el = document.getElementById(id);
    if (el) el.hidden = true;
  }

  // 短暂把按钮文字换成反馈（不依赖 app.js 的 showToast，保持本文件自包含）
  function flashChip(chip, msg) {
    if (!chip) return;
    if (!chip._label) chip._label = chip.textContent;
    chip.textContent = msg;
    chip.classList.add('is-done');
    setTimeout(function () {
      chip.textContent = chip._label;
      chip.classList.remove('is-done');
    }, 1200);
  }

  function copyText(text, chip) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(
          function () { flashChip(chip, '已复制 ✓'); },
          function () { flashChip(chip, '复制失败'); }
        );
        return;
      }
    } catch (_) { /* 落到最下面的兜底 */ }
    flashChip(chip, '请手动输入');
  }

  function formatTime(ts) {
    if (!ts) return '-';
    var d = new Date(ts * 1000);
    var pad = function (n) { return n < 10 ? '0' + n : n; };
    return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
  }

  function formatDuration(start, end) {
    if (!start) return '-';
    var s = (end || Date.now() / 1000) - start;
    if (s < 60) return Math.round(s) + 's';
    if (s < 3600) return Math.floor(s / 60) + 'm ' + Math.round(s % 60) + 's';
    return Math.floor(s / 3600) + 'h ' + Math.floor((s % 3600) / 60) + 'm';
  }

  // ============================================================
  //  右侧面板新增 tab 切换
  // ============================================================
  function initRightPanelTabs() {
    $$('.rp-tab').forEach(function (tab) {
      tab.addEventListener('click', function () {
        var target = tab.getAttribute('data-tab');
        $$('.rp-tab').forEach(function (t) { t.classList.remove('active'); });
        tab.classList.add('active');
        var panels = {
          'terminal': 'terminalPanel',
          'timeline': 'timelinePanel',
          'files': 'filesPanel',
          'tasks': 'tasksPanel',
          'ports': 'portsPanel',
          'git': 'gitPanel',
          'tools': 'toolsPanel'
        };
        for (var key in panels) {
          var p = document.getElementById(panels[key]);
          if (p) p.classList.toggle('active', key === target);
        }
        // 切换到任务面板时刷新（后台任务 + 定时任务）
        if (target === 'tasks') { loadTasks(); loadSched(); }
        // 切换到 Git 工作台时刷新
        if (target === 'git') loadGit();
        // 切换到工具面板时刷新
        if (target === 'tools') {
          loadMcpServers();
          loadSkills();
        }
        // 端口面板：进入即拉取并开始轮询，离开即停（函数声明有提升，可放心前置引用）
        if (target === 'ports') {
          startPortsPolling();
        } else {
          stopPortsPolling();
        }
      });
    });
  }

  // ============================================================
  //  后台任务管理
  // ============================================================
  function loadTasks() {
    return api('/api/tasks/list').then(function (data) {
      renderTasks(data.tasks || []);
      return (data.tasks || []).length;
    }).catch(function () {
      $('#tasksList').innerHTML = '<div class="tasks-empty">加载失败</div>';
      return 0;
    });
  }

  function renderTasks(tasks) {
    var list = $('#tasksList');
    if (!tasks.length) {
      list.innerHTML = '<div class="tasks-empty">暂无后台任务<br><small>AI 在后台跑命令或子任务时会出现在这里</small></div>';
      return;
    }
    // 按开始时间倒序
    tasks.sort(function (a, b) { return (b.started_at || 0) - (a.started_at || 0); });
    list.innerHTML = tasks.map(function (t) {
      var statusClass = 'task-status-' + (t.status === 'running' ? 'running' : t.status === 'done' ? 'done' : 'failed');
      var statusText = t.status === 'running' ? '运行中' : t.status === 'done' ? '已完成' : t.status;
      var duration = formatDuration(t.started_at, t.ended_at);
      var actions = '';
      if (t.status === 'running') {
        actions += '<button class="btn-task-stop" data-id="' + t.id + '">停止</button>';
      }
      actions += '<button class="btn-task-log" data-id="' + t.id + '">日志</button>';
      if (t.status !== 'running') {
        actions += '<button class="btn-task-remove" data-id="' + t.id + '">删除</button>';
      }
      return '<div class="task-item">' +
        '<div class="task-item-header">' +
        '<span class="task-item-name">' + escapeHtml(t.command || t.id) + '</span>' +
        '<span class="task-item-status ' + statusClass + '">' + statusText + '</span>' +
        '</div>' +
        '<div class="task-item-meta">' +
        '<span>ID: ' + t.id.slice(0, 8) + '</span>' +
        '<span>用时: ' + duration + '</span>' +
        '</div>' +
        '<div class="task-item-actions">' + actions + '</div>' +
        '</div>';
    }).join('');

    // 绑定事件
    $$('.btn-task-stop').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var id = btn.getAttribute('data-id');
        api('/api/tasks/' + id + '/stop', { method: 'POST' }).then(function () { loadTasks(); });
      });
    });
    $$('.btn-task-remove').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var id = btn.getAttribute('data-id');
        api('/api/tasks/' + id + '/remove', { method: 'POST' }).then(function () { loadTasks(); });
      });
    });
    $$('.btn-task-log').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var id = btn.getAttribute('data-id');
        api('/api/tasks/' + id + '/output').then(function (data) {
          alert((data.lines || []).join('\n').slice(0, 3000));
        });
      });
    });
  }

  // ============================================================
  //  定时任务（Automations）
  // ============================================================
  var schedCache = [];
  var schedEditingId = null;

  function loadSched() {
    api('/api/automations').then(function (data) {
      schedCache = data.automations || [];
      renderSched(schedCache);
    }).catch(function () {
      $('#schedList').innerHTML = '<div class="tasks-empty">加载失败（需重启服务启用定时任务）</div>';
    });
  }

  function renderSched(items) {
    var list = $('#schedList');
    if (!items.length) {
      list.innerHTML = '<div class="tasks-empty">暂无定时任务<br><small>点 ➕ 新建：到点让 AI 跑提示词，或执行一条本地命令</small></div>';
      return;
    }
    list.innerHTML = items.map(function (t) {
      var kindIcon = t.kind === 'cmd' ? '⌨' : '🤖';
      var kindText = t.kind === 'cmd' ? '命令' : 'AI';
      var last = t.last_run ? new Date(t.last_run * 1000).toLocaleString() : '从未运行';
      var on = !!t.enabled;
      return '<div class="task-item sched-item' + (on ? '' : ' sched-off') + '">' +
        '<div class="task-item-header">' +
        '<span class="task-item-name">' + kindIcon + ' ' + escapeHtml(t.name) + '</span>' +
        '<span class="sched-toggle ' + (on ? 'on' : 'off') + '" data-id="' + escapeHtml(t.id) + '" title="点击启用/停用">' + (on ? '已启用' : '已停用') + '</span>' +
        '</div>' +
        '<div class="task-item-meta">' +
        '<span>' + kindText + ' · ' + escapeHtml(t.schedule_desc || '') + '</span>' +
        '<span>上次: ' + last + '</span>' +
        '</div>' +
        '<div class="task-item-actions">' +
        '<button class="btn-sched-run" data-id="' + escapeHtml(t.id) + '">立即运行</button>' +
        '<button class="btn-sched-history" data-id="' + escapeHtml(t.id) + '">历史</button>' +
        '<button class="btn-sched-edit" data-id="' + escapeHtml(t.id) + '">编辑</button>' +
        '<button class="btn-sched-del btn-delete" data-id="' + escapeHtml(t.id) + '">删除</button>' +
        '</div></div>';
    }).join('');

    $$('.sched-toggle').forEach(function (el) {
      el.addEventListener('click', function () {
        api('/api/automations/' + encodeURIComponent(el.getAttribute('data-id')) + '/toggle', { method: 'POST' })
          .then(function () { loadSched(); });
      });
    });
    $$('.btn-sched-run').forEach(function (el) {
      el.addEventListener('click', function () {
        var id = el.getAttribute('data-id');
        api('/api/automations/' + encodeURIComponent(id) + '/run', { method: 'POST' })
          .then(function (r) {
            if (r.ok) { showToast('已触发，AI 任务完成后会在会话列表出现', 'ok'); loadSched(); }
            else showToast(r.error || '触发失败', 'error');
          });
      });
    });
    $$('.btn-sched-history').forEach(function (el) {
      el.addEventListener('click', function () {
        var id = el.getAttribute('data-id');
        api('/api/automations/history').then(function (data) {
          var entries = (data.history || {})[id] || [];
          if (!entries.length) { alert('还没有运行记录'); return; }
          var lines = entries.slice().reverse().map(function (e) {
            var t = new Date(e.ts * 1000).toLocaleString();
            return (e.ok ? '✅' : '❌') + ' ' + t + '（' + (e.duration || 0) + 's）\n' + (e.text || '').slice(0, 300);
          });
          alert(lines.join('\n———\n').slice(0, 5000));
        });
      });
    });
    $$('.btn-sched-edit').forEach(function (el) {
      el.addEventListener('click', function () {
        var t = null;
        schedCache.forEach(function (x) { if (x.id === el.getAttribute('data-id')) t = x; });
        if (t) openSchedModal(t);
      });
    });
    $$('.btn-sched-del').forEach(function (el) {
      el.addEventListener('click', function () {
        var t = null;
        schedCache.forEach(function (x) { if (x.id === el.getAttribute('data-id')) t = x; });
        if (!t) return;
        if (!confirm('确定删除定时任务「' + t.name + '」？（不影响已生成的会话）')) return;
        api('/api/automations/' + encodeURIComponent(t.id), { method: 'DELETE' })
          .then(function () { loadSched(); });
      });
    });
  }

  function refreshSchedKind() {
    var kind = $('#schedKind').value;
    $('#schedPromptGroup').hidden = kind !== 'ai';
    $('#schedCmdGroup').hidden = kind !== 'cmd';
    $('#schedModelGroup').hidden = kind !== 'ai';
  }

  function refreshSchedType() {
    var ty = $('#schedType').value;
    $('#schedEveryGroup').hidden = ty !== 'interval';
    $('#schedDailyGroup').hidden = ty !== 'daily';
  }

  function fillSchedModels(selectedId) {
    var sel = $('#schedModel');
    sel.innerHTML = '<option value="">默认（当前激活模型）</option>';
    api('/api/config').then(function (cfg) {
      var models = cfg.models || [];
      var active = cfg.active_model_id || '';
      models.forEach(function (m) {
        var opt = document.createElement('option');
        opt.value = m.id || '';
        opt.textContent = (m.name || m.id || '模型') + (m.id === active ? '（当前激活）' : '');
        sel.appendChild(opt);
      });
      sel.value = selectedId || active || '';
    }).catch(function () {});
  }

  function openSchedModal(task) {
    schedEditingId = task ? task.id : null;
    $('#schedModalTitle').textContent = task ? '⏰ 编辑定时任务' : '⏰ 新建定时任务';
    $('#schedName').value = task ? task.name : '';
    $('#schedKind').value = task ? (task.kind || 'ai') : 'ai';
    $('#schedPrompt').value = task ? (task.prompt || '') : '';
    $('#schedCmd').value = task ? (task.command || '') : '';
    var isDaily = !!(task && task.daily_at);
    $('#schedType').value = isDaily ? 'daily' : 'interval';
    $('#schedEvery').value = (task && task.every_minutes) ? task.every_minutes : 60;
    $('#schedDaily').value = task && task.daily_at ? task.daily_at : '';
    $('#schedEnabled').checked = task ? !!task.enabled : true;
    refreshSchedKind();
    refreshSchedType();
    fillSchedModels(task ? task.model_id : null);
    openModal('schedModal');
  }

  function saveSched() {
    var kind = $('#schedKind').value;
    var ty = $('#schedType').value;
    var body = {
      id: schedEditingId || '',
      name: $('#schedName').value.trim(),
      kind: kind,
      prompt: kind === 'ai' ? $('#schedPrompt').value : '',
      command: kind === 'cmd' ? $('#schedCmd').value.trim() : '',
      every_minutes: ty === 'interval' ? Number($('#schedEvery').value) || null : null,
      daily_at: ty === 'daily' ? ($('#schedDaily').value || '') : null,
      model_id: kind === 'ai' ? ($('#schedModel').value || '') : '',
      enabled: $('#schedEnabled').checked
    };
    api('/api/automations', { method: 'POST', body: JSON.stringify(body) })
      .then(function (r) {
        if (r.ok) { closeModal('schedModal'); loadSched(); }
        else alert(r.error || '保存失败');
      })
      .catch(function (e) { alert('保存失败：' + e.message); });
  }

  function initSched() {
    $('#btnSchedNew').addEventListener('click', function () { openSchedModal(null); });
    $('#btnSchedRefresh').addEventListener('click', loadSched);
    $('#btnSchedSave').addEventListener('click', saveSched);
    $('#schedKind').addEventListener('change', refreshSchedKind);
    $('#schedType').addEventListener('change', refreshSchedType);
  }

  function escapeHtml(s) {
    if (!s) return '';
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function initTasks() {
    $('#btnTasksRefresh').addEventListener('click', function () {
      loadTasks().then(function (n) { showToast('已刷新：当前 ' + n + ' 个后台任务', 'ok'); });
    });
    $('#btnTasksCleanup').addEventListener('click', function () {
      api('/api/tasks/cleanup', { method: 'POST' }).then(function (r) {
        var n = (r && r.cleaned) || 0;
        showToast(n ? '已清理 ' + n + ' 个已结束任务' : '没有可清理的任务', 'ok');
        loadTasks();
      });
    });
    // 每 5 秒自动刷新
    setInterval(function () {
      var panel = $('#tasksPanel');
      if (panel && panel.classList.contains('active')) {
        loadTasks();
      }
    }, 5000);
  }

  // ============================================================
  //  MCP 管理
  // ============================================================
  function loadMcpServers() {
    api('/api/mcp/servers').then(function (data) {
      renderMcpList(data.servers || []);
    }).catch(function () {
      $('#mcpServerList').innerHTML = '<div class="mcp-empty">加载失败</div>';
    });
  }

  function renderMcpList(servers) {
    var list = $('#mcpServerList');
    // 后端返回的是数组；早期这里当成对象遍历，导致名称显示成下标 0/1、删除按钮也删不掉
    var arr = Array.isArray(servers) ? servers : Object.keys(servers || {}).map(function (k) {
      var v = servers[k];
      v.name = v.name || k;
      return v;
    });
    if (!arr.length) {
      list.innerHTML = '<div class="mcp-empty">暂无 MCP 服务器<br><small>点击「添加服务器」开始配置</small></div>';
      return;
    }
    list.innerHTML = arr.map(function (s) {
      var name = s.name || '';
      var transport = s.transport || 'stdio';
      var isRunning = s.status === 'connected' || s.connected === true;
      var statusClass = isRunning ? 'mcp-status-running' : 'mcp-status-stopped';
      var statusText = isRunning ? '已连接' : '未连接';
      var desc = transport === 'stdio'
        ? ((s.command || '') + ' ' + (s.args || []).join(' ')).trim()
        : (transport.toUpperCase() + ' · ' + (s.url || ''));
      return '<div class="mcp-item">' +
        '<div class="mcp-item-header">' +
        '<span class="mcp-item-name">' + escapeHtml(name) + '</span>' +
        '<span class="mcp-transport-tag">' + escapeHtml(transport) + '</span>' +
        '<span class="mcp-item-status ' + statusClass + '">' + statusText + '</span>' +
        '</div>' +
        '<div class="mcp-item-desc">' + escapeHtml(desc) + '</div>' +
        '<div class="mcp-item-actions">' +
        '<button class="btn-mcp-tools" data-name="' + name + '">工具列表</button>' +
        '<button class="btn-mcp-delete btn-delete" data-name="' + name + '">删除</button>' +
        '</div>' +
        '</div>';
    }).join('');

    $$('.btn-mcp-delete').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var name = btn.getAttribute('data-name');
        if (confirm('确定删除 MCP 服务器「' + name + '」？')) {
          api('/api/mcp/servers/' + encodeURIComponent(name), { method: 'DELETE' }).then(function () {
            loadMcpServers();
          });
        }
      });
    });
    $$('.btn-mcp-tools').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var name = btn.getAttribute('data-name');
        api('/api/mcp/servers/' + encodeURIComponent(name) + '/tools').then(function (data) {
          var tools = data.tools || [];
          var body;
          if (tools.length) {
            body = tools.map(function (t) {
              return '• ' + t.name + ' - ' + (t.description || '');
            }).join('\n');
          } else {
            body = '（没有拿到工具。常见原因：\n' +
              '1. 启动命令或参数填错，进程没起来\n' +
              '2. 服务器不支持 tools/list\n' +
              '3. 连接刚断开\n\n' +
              '建议：核对命令/参数后删除重加，或点「刷新」重试）';
          }
          alert('服务器「' + name + '」工具列表：\n\n' + body);
        });
      });
    });
  }

  // 切换 stdio / 远程时显示对应的字段组
  function syncMcpFields() {
    var t = $('#mcpTransport') ? $('#mcpTransport').value : 'stdio';
    var remote = (t === 'http' || t === 'sse');
    var stdioF = $('#mcpStdioFields');
    var remoteF = $('#mcpRemoteFields');
    if (stdioF) stdioF.hidden = remote;
    if (remoteF) remoteF.hidden = !remote;
  }

  function initMcp() {
    $('#btnMcpAdd').addEventListener('click', function () {
      $('#mcpModalTitle').textContent = '🔌 添加 MCP 服务器';
      $('#mcpName').value = '';
      $('#mcpCommand').value = '';
      $('#mcpArgs').value = '';
      $('#mcpUrl').value = '';
      $('#mcpHeaders').value = '';
      $('#mcpProxy').value = '';
      $('#mcpTransport').value = 'stdio';
      syncMcpFields();
      openModal('mcpModal');
    });
    $('#mcpTransport').addEventListener('change', syncMcpFields);
    $('#btnMcpRefresh').addEventListener('click', loadMcpServers);
    $('#btnMcpSave').addEventListener('click', function () {
      var name = $('#mcpName').value.trim();
      var transport = $('#mcpTransport').value;
      if (!name) {
        alert('请填写服务器名称');
        return;
      }
      var body = { name: name, transport: transport };
      if (transport === 'stdio') {
        var command = $('#mcpCommand').value.trim();
        var argsText = $('#mcpArgs').value.trim();
        if (!command) {
          alert('请填写启动命令');
          return;
        }
        body.command = command;
        body.args = argsText
          ? argsText.split('\n').map(function (s) { return s.trim(); }).filter(Boolean)
          : [];
      } else {
        var url = $('#mcpUrl').value.trim();
        if (!url) {
          alert('请填写服务地址');
          return;
        }
        if (!/^https?:\/\//i.test(url)) {
          alert('服务地址必须以 http:// 或 https:// 开头');
          return;
        }
        body.url = url;
        // 每行一条 "名称: 值"
        var headers = {};
        $('#mcpHeaders').value.split('\n').forEach(function (line) {
          var idx = line.indexOf(':');
          if (idx <= 0) return;
          var k = line.slice(0, idx).trim();
          var v = line.slice(idx + 1).trim();
          if (k) headers[k] = v;
        });
        body.headers = headers;
        body.proxy = $('#mcpProxy').value.trim();
      }
      api('/api/mcp/servers', {
        method: 'POST',
        body: JSON.stringify(body)
      }).then(function (data) {
        if (data.error) {
          alert('错误: ' + data.error);
          return;
        }
        closeModal('mcpModal');
        loadMcpServers();
      }).catch(function (e) {
        alert('保存失败: ' + (e && e.message ? e.message : e));
      });
    });
  }

  // ============================================================
  //  工作流（Workflow）
  // ============================================================
  var wfEditor = null;      // 编辑器里的工作流（深拷贝，含未保存改动）
  var wfRunId = null;       // 正在查看/轮询的运行 id
  var wfRunTimer = null;    // 运行进度轮询定时器

  function wfDeepCopy(o) { return JSON.parse(JSON.stringify(o)); }

  function loadWorkflows() {
    api('/api/workflows').then(function (data) {
      renderWfRuns(data.runs || []);
      renderWfList(data.workflows || []);
    }).catch(function () {
      $('#wfList').innerHTML = '<div class="mcp-empty">加载失败</div>';
      $('#wfRunsRecent').innerHTML = '';
    });
  }

  function renderWfRuns(runs) {
    var box = $('#wfRunsRecent');
    if (!runs.length) { box.innerHTML = ''; return; }
    var icon = { done: '✅', failed: '❌', running: '⏳' };
    box.innerHTML = '<div class="wf-runs-head">最近运行</div>' + runs.slice(0, 6).map(function (r) {
      return '<div class="wf-run-row" data-rid="' + r.run_id + '">' +
        '<span>' + (icon[r.status] || '⏳') + '</span>' +
        '<span class="wf-run-name">' + escapeHtml(r.workflow_name || '') + '</span>' +
        '<span class="wf-run-time">' + escapeHtml(r.started_at || '') + '</span>' +
        '<button class="btn-xs wf-run-view">查看</button>' +
        '</div>';
    }).join('');
    $$('.wf-run-view').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var rid = btn.parentElement.getAttribute('data-rid');
        openWfRunById(rid);
      });
    });
  }

  function renderWfList(flows) {
    var list = $('#wfList');
    if (!flows.length) {
      list.innerHTML = '<div class="mcp-empty">暂无工作流<br><small>点「新建工作流」把多步任务串成流水线</small></div>';
      return;
    }
    list.innerHTML = flows.map(function (w) {
      var n = (w.steps || []).length;
      return '<div class="mcp-item wf-item">' +
        '<div class="mcp-item-header">' +
        '<span class="mcp-item-name wf-item-name">' + escapeHtml(w.name || '') + '</span>' +
        '<span class="mcp-transport-tag">' + n + ' 步</span>' +
        '</div>' +
        '<div class="mcp-item-desc">' + escapeHtml(w.description || '') + '</div>' +
        '<div class="mcp-item-actions">' +
        '<button class="btn-xs btn-primary btn-wf-run" data-id="' + w.id + '">▶ 运行</button>' +
        '<button class="btn-xs btn-wf-edit" data-id="' + w.id + '">✏️ 编辑</button>' +
        '<button class="btn-xs btn-delete btn-wf-del" data-id="' + w.id + '">🗑 删除</button>' +
        '</div></div>';
    }).join('');
    $$('.btn-wf-run').forEach(function (b) {
      b.addEventListener('click', function () {
        var wf = flows.find(function (w) { return w.id === b.getAttribute('data-id'); });
        if (wf) openWfRun(wf);
      });
    });
    $$('.btn-wf-edit').forEach(function (b) {
      b.addEventListener('click', function () {
        var wf = flows.find(function (w) { return w.id === b.getAttribute('data-id'); });
        if (wf) openWfEditor(wf);
      });
    });
    $$('.btn-wf-del').forEach(function (b) {
      b.addEventListener('click', function () {
        var id = b.getAttribute('data-id');
        if (!confirm('确定删除这个工作流？')) return;
        api('/api/workflows/' + encodeURIComponent(id), { method: 'DELETE' }).then(loadWorkflows);
      });
    });
  }

  // ── 画布渲染（编辑器与运行弹窗共用） ──
  var WF_NODE_W = 176, WF_NODE_H = 56;

  function wfTopoLayers(steps) {
    var indeg = {}, children = {};
    steps.forEach(function (s) { indeg[s.id] = 0; children[s.id] = []; });
    steps.forEach(function (s) {
      (s.depends_on || []).forEach(function (d) {
        if (children[d]) { children[d].push(s.id); indeg[s.id]++; }
      });
    });
    var layers = [], cur = steps.filter(function (s) { return indeg[s.id] === 0; }).map(function (s) { return s.id; });
    while (cur.length) {
      layers.push(cur);
      var nxt = [];
      cur.forEach(function (sid) {
        (children[sid] || []).forEach(function (c) {
          indeg[c]--;
          if (indeg[c] === 0) nxt.push(c);
        });
      });
      cur = nxt;
    }
    return layers;
  }

  function wfDefaultPos(steps) {
    var pos = {};
    wfTopoLayers(steps).forEach(function (layer, depth) {
      layer.forEach(function (sid, row) {
        pos[sid] = { x: 20 + depth * 250, y: 16 + row * 92 };
      });
    });
    steps.forEach(function (s) { if (!pos[s.id]) pos[s.id] = { x: 20, y: 16 }; });
    return pos;
  }

  function renderWfCanvas(container, steps, states, opts) {
    opts = opts || {};
    if (!steps.length) {
      container.innerHTML = '<div class="wf-canvas-empty">添加步骤后，这里会画出流程图</div>';
      return;
    }
    var pos = {};
    var allLaid = steps.every(function (s) { return s.layout && typeof s.layout.x === 'number'; });
    if (allLaid) {
      steps.forEach(function (s) { pos[s.id] = { x: s.layout.x, y: s.layout.y }; });
    } else {
      pos = wfDefaultPos(steps);
    }
    var maxX = 0, maxY = 0;
    steps.forEach(function (s) {
      maxX = Math.max(maxX, pos[s.id].x + WF_NODE_W);
      maxY = Math.max(maxY, pos[s.id].y + WF_NODE_H);
    });
    var W = Math.max(maxX + 20, container.clientWidth || 640);
    var H = Math.max(maxY + 20, 260);

    var edges = '';
    steps.forEach(function (s) {
      (s.depends_on || []).forEach(function (d) {
        if (!pos[d]) return;
        var x1 = pos[d].x + WF_NODE_W, y1 = pos[d].y + WF_NODE_H / 2;
        var x2 = pos[s.id].x, y2 = pos[s.id].y + WF_NODE_H / 2;
        var mx = (x1 + x2) / 2;
        edges += '<path class="wf-edge" data-src="' + d + '" data-dst="' + s.id + '" d="M' + x1 + ' ' + y1 +
          ' C ' + mx + ' ' + y1 + ', ' + mx + ' ' + y2 + ', ' + x2 + ' ' + y2 + '"/>';
      });
    });

    var nodes = steps.map(function (s) {
      var st = states ? (states[s.id] || {}).status : null;
      var cls = 'wf-node' + (st ? ' wf-node-' + st : '') + (opts.draggable ? ' wf-node-drag' : '');
      return '<div class="' + cls + '" data-sid="' + s.id + '" style="left:' + pos[s.id].x +
        'px;top:' + pos[s.id].y + 'px;width:' + WF_NODE_W + 'px;height:' + WF_NODE_H + 'px;">' +
        '<div class="wf-node-name">' + escapeHtml(s.name || s.id) + '</div>' +
        '<div class="wf-node-sub">' + escapeHtml(s.id) + ' · ' +
        ({ all: '全部工具', read: '只读', none: '无工具' }[s.tools] || s.tools) +
        (st && st !== 'ok' && st !== 'pending' ? ' · ' + st : '') + '</div>' +
        '</div>';
    }).join('');

    container.innerHTML = '<svg class="wf-edges" width="' + W + '" height="' + H + '">' + edges + '</svg>' + nodes;

    if (opts.draggable) {
      container.querySelectorAll('.wf-node').forEach(function (node) {
        node.addEventListener('mousedown', function (ev) {
          ev.preventDefault();
          var sid = node.getAttribute('data-sid');
          var sx = ev.clientX, sy = ev.clientY;
          var ox = parseInt(node.style.left, 10), oy = parseInt(node.style.top, 10);
          function onMove(e2) {
            node.style.left = Math.max(0, ox + e2.clientX - sx) + 'px';
            node.style.top = Math.max(0, oy + e2.clientY - sy) + 'px';
            container.querySelectorAll('.wf-edge').forEach(function (p) {
              var from = pos[p.getAttribute('data-src')], to = pos[p.getAttribute('data-dst')];
              if (p.getAttribute('data-src') === sid) { from = { x: parseInt(node.style.left, 10), y: parseInt(node.style.top, 10) }; }
              if (p.getAttribute('data-dst') === sid) { to = { x: parseInt(node.style.left, 10), y: parseInt(node.style.top, 10) }; }
              var x1 = from.x + WF_NODE_W, y1 = from.y + WF_NODE_H / 2;
              var x2 = to.x, y2 = to.y + WF_NODE_H / 2;
              var mx = (x1 + x2) / 2;
              p.setAttribute('d', 'M' + x1 + ' ' + y1 + ' C ' + mx + ' ' + y1 + ', ' + mx + ' ' + y2 + ', ' + x2 + ' ' + y2);
            });
          }
          function onUp(e2) {
            document.removeEventListener('mousemove', onMove);
            document.removeEventListener('mouseup', onUp);
            var step = wfEditor.steps.find(function (s) { return s.id === sid; });
            if (step) step.layout = { x: parseInt(node.style.left, 10), y: parseInt(node.style.top, 10) };
          }
          document.addEventListener('mousemove', onMove);
          document.addEventListener('mouseup', onUp);
        });
      });
    }
  }

  // ── 编辑器 ──
  function openWfEditor(wf) {
    wfEditor = wfDeepCopy(wf || { name: '', description: '', steps: [] });
    $('#wfModalTitle').textContent = wf ? '🪄 编辑工作流' : '🪄 新建工作流';
    $('#wfName').value = wfEditor.name || '';
    $('#wfDesc').value = wfEditor.description || '';
    if (!wfEditor.steps.length) wfAddStep();
    renderWfStepsEditor();
    renderWfCanvas($('#wfCanvas'), wfEditor.steps, null, { draggable: true });
    openModal('wfModal');
  }

  function wfAddStep() {
    var n = wfEditor.steps.length + 1;
    var sid = 's' + n;
    while (wfEditor.steps.some(function (s) { return s.id === sid; })) { n++; sid = 's' + n; }
    wfEditor.steps.push({
      id: sid, name: '步骤 ' + n, prompt: '', mode: 'standard', tools: 'all',
      model_id: '', depends_on: [], when: '', stop_on_error: true, layout: null
    });
    renderWfStepsEditor();
    renderWfCanvas($('#wfCanvas'), wfEditor.steps, null, { draggable: true });
  }

  function renderWfStepsEditor() {
    var box = $('#wfSteps');
    box.innerHTML = wfEditor.steps.map(function (s, i) {
      var others = wfEditor.steps.filter(function (x) { return x.id !== s.id; });
      var depBoxes = others.length ? others.map(function (x) {
        var on = (s.depends_on || []).indexOf(x.id) >= 0;
        return '<label class="wf-dep-chk"><input type="checkbox" data-dep="' + x.id + '"' + (on ? ' checked' : '') + '> ' +
          escapeHtml(x.name) + ' (' + x.id + ')</label>';
      }).join('') : '<span class="wf-dep-none">（暂无其它步骤）</span>';
      return '<div class="wf-step-card" data-sid="' + s.id + '">' +
        '<div class="wf-step-head">' +
        '<span class="wf-step-id">' + escapeHtml(s.id) + '</span>' +
        '<input class="form-input wf-f-name" value="' + escapeHtml(s.name) + '" placeholder="步骤名">' +
        '<button class="btn-xs btn-delete wf-step-del">✕</button>' +
        '</div>' +
        '<textarea class="form-input wf-f-prompt" rows="3" placeholder="这一步要做什么？可用 {{input}}、{{其它步骤ID.output}}">' + escapeHtml(s.prompt) + '</textarea>' +
        '<div class="wf-step-grid">' +
        '<label>模式<select class="form-input wf-f-mode">' +
        ['fast:快速(5轮)', 'standard:标准(12轮)', 'deep:深度(25轮)'].map(function (m) {
          var v = m.split(':')[0], t = m.split(':')[1];
          return '<option value="' + v + '"' + (s.mode === v ? ' selected' : '') + '>' + t + '</option>';
        }).join('') + '</select></label>' +
        '<label>工具<select class="form-input wf-f-tools">' +
        '<option value="all"' + (s.tools === 'all' ? ' selected' : '') + '>全部</option>' +
        '<option value="read"' + (s.tools === 'read' ? ' selected' : '') + '>只读</option>' +
        '<option value="none"' + (s.tools === 'none' ? ' selected' : '') + '>无（纯生成）</option>' +
        '</select></label>' +
        '<label>指定模型 ID（可空）<input class="form-input wf-f-model" value="' + escapeHtml(s.model_id || '') + '" placeholder="留空用当前模型"></label>' +
        '<label>when 条件（可空）<input class="form-input wf-f-when" value="' + escapeHtml(s.when || '') + '" placeholder="如 {{s1.ok}} == false"></label>' +
        '</div>' +
        '<div class="wf-step-deps"><span class="wf-dep-label">依赖：</span>' + depBoxes + '</div>' +
        '<label class="wf-dep-chk"><input type="checkbox" class="wf-f-stop"' + (s.stop_on_error ? ' checked' : '') + '> 本步失败即终止整个工作流</label>' +
        '</div>';
    }).join('');

    box.querySelectorAll('.wf-step-del').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var sid = btn.closest('.wf-step-card').getAttribute('data-sid');
        wfEditor.steps = wfEditor.steps.filter(function (s) { return s.id !== sid; });
        wfEditor.steps.forEach(function (s) {
          s.depends_on = (s.depends_on || []).filter(function (d) { return d !== sid; });
        });
        renderWfStepsEditor();
        renderWfCanvas($('#wfCanvas'), wfEditor.steps, null, { draggable: true });
      });
    });
  }

  function collectWfEditor() {
    wfEditor.name = $('#wfName').value.trim();
    wfEditor.description = $('#wfDesc').value.trim();
    $$('#wfSteps .wf-step-card').forEach(function (card) {
      var sid = card.getAttribute('data-sid');
      var step = wfEditor.steps.find(function (s) { return s.id === sid; });
      if (!step) return;
      step.name = card.querySelector('.wf-f-name').value.trim() || sid;
      step.prompt = card.querySelector('.wf-f-prompt').value;
      step.mode = card.querySelector('.wf-f-mode').value;
      step.tools = card.querySelector('.wf-f-tools').value;
      step.model_id = card.querySelector('.wf-f-model').value.trim();
      step.when = card.querySelector('.wf-f-when').value.trim();
      step.stop_on_error = card.querySelector('.wf-f-stop').checked;
      step.depends_on = [].map.call(card.querySelectorAll('input[data-dep]:checked'), function (c) {
        return c.getAttribute('data-dep');
      });
    });
    return wfEditor;
  }

  function saveWf() {
    var wf = collectWfEditor();
    if (!wf.steps.length) { alert('至少添加一个步骤'); return; }
    api('/api/workflows', { method: 'POST', body: JSON.stringify({ workflow: wf }) })
      .then(function (data) {
        if (data.error) { alert('保存失败: ' + data.error); return; }
        closeModal('wfModal');
        loadWorkflows();
      })
      .catch(function (e) { alert('保存失败: ' + (e && e.message ? e.message : e)); });
  }

  // ── 运行 ──
  function openWfRun(wf) {
    wfRunId = null;
    if (wfRunTimer) { clearInterval(wfRunTimer); wfRunTimer = null; }
    $('#wfRunTitle').textContent = '🪄 运行工作流 · ' + (wf.name || '');
    $('#wfRunVars').value = '';
    $('#wfRunSteps').innerHTML = '';
    $('#btnWfRunStart').hidden = false;
    $('#btnWfAbort').hidden = true;
    $('#wfRunSetup').hidden = false;
    renderWfCanvas($('#wfRunCanvas'), wf.steps || [], null, { draggable: false });
    $('#wfRunModal')._wf = wf;
    openModal('wfRunModal');
  }

  var wfOpening = false; // 防连点：一次只允许一个「查看」请求在途

  function openWfRunById(rid) {
    if (wfOpening) return;
    wfOpening = true;
    api('/api/workflows/runs/' + encodeURIComponent(rid)).then(function (data) {
      wfOpening = false;
      var run = data.run;
      if (!run) { alert('运行记录不存在'); return; }
      $('#wfRunTitle').textContent = '🪄 ' + (run.workflow_name || '工作流') + ' · ' + (run.status === 'running' ? '运行中' : run.status === 'done' ? '已完成' : '失败');
      $('#wfRunSetup').hidden = true;
      $('#btnWfRunStart').hidden = run.status !== 'running';
      $('#btnWfAbort').hidden = run.status !== 'running';
      openModal('wfRunModal'); // 内容就绪后必须真正打开弹窗（此前缺失导致点「查看」无反应）
      wfRunId = rid;
      // 优先用运行记录里内嵌的步骤结构快照；老记录才回退查工作流定义
      if (run.workflow_steps && run.workflow_steps.length) {
        renderWfRunView(run, run.workflow_steps);
      } else {
        api('/api/workflows').then(function (d) {
          var wf = (d.workflows || []).find(function (w) { return w.id === run.workflow_id; });
          renderWfRunView(run, wf ? wf.steps : null);
        }).catch(function () { renderWfRunView(run, null); });
      }
      if (run.status === 'running') startWfPoll();
    }).catch(function (e) {
      wfOpening = false;
      var msg = (e && e.message) || String(e);
      if (msg.indexOf('Failed to fetch') >= 0) {
        alert('无法连接服务（可能服务已停止）。请刷新页面；若仍不行，请重新运行 start.bat 启动服务。');
      } else {
        alert('加载失败: ' + msg);
      }
    });
  }

  function renderWfRunView(run, stepsFallback) {
    var steps = stepsFallback;
    if (!steps) {
      // 运行记录里没有步骤结构时，从 steps 状态键重建骨架
      steps = Object.keys(run.steps || {}).map(function (sid) { return { id: sid, name: sid, tools: 'all', depends_on: [] }; });
    }
    renderWfCanvas($('#wfRunCanvas'), steps, run.steps, { draggable: false });
    var box = $('#wfRunSteps');
    box.innerHTML = steps.map(function (s) {
      var st = (run.steps || {})[s.id] || { status: 'pending', output: '', error: '' };
      var icon = { ok: '✅', failed: '❌', running: '⏳', skipped: '⏭', pending: '⏸' }[st.status] || '⏸';
      var detail = (st.error ? '⚠ ' + st.error + '\n\n' : '') + (st.output || '（暂无输出）');
      return '<details class="wf-run-step wf-runstep-' + st.status + '">' +
        '<summary>' + icon + ' ' + escapeHtml(s.name || s.id) +
        ' <span class="wf-run-meta">' + st.status + (st.turns ? ' · ' + st.turns + ' 轮' : '') + '</span></summary>' +
        '<pre class="wf-run-out">' + escapeHtml(detail) + '</pre>' +
        '</details>';
    }).join('');
  }

  function startWfRun() {
    var wf = $('#wfRunModal')._wf;
    if (!wf) return;
    var variables = {};
    $('#wfRunVars').value.split('\n').forEach(function (line) {
      line = line.trim();
      if (!line) return;
      var idx = line.indexOf(':');
      if (idx > 0) variables[line.slice(0, idx).trim()] = line.slice(idx + 1).trim();
      else variables['input'] = variables['input'] ? variables['input'] + '\n' + line : line;
    });
    $('#btnWfRunStart').disabled = true;
    api('/api/workflows/' + encodeURIComponent(wf.id) + '/run', {
      method: 'POST', body: JSON.stringify({ variables: variables })
    }).then(function (data) {
      if (data.error) { alert('启动失败: ' + data.error); $('#btnWfRunStart').disabled = false; return; }
      wfRunId = data.run_id;
      $('#wfRunSetup').hidden = true;
      $('#btnWfAbort').hidden = false;
      startWfPoll();
    }).catch(function (e) {
      alert('启动失败: ' + (e && e.message ? e.message : e));
      $('#btnWfRunStart').disabled = false;
    });
  }

  function startWfPoll() {
    if (wfRunTimer) clearInterval(wfRunTimer);
    var failCount = 0; // 连续失败计数：断线后自动停止，不打死端口
    wfRunTimer = setInterval(function () {
      if (!wfRunId) { clearInterval(wfRunTimer); wfRunTimer = null; return; }
      api('/api/workflows/runs/' + encodeURIComponent(wfRunId)).then(function (data) {
        failCount = 0;
        var run = data.run;
        if (!run) return;
        var wf = $('#wfRunModal')._wf;
        renderWfRunView(run, (run.workflow_steps && run.workflow_steps.length) ? run.workflow_steps : (wf && wf.id === run.workflow_id ? wf.steps : null));
        if (run.status !== 'running') {
          clearInterval(wfRunTimer); wfRunTimer = null;
          $('#btnWfAbort').hidden = true;
          $('#btnWfRunStart').hidden = false;
          $('#btnWfRunStart').disabled = false;
        }
      }).catch(function () {
        failCount++;
        if (failCount >= 3) {
          clearInterval(wfRunTimer); wfRunTimer = null;
          $('#wfRunTitle').textContent += ' · ⚠ 连接已断开，进度停止刷新';
        }
      });
    }, 2000);
  }

  function abortWfRun() {
    if (!wfRunId) return;
    if (!confirm('确定中止这个工作流？')) return;
    api('/api/workflows/runs/' + encodeURIComponent(wfRunId) + '/abort', {
      method: 'POST', body: JSON.stringify({})
    }).then(function () { /* 轮询会拿到最终状态 */ });
  }

  function initWf() {
    $('#btnWfCreate').addEventListener('click', function () { openWfEditor(null); });
    $('#btnWfRefresh').addEventListener('click', loadWorkflows);
    $('#btnWfAddStep').addEventListener('click', wfAddStep);
    $('#btnWfSave').addEventListener('click', saveWf);
    $('#btnWfRunStart').addEventListener('click', startWfRun);
    $('#btnWfAbort').addEventListener('click', abortWfRun);
  }

  // ============================================================
  //  Skills 管理
  // ============================================================
  function loadSkills() {
    api('/api/skills').then(function (data) {
      renderSkillsList(data.skills || []);
    }).catch(function () {
      $('#skillsList').innerHTML = '<div class="skills-empty">加载失败</div>';
    });
  }

  function renderSkillsList(skills) {
    var list = $('#skillsList');
    if (!skills.length) {
      list.innerHTML = '<div class="skills-empty">暂无技能<br><small>点击「创建技能」开始</small></div>';
      return;
    }
    list.innerHTML = skills.map(function (s) {
      var triggers = (s.triggers || []).slice(0, 4).map(function (t) {
        return '<span class="skill-trigger-tag">' + escapeHtml(t) + '</span>';
      }).join('');
      // 技能来源：内置（随产品发布）/ 用户级（跨项目）/ 项目级。
      // 只有项目级的能在本项目的界面里增删改 —— 另外两种动的是别人的文件。
      var src = s.source || 'project';
      var srcText = src === 'builtin' ? '内置' : (src === 'user' ? '用户' : '项目');
      var badge = '<span class="skill-source-tag skill-source-' + src + '" title="' +
        (src === 'builtin' ? '随产品发布，所有项目可用'
          : (src === 'user' ? '用户级技能，所有项目可用' : '仅当前项目可用')) + '">' +
        srcText + '</span>';
      var actions = src === 'project'
        ? '<div class="skill-item-actions">' +
          '<button class="btn-skill-edit" data-id="' + s.id + '">编辑</button>' +
          '<button class="btn-skill-delete btn-delete" data-id="' + s.id + '">删除</button>' +
          '</div>'
        : '<div class="skill-item-actions"><span class="skill-readonly">' +
          (src === 'builtin' ? '随产品提供，不可在此编辑' : '用户级技能，不可在此编辑') +
          '</span></div>';
      return '<div class="skill-item">' +
        '<div class="skill-item-header">' +
        '<span class="skill-item-name">' + escapeHtml(s.name || s.id) + '</span>' +
        badge +
        '</div>' +
        // 调用 token：用户想知道"显式调用到底该打什么"时一眼就能看到，点一下直接填进输入框
        '<div class="skill-item-invoke">' +
        '<span class="skill-invoke-chip" data-invoke="' + escapeHtml(s.id) + '" ' +
        'title="点一下填入输入框；也可以在输入框里直接打这个">$' + escapeHtml(s.id) + '</span>' +
        '</div>' +
        '<div class="skill-item-desc" title="' + escapeHtml(s.description || '') + '">' +
        escapeHtml(s.description || '') + '</div>' +
        (triggers ? '<div class="skill-item-triggers">' + triggers + '</div>' : '') +
        actions +
        '</div>';
    }).join('');

    // 点 token 把它填进聊天输入框（找不到输入框就退回复制）
    $$('.skill-invoke-chip').forEach(function (chip) {
      chip.addEventListener('click', function () {
        var id = chip.getAttribute('data-invoke') || '';
        if (!id) return;
        var token = '$' + id + ' ';
        var input = $('#input');
        if (!input) { copyText(token, chip); return; }
        try {
          var v = input.value || '';
          var pos = (typeof input.selectionStart === 'number') ? input.selectionStart : v.length;
          input.value = v.slice(0, pos) + token + v.slice(pos);
          var np = pos + token.length;
          input.focus();
          input.setSelectionRange(np, np);
          input.dispatchEvent(new Event('input', { bubbles: true }));
          flashChip(chip, '已填入 ✓');
        } catch (_) {
          copyText(token, chip);
        }
      });
    });

    $$('.btn-skill-edit').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var id = btn.getAttribute('data-id');
        api('/api/skills/' + encodeURIComponent(id)).then(function (s) {
          $('#skillModalTitle').textContent = '🧩 编辑技能';
          $('#skillId').value = s.id || '';
          $('#skillName').value = s.name || '';
          $('#skillTriggers').value = (s.triggers || []).join(', ');
          $('#skillDescription').value = s.description || '';
          $('#skillContent').value = s.content || '';
          $('#skillId').readOnly = true;
          openModal('skillModal');
        });
      });
    });
    $$('.btn-skill-delete').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var id = btn.getAttribute('data-id');
        if (confirm('确定删除技能「' + id + '」？')) {
          api('/api/skills/' + encodeURIComponent(id), { method: 'DELETE' }).then(function () {
            loadSkills();
          });
        }
      });
    });
  }

  function initSkills() {
    $('#btnSkillCreate').addEventListener('click', function () {
      $('#skillModalTitle').textContent = '🧩 创建技能';
      $('#skillId').value = '';
      $('#skillId').readOnly = false;
      $('#skillName').value = '';
      $('#skillTriggers').value = '';
      $('#skillDescription').value = '';
      $('#skillContent').value = '';
      openModal('skillModal');
    });
    $('#btnSkillRefresh').addEventListener('click', loadSkills);
    $('#btnSkillSave').addEventListener('click', function () {
      var id = $('#skillId').value.trim();
      var name = $('#skillName').value.trim();
      var triggersText = $('#skillTriggers').value.trim();
      var description = $('#skillDescription').value.trim();
      var content = $('#skillContent').value.trim();
      if (!id || !name || !content) {
        alert('请填写 ID、名称和内容');
        return;
      }
      var triggers = triggersText ? triggersText.split(',').map(function (s) { return s.trim(); }).filter(Boolean) : [];
      api('/api/skills', {
        method: 'POST',
        body: JSON.stringify({
          id: id, name: name, triggers: triggers,
          description: description, content: content
        })
      }).then(function (data) {
        if (data.error) {
          alert('错误: ' + data.error);
          return;
        }
        closeModal('skillModal');
        loadSkills();
      });
    });
  }

  // ============================================================
  //  Diff 分组视图
  // ============================================================
  function initDiffGroups() {
    $$('.diff-view-tab').forEach(function (tab) {
      tab.addEventListener('click', function () {
        var view = tab.getAttribute('data-dview');
        $$('.diff-view-tab').forEach(function (t) { t.classList.remove('active'); });
        tab.classList.add('active');
        $('#diffFileListView').classList.toggle('active', view === 'files');
        $('#diffGroupListView').classList.toggle('active', view === 'groups');
        if (view === 'groups') {
          loadDiffGroups();
        }
      });
    });
  }

  function loadDiffGroups() {
    // 从当前 URL 拿 conv_id
    var convId = state.convId || '';
    if (!convId) {
      $('#diffGroupList').innerHTML = '<div class="diff-empty" style="padding:24px;"><div class="diff-empty-icon">📂</div><div class="diff-empty-title">无对话</div></div>';
      return;
    }
    api('/api/diffs/' + encodeURIComponent(convId) + '/groups').then(function (data) {
      renderDiffGroups(data.groups || []);
    }).catch(function () {
      // 可能还没有 diff 数据，显示空状态
    });
  }

  function renderDiffGroups(groups) {
    var list = $('#diffGroupList');
    if (!groups.length) {
      list.innerHTML = '<div class="diff-empty" style="padding:24px;"><div class="diff-empty-icon">📂</div><div class="diff-empty-title">暂无分组</div><div class="diff-empty-hint">有更多文件变更时会自动按模块分组</div></div>';
      return;
    }
    list.innerHTML = groups.map(function (g, idx) {
      var files = (g.files || []).map(function (f) {
        return '<div class="diff-group-file">' +
          '<span>' + escapeHtml(f.path || f) + '</span>' +
          '<span class="diff-group-file-stats">' +
          '<span class="stat-add">+' + (f.additions || 0) + '</span> ' +
          '<span class="stat-del">-' + (f.deletions || 0) + '</span>' +
          '</span></div>';
      }).join('');
      return '<div class="diff-group-item">' +
        '<div class="diff-group-header" data-gidx="' + idx + '">' +
        '<span class="diff-group-name">📂 ' + escapeHtml(g.name || '') + '</span>' +
        '<div class="diff-group-stats">' +
        '<span>' + g.file_count + ' 个文件</span>' +
        '<span class="stat-add">+' + (g.additions || 0) + '</span>' +
        '<span class="stat-del">-' + (g.deletions || 0) + '</span>' +
        '<div class="diff-group-actions">' +
        '<button class="btn-group-accept" data-gname="' + escapeHtml(g.name || '') + '">接受</button>' +
        '<button class="btn-group-reject" data-gname="' + escapeHtml(g.name || '') + '">拒绝</button>' +
        '</div>' +
        '</div>' +
        '</div>' +
        '<div class="diff-group-files" id="group-files-' + idx + '">' + files + '</div>' +
        '</div>';
    }).join('');

    // 折叠/展开
    $$('.diff-group-header').forEach(function (h) {
      h.addEventListener('click', function (e) {
        if (e.target.tagName === 'BUTTON') return;
        var idx = h.getAttribute('data-gidx');
        var files = document.getElementById('group-files-' + idx);
        if (files) files.classList.toggle('open');
      });
    });
    // 批量接受/拒绝
    var convId = state.convId || '';
    $$('.btn-group-accept').forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        e.stopPropagation();
        var gname = btn.getAttribute('data-gname');
        if (!convId) return;
        api('/api/diffs/' + encodeURIComponent(convId) + '/batch', {
          method: 'POST',
          body: JSON.stringify({ action: 'accept_group', group: gname })
        }).then(function () {
          loadDiffGroups();
          // 通知主视图也刷新
          // refresh handled by app.js
        });
      });
    });
    $$('.btn-group-reject').forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        e.stopPropagation();
        var gname = btn.getAttribute('data-gname');
        if (!convId) return;
        api('/api/diffs/' + encodeURIComponent(convId) + '/batch', {
          method: 'POST',
          body: JSON.stringify({ action: 'reject_group', group: gname })
        }).then(function () {
          loadDiffGroups();
          // refresh handled by app.js
        });
      });
    });
  }

  // ============================================================
  //  白名单管理
  // ============================================================
  function loadWhitelist() {
    api('/api/fs/whitelist').then(function (data) {
      renderWhitelist(data);
    }).catch(function () {
      $('#whitelistList').innerHTML = '<div class="whitelist-empty">加载失败</div>';
    });
  }

  function renderWhitelist(data) {
    var list = $('#whitelistList');
    var dirs = data.directories || [];
    if (!dirs.length) {
      list.innerHTML = '<div class="whitelist-empty">暂无白名单目录</div>';
    } else {
      list.innerHTML = dirs.map(function (d) {
        return '<div class="whitelist-item">' +
          '<span class="whitelist-item-path">' + escapeHtml(d) + '</span>' +
          '<button class="btn-wl-remove" data-dir="' + escapeHtml(d) + '">移除</button>' +
          '</div>';
      }).join('');
      $$('.btn-wl-remove').forEach(function (btn) {
        btn.addEventListener('click', function () {
          var dir = btn.getAttribute('data-dir');
          if (confirm('确定从白名单移除「' + dir + '」？')) {
            api('/api/fs/whitelist', {
              method: 'DELETE',
              body: JSON.stringify({ directory: dir })
            }).then(function () { loadWhitelist(); });
          }
        });
      });
    }
    // 模式选择
    $('#wlModeSelect').value = data.mode || 'project_only';
    // 允许的目录列表
    var allowed = data.allowed_dirs || [];
    $('#wlAllowedDirs').innerHTML = allowed.map(function (d) {
      return '• ' + escapeHtml(d);
    }).join('<br>');
  }

  function initWhitelist() {
    $('#btnWhitelistAdd').addEventListener('click', function () {
      $('#wlDirInput').value = '';
      openModal('whitelistModal');
    });
    $('#btnWhitelistRefresh').addEventListener('click', loadWhitelist);
    $('#btnWhitelistSave').addEventListener('click', function () {
      var dir = $('#wlDirInput').value.trim();
      if (!dir) { alert('请输入目录路径'); return; }
      api('/api/fs/whitelist', {
        method: 'POST',
        body: JSON.stringify({ directory: dir })
      }).then(function (res) {
        if (res.ok) {
          closeModal('whitelistModal');
          loadWhitelist();
        } else {
          alert(res.error || '添加失败');
        }
      });
    });
    $('#btnWlModeSave').addEventListener('click', function () {
      var mode = $('#wlModeSelect').value;
      api('/api/fs/whitelist/mode', {
        method: 'POST',
        body: JSON.stringify({ mode: mode })
      }).then(function (res) {
        if (res.ok) {
          loadWhitelist();
          alert('已切换为：' + mode);
        } else {
          alert(res.error || '设置失败');
        }
      });
    });
  }

  // ============================================================
  //  规则管理
  // ============================================================
  function loadRules() {
    api('/api/rules').then(function (data) {
      renderRules(data.rules || []);
    }).catch(function () {
      $('#rulesList').innerHTML = '<div class="rules-empty">加载失败</div>';
    });
  }

  function renderRules(rules) {
    var list = $('#rulesList');
    if (!rules.length) {
      list.innerHTML = '<div class="rules-empty">暂无规则文件<br><small>创建规则文件来指导 AI 的行为</small></div>';
      return;
    }
    list.innerHTML = rules.map(function (r) {
      var time = r.mtime ? new Date(r.mtime * 1000).toLocaleString() : '';
      return '<div class="rule-item" data-name="' + escapeHtml(r.name) + '">' +
        '<div class="rule-item-name">' + escapeHtml(r.name) + '</div>' +
        '<div class="rule-item-meta">' +
        '<span>' + (r.size || 0) + ' 字</span>' +
        '<span>' + time + '</span>' +
        '</div>' +
        '<div class="rule-item-actions">' +
        '<button class="btn-rule-edit" data-name="' + escapeHtml(r.name) + '">编辑</button>' +
        '<button class="btn-rule-delete btn-delete" data-name="' + escapeHtml(r.name) + '">删除</button>' +
        '</div>' +
        '</div>';
    }).join('');

    $$('.btn-rule-edit').forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        e.stopPropagation();
        var name = btn.getAttribute('data-name');
        // 获取内容
        api('/api/rules').then(function (data) {
          var rule = (data.rules || []).find(function (r) { return r.name === name; });
          if (rule) {
            $('#ruleModalTitle').textContent = '📜 编辑规则';
            $('#ruleName').value = rule.name.replace(/\.md$/, '');
            $('#ruleName').readOnly = true;
            $('#ruleContent').value = rule.content || '';
            openModal('ruleModal');
          }
        });
      });
    });
    $$('.btn-rule-delete').forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        e.stopPropagation();
        var name = btn.getAttribute('data-name');
        if (confirm('确定删除规则「' + name + '」？')) {
          api('/api/rules', {
            method: 'DELETE',
            body: JSON.stringify({ name: name })
          }).then(function () { loadRules(); });
        }
      });
    });
  }

  function initRules() {
    $('#btnRuleCreate').addEventListener('click', function () {
      $('#ruleModalTitle').textContent = '📜 新建规则';
      $('#ruleName').value = '';
      $('#ruleName').readOnly = false;
      $('#ruleContent').value = '';
      openModal('ruleModal');
    });
    $('#btnRuleRefresh').addEventListener('click', loadRules);
    $('#btnRuleSave').addEventListener('click', function () {
      var name = $('#ruleName').value.trim();
      var content = $('#ruleContent').value;
      if (!name) { alert('请输入文件名'); return; }
      api('/api/rules', {
        method: 'POST',
        body: JSON.stringify({ name: name, content: content })
      }).then(function (res) {
        if (res.ok) {
          closeModal('ruleModal');
          loadRules();
        } else {
          alert(res.error || '保存失败');
        }
      });
    });
  }

  // ============================================================
  //  自定义 Slash 命令
  // ============================================================
  function loadSlashCommands() {
    api('/api/slash-commands').then(function (data) {
      renderSlashList(data.commands || []);
    }).catch(function () {
      $('#slashListPanel').innerHTML = '<div class="slash-empty">加载失败</div>';
    });
  }

  function renderSlashList(commands) {
    var list = $('#slashListPanel');
    if (!commands.length) {
      list.innerHTML = '<div class="slash-empty">暂无自定义命令<br><small>创建快捷命令提高效率</small></div>';
      return;
    }
    list.innerHTML = commands.map(function (c) {
      return '<div class="slash-item">' +
        '<div class="slash-item-name">' + escapeHtml(c.name) + '</div>' +
        '<div class="slash-item-desc">' + escapeHtml(c.description || '(无描述)') + '</div>' +
        '<div class="slash-item-actions">' +
        '<button class="btn-slash-edit" data-name="' + escapeHtml(c.name) + '">编辑</button>' +
        '<button class="btn-slash-delete btn-delete" data-name="' + escapeHtml(c.name) + '">删除</button>' +
        '</div>' +
        '</div>';
    }).join('');

    $$('.btn-slash-edit').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var name = btn.getAttribute('data-name');
        api('/api/slash-commands').then(function (data) {
          var cmd = (data.commands || []).find(function (c) { return c.name === name; });
          if (cmd) {
            $('#slashModalTitle').textContent = '⚡ 编辑斜杠命令';
            $('#slashName').value = cmd.name.replace(/^\//, '');
            $('#slashName').readOnly = true;
            $('#slashDesc').value = cmd.description || '';
            $('#slashPrompt').value = cmd.prompt || '';
            openModal('slashModal');
          }
        });
      });
    });
    $$('.btn-slash-delete').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var name = btn.getAttribute('data-name');
        if (confirm('确定删除命令「' + name + '」？')) {
          api('/api/slash-commands', {
            method: 'DELETE',
            body: JSON.stringify({ name: name })
          }).then(function () { loadSlashCommands(); document.dispatchEvent(new CustomEvent('slash-commands-changed')); });
        }
      });
    });
  }

  function initSlash() {
    $('#btnSlashCreate').addEventListener('click', function () {
      $('#slashModalTitle').textContent = '⚡ 新建斜杠命令';
      $('#slashName').value = '';
      $('#slashName').readOnly = false;
      $('#slashDesc').value = '';
      $('#slashPrompt').value = '';
      openModal('slashModal');
    });
    $('#btnSlashRefresh').addEventListener('click', loadSlashCommands);
    $('#btnSlashSave').addEventListener('click', function () {
      var name = $('#slashName').value.trim();
      var desc = $('#slashDesc').value.trim();
      var prompt = $('#slashPrompt').value;
      if (!name) { alert('请输入命令名'); return; }
      if (!prompt.trim()) { alert('请输入提示词'); return; }
      api('/api/slash-commands', {
        method: 'POST',
        body: JSON.stringify({ name: name, description: desc, prompt: prompt })
      }).then(function (res) {
        if (res.ok) {
          closeModal('slashModal');
          loadSlashCommands();
          document.dispatchEvent(new CustomEvent('slash-commands-changed'));
        } else {
          alert(res.error || '保存失败');
        }
      });
    });
  }

  // ============================================================
  //  记忆管理
  // ============================================================
  function loadMemory() {
    api('/api/memory').then(function (data) {
      $('#memoryEditor').value = data.markdown || '';
    }).catch(function () {
      $('#memoryEditor').value = '加载失败';
    });
  }

  function initMemory() {
    $('#btnMemoryRefresh').addEventListener('click', loadMemory);
    $('#btnMemorySave').addEventListener('click', function () {
      var content = $('#memoryEditor').value;
      api('/api/memory', {
        method: 'POST',
        body: JSON.stringify({ action: 'rewrite', content: content })
      }).then(function (res) {
        if (res.ok) {
          alert('记忆已保存');
        } else {
          alert(res.error || '保存失败');
        }
      });
    });
    $('#btnMemoryAdd').addEventListener('click', function () {
      $('#memCategory').value = 'project_facts';
      $('#memText').value = '';
      openModal('memoryAddModal');
    });
    $('#btnMemoryAddSave').addEventListener('click', function () {
      var cat = $('#memCategory').value;
      var text = $('#memText').value.trim();
      if (!text) { alert('请输入记忆内容'); return; }
      api('/api/memory', {
        method: 'POST',
        body: JSON.stringify({ action: 'save', category: cat, text: text })
      }).then(function (res) {
        if (res.ok) {
          closeModal('memoryAddModal');
          loadMemory();
        } else {
          alert(res.error || '添加失败');
        }
      });
    });
  }

  // ============================================================
  //  终端 AI 命令生成
  // ============================================================
  function initTerminalAI() {
    var btn = $('#btnTermAI');
    if (!btn) return;
    btn.addEventListener('click', function () {
      var bar = $('#termAIBar');
      bar.hidden = !bar.hidden;
      if (!bar.hidden) $('#termAIInput').focus();
    });
    $('#btnTermAIGenerate').addEventListener('click', function () {
      var prompt = $('#termAIInput').value.trim();
      if (!prompt) return;
      var btn = $('#btnTermAIGenerate');
      btn.textContent = '生成中...';
      btn.disabled = true;
      api('/api/terminal/generate-command', {
        method: 'POST',
        body: JSON.stringify({ prompt: prompt })
      }).then(function (data) {
        btn.textContent = '生成';
        btn.disabled = false;
        if (data.error) {
          alert('生成失败: ' + data.error);
          return;
        }
        // 将命令填入输入框（如果有终端输入框的话），或者显示在终端
        var terminal = $('#terminalOutput');
        if (terminal) {
          var line = document.createElement('div');
          line.className = 'term-line term-ai-result';
          line.innerHTML = '<span class="term-ai-label">🤖 AI 生成：</span><code class="term-cmd">' + escapeHtml(data.command) + '</code>';
          terminal.appendChild(line);
          terminal.scrollTop = terminal.scrollHeight;
        }
      }).catch(function () {
        btn.textContent = '生成';
        btn.disabled = false;
        alert('生成失败');
      });
    });
    $('#termAIInput').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') $('#btnTermAIGenerate').click();
    });
  }

  // ============================================================
  //  Checkpoint 快照列表
  // ============================================================
  function loadCheckpoints() {
    var convId = state.convId || '';
    if (!convId) {
      $('#checkpointsList').innerHTML = '<div class="cp-empty">请先选择对话</div>';
      return;
    }
    api('/api/checkpoints/' + encodeURIComponent(convId)).then(function (data) {
      renderCheckpoints(data.checkpoints || []);
    }).catch(function () {
      $('#checkpointsList').innerHTML = '<div class="cp-empty">加载失败</div>';
    });
  }

  function renderCheckpoints(cps) {
    var list = $('#checkpointsList');
    if (!cps.length) {
      list.innerHTML = '<div class="cp-empty">暂无快照<br><small>AI 修改文件前会自动创建快照</small></div>';
      return;
    }
    list.innerHTML = cps.map(function (cp, idx) {
      var time = cp.created_at ? new Date(cp.created_at * 1000).toLocaleString() : '';
      var fileCount = (cp.files || []).length || 0;
      return '<div class="cp-item">' +
        '<div class="cp-item-header">' +
        '<span class="cp-item-id">' + escapeHtml(cp.id || '').slice(0, 12) + '</span>' +
        '<span class="cp-item-time">' + time + '</span>' +
        '</div>' +
        '<div class="cp-item-files">' + fileCount + ' 个文件</div>' +
        '<div class="cp-item-actions">' +
        '<button class="btn-cp-diff" data-idx="' + idx + '" data-id="' + escapeHtml(cp.id || '') + '">查看变更</button>' +
        '<button class="btn-cp-restore" data-id="' + escapeHtml(cp.id || '') + '">回滚</button>' +
        '</div>' +
        '<div class="cp-diff-detail" id="cp-diff-' + idx + '"></div>' +
        '</div>';
    }).join('');

    $$('.btn-cp-diff').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var cpId = btn.getAttribute('data-id');
        var idx = btn.getAttribute('data-idx');
        var detail = document.getElementById('cp-diff-' + idx);
        if (detail.classList.contains('open')) {
          detail.classList.remove('open');
          return;
        }
        var convId = state.convId || '';
        if (!convId) return;
        api('/api/checkpoints/' + encodeURIComponent(convId) + '/' + encodeURIComponent(cpId) + '/diff').then(function (data) {
          if (data.error) {
            detail.textContent = data.error;
          } else {
            var files = data.files || [];
            detail.innerHTML = files.map(function (f) {
              return '<div class="cp-diff-file">' +
                '<span>' + escapeHtml(f.path || f) + '</span> ' +
                '<span class="cp-diff-add">+' + (f.additions || 0) + '</span> ' +
                '<span class="cp-diff-del">-' + (f.deletions || 0) + '</span>' +
                '</div>';
            }).join('');
          }
          detail.classList.add('open');
        });
      });
    });
    $$('.btn-cp-restore').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var cpId = btn.getAttribute('data-id');
        if (confirm('确定回滚到此快照？当前未保存的修改将丢失。')) {
          var convId = state.convId || '';
          if (!convId) return;
          api('/api/checkpoints/' + encodeURIComponent(convId) + '/' + encodeURIComponent(cpId) + '/restore', {
            method: 'POST'
          }).then(function (res) {
            if (res.ok) {
              alert('回滚成功');
              loadCheckpoints();
            } else {
              alert(res.error || '回滚失败');
            }
          });
        }
      });
    });
  }

  function initCheckpoints() {
    $('#btnCpsRefresh').addEventListener('click', loadCheckpoints);
    // 文件面板 tab 切换
    $$('#filesPanel .file-tab').forEach(function (tab) {
      tab.addEventListener('click', function () {
        var ftab = tab.getAttribute('data-ftab');
        $$('#filesPanel .file-tab').forEach(function (t) { t.classList.remove('active'); });
        tab.classList.add('active');
        var views = {
          'tree': 'fileTreeView',
          'changes': 'fileChangesView',
          'git': 'gitPanel',
          'checkpoints': 'checkpointsView'
        };
        for (var k in views) {
          var v = document.getElementById(views[k]);
          if (v) v.classList.toggle('active', k === ftab);
        }
        if (ftab === 'checkpoints') loadCheckpoints();
      });
    });
  }

  // ============================================================
  //  工具面板子 tab 切换
  // ============================================================
  function initToolsTabs() {
    $$('#toolsPanel .tool-tab').forEach(function (tab) {
      tab.addEventListener('click', function () {
        var ttab = tab.getAttribute('data-ttab');
        $$('#toolsPanel .tool-tab').forEach(function (t) { t.classList.remove('active'); });
        tab.classList.add('active');
        var views = {
          'mcp': 'mcpTabView',
          'wf': 'wfTabView',
          'skills': 'skillsTabView',
          'whitelist': 'whitelistTabView',
          'rules': 'rulesTabView',
          'slash': 'slashTabView',
          'memory': 'memoryTabView'
        };
        for (var k in views) {
          var v = document.getElementById(views[k]);
          if (v) v.classList.toggle('active', k === ttab);
        }
        // 懒加载
        if (ttab === 'mcp') loadMcpServers();
        else if (ttab === 'wf') loadWorkflows();
        else if (ttab === 'skills') loadSkills();
        else if (ttab === 'whitelist') loadWhitelist();
        else if (ttab === 'rules') loadRules();
        else if (ttab === 'slash') loadSlashCommands();
        else if (ttab === 'memory') loadMemory();
      });
    });
  }

  // ============================================================
  //  终端用户输入
  // ============================================================
  function initTerminalInput() {
    var input = $('#termInput');
    if (!input) return;

    var history = [];
    var histIndex = -1;

    function runCommand(cmd) {
      if (!cmd.trim()) return;
      if (!state.projectDir) {
        alert('请先设置项目目录');
        return;
      }
      // 显示命令
      var output = $('#terminalOutput');
      var line = document.createElement('div');
      line.className = 'term-line term-command';
      line.textContent = cmd;
      output.appendChild(line);
      output.scrollTop = output.scrollHeight;

      // 清空输入
      input.value = '';
      histIndex = -1;

      // 调用后端执行（用 Bash 工具的 API）
      fetch('/api/terminal/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          command: cmd,
          project_dir: state.projectDir
        })
      }).then(function (r) { return r.json(); })
        .then(function (data) {
          if (data.output) {
            var outLine = document.createElement('div');
            outLine.className = 'term-line term-output';
            outLine.textContent = data.output;
            output.appendChild(outLine);
          }
          if (data.error) {
            var errLine = document.createElement('div');
            errLine.className = 'term-line term-error-line';
            errLine.textContent = data.error;
            output.appendChild(errLine);
          }
          output.scrollTop = output.scrollHeight;
        }).catch(function (e) {
          var errLine = document.createElement('div');
          errLine.className = 'term-line term-error-line';
          errLine.textContent = 'Error: ' + e.message;
          output.appendChild(errLine);
          output.scrollTop = output.scrollHeight;
        });
    }

    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') {
        e.preventDefault();
        var cmd = input.value.trim();
        if (cmd) {
          history.push(cmd);
          if (history.length > 100) history.shift();
        }
        runCommand(cmd);
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        if (history.length > 0) {
          if (histIndex < history.length - 1) {
            histIndex++;
            input.value = history[history.length - 1 - histIndex];
          }
        }
      } else if (e.key === 'ArrowDown') {
        e.preventDefault();
        if (histIndex > 0) {
          histIndex--;
          input.value = history[history.length - 1 - histIndex];
        } else {
          histIndex = -1;
          input.value = '';
        }
      }
    });
  }

  // ============================================================
  //  端口实时面板（后端 /api/ports 复用 port-doctor 技能）
  // ============================================================
  var portsTimer = null;
  var portsCache = [];

  function loadPorts() {
    var list = $('#portsList');
    api('/api/ports').then(function (data) {
      if (!data || data.ok === false) {
        list.innerHTML = '<div class="tasks-empty">加载失败：' + escapeHtml(data && data.error || '') + '</div>';
        return;
      }
      portsCache = data.listening || [];
      renderPorts();
    }).catch(function (e) {
      list.innerHTML = '<div class="tasks-empty">加载失败：' + escapeHtml(e.message) + '</div>';
    });
  }

  function renderPorts() {
    var list = $('#portsList');
    var rows = portsCache;
    var filter = ($('#portsFilter').value || '').trim().toLowerCase();
    if (filter) {
      rows = rows.filter(function (r) {
        return String(r.port).indexOf(filter) !== -1 ||
               String(r.name || '').toLowerCase().indexOf(filter) !== -1;
      });
    }
    if (!rows.length) {
      list.innerHTML = '<div class="tasks-empty">' +
        (filter ? '没有匹配的监听端口' : '当前没有任何程序在监听端口') + '</div>';
      return;
    }
    list.innerHTML = rows.map(function (r) {
      var isApp = (r.port === 8999);
      var cmdline = r.cmdline || '';
      return '<div class="ports-item' + (isApp ? ' ports-item-app' : '') + '">' +
        '<div class="ports-item-main">' +
        '<span class="ports-port">' + escapeHtml(r.port) + '</span>' +
        '<span class="ports-proto">' + escapeHtml(r.proto || '') + '</span>' +
        '<span class="ports-scope">' + escapeHtml(r.scope || '*') + '</span>' +
        '<span class="ports-name" title="' + escapeHtml(cmdline) + '">' +
        escapeHtml(r.name || '(?)') + '</span>' +
        '<span class="ports-pid">' + escapeHtml(r.pid == null ? '-' : r.pid) + '</span>' +
        '</div>' +
        (r.hint ? '<div class="ports-hint">' + escapeHtml(r.hint) + '</div>' : '') +
        '<div class="ports-item-actions">' +
        '<button class="ports-release" data-port="' + escapeHtml(r.port) +
        '" data-pid="' + escapeHtml(r.pid == null ? '' : r.pid) + '">结束并释放</button>' +
        '</div>' +
        '</div>';
    }).join('');

    $$('#portsList .ports-release').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var port = parseInt(btn.getAttribute('data-port'), 10);
        var pidRaw = btn.getAttribute('data-pid');
        var pid = pidRaw ? parseInt(pidRaw, 10) : null;
        // 找一下进程名，让确认框说人话
        var name = '';
        portsCache.forEach(function (r) {
          if (r.port === port && String(r.pid) === String(pidRaw)) name = r.name || '';
        });
        if (!confirm('确认结束进程以释放端口 ' + port +
            (name ? '（' + name + (pid ? '，PID ' + pid : '') + '）' : '') + ' ？\n' +
            '系统关键进程与本服务自身会被自动拒绝。')) return;
        btn.disabled = true;
        btn.textContent = '执行中…';
        api('/api/ports/release', {
          method: 'POST',
          body: JSON.stringify({ port: port, pid: pid, confirm: true })
        }).then(function (res) {
          if (res.ok) {
            loadPorts();
          } else {
            btn.disabled = false;
            btn.textContent = '结束并释放';
            alert(res.refused ? '已拒绝（受保护进程）：\n' + (res.output || '')
                              : '失败：\n' + (res.output || ('rc=' + res.rc)));
          }
        }).catch(function (e) {
          btn.disabled = false;
          btn.textContent = '结束并释放';
          alert('请求失败：' + e.message);
        });
      });
    });
  }

  function startPortsPolling() {
    loadPorts();
    if (portsTimer) clearInterval(portsTimer);
    portsTimer = setInterval(function () {
      var panel = $('#portsPanel');
      if (panel && panel.classList.contains('active')) loadPorts();
    }, 3000);
  }

  function stopPortsPolling() {
    if (portsTimer) {
      clearInterval(portsTimer);
      portsTimer = null;
    }
  }

  function initPorts() {
    $('#btnPortsRefresh').addEventListener('click', loadPorts);
    // 筛选只重渲染缓存，不发请求（避免每个按键都起一次子进程）
    $('#portsFilter').addEventListener('input', renderPorts);
  }

  // ============================================================
  //  Git 工作台
  // ============================================================
  var gitLoaded = false;
  var gitProjectDir = null;   // 与会话项目目录同步（由 app.js 触发或从全局 state 取）

  function gitDir() {
    // 优先用 app.js 的全局 state.projectDir（与左侧项目目录一致）
    try {
      if (typeof state !== 'undefined' && state && state.projectDir) return state.projectDir;
    } catch (e) { /* app.js 未加载时忽略 */ }
    return gitProjectDir || '';
  }

  function gitApi(path, options) {
    options = options || {};
    // ★ POST 接口从 body 读 project_dir（query 会被忽略）；GET 才走 query。
    //   此前全部 POST 都打到了默认项目目录——diff/暂存/提交/删除在错误仓库上执行。
    if ((options.method || 'GET').toUpperCase() === 'POST') {
      var body = {};
      try { body = JSON.parse(options.body || '{}'); } catch (e) { body = {}; }
      body.project_dir = gitDir();
      options.body = JSON.stringify(body);
      return api(path, options);
    }
    var url = path + (path.indexOf('?') >= 0 ? '&' : '?') + 'project_dir=' + encodeURIComponent(gitDir());
    return api(url, options);
  }

  function gitOut(text) {
    var box = $('#gitCmdOut');
    if (!box) return;
    box.hidden = false;
    box.textContent += (box.textContent ? '\n' : '') + text;
    box.scrollTop = box.scrollHeight;
  }

  // 大预览弹窗：diff / 命令输出共用（覆盖主区，替代挤在面板底部的小输出条）
  function gitShowOutput(title, text) {
    var modal = document.getElementById('gitDiffModal');
    var body = $('#gdBody');
    if (!modal || !body) { gitOut(title + '\n' + text); return; }
    $('#gdTitle').textContent = title;
    var lines = String(text || '').split('\n');
    var html = lines.map(function (ln) {
      var esc = escapeHtml(ln);
      var cls = 'gd-line';
      if (/^\+\+\+|^---|^diff |^index |^@@/.test(ln)) cls += ln.indexOf('@@') === 0 ? ' gd-hunk' : ' gd-meta';
      else if (ln.indexOf('+') === 0) cls += ' gd-add';
      else if (ln.indexOf('-') === 0) cls += ' gd-del';
      return '<span class="' + cls + '">' + (esc || ' ') + '</span>';
    }).join('');
    body.innerHTML = html;
    body.className = 'gd-body';
    modal.hidden = false;
    body.scrollTop = 0;
  }

  function gitStatusBadge(x, y, untracked) {
    if (untracked) return '<span class="git-fstatus st-untracked">未跟踪</span>';
    if (x === 'D' || y === 'D') return '<span class="git-fstatus st-deleted">已删除</span>';
    if (x === 'A' || x === 'C') return '<span class="git-fstatus st-added">新增</span>';
    if (x === 'R') return '<span class="git-fstatus st-added">重命名</span>';
    if (x === 'M' || y === 'M') return '<span class="git-fstatus st-modified">已修改</span>';
    return '<span class="git-fstatus st-modified">' + escapeHtml((x + y).trim() || '变更') + '</span>';
  }

  function renderGitSections(st) {
    // 按工作区/暂存区分区（同一文件可同时出现在两区：MM = 暂存后又改）
    var entries = st.entries || [];
    var wt = [], staged = [];
    entries.forEach(function (e) {
      if (e.x !== ' ' && e.x !== '?') staged.push(e);
      if (e.y !== ' ' || e.untracked) wt.push(e);
    });
    $('#gitWtCount').textContent = wt.length ? '(' + wt.length + ')' : '';
    $('#gitStagedCount').textContent = staged.length ? '(' + staged.length + ')' : '';

    function renderItem(e, localIdx, isStaged) {
      var delTip = isStaged ? '丢弃该文件的暂存改动（回退到上次提交）'
        : (e.untracked ? '删除这个未跟踪文件' : '丢弃未暂存改动（不可恢复）');
      return '<div class="git-item" data-idx="' + localIdx + '">' +
        '<span class="git-dot ' + (e.staged && isStaged ? 'dot-staged' : (e.untracked && !isStaged ? 'dot-untracked' : 'dot-unstaged')) + '"></span>' +
        '<span class="git-item-path" title="' + escapeHtml(e.path) + '">' + escapeHtml(e.path) + '</span>' +
        gitStatusBadge(e.x, e.y, e.untracked) +
        '<button class="btn-xs git-item-diff" title="查看改动内容">👁</button>' +
        '<button class="btn-xs git-item-toggle">' + (isStaged ? '取消暂存' : '暂存') + '</button>' +
        '<button class="btn-xs git-item-del" title="' + delTip + '">🗑</button>' +
        '</div>';
    }
    $('#gitWtList').innerHTML = wt.length
      ? wt.map(function (e, i) { return renderItem(e, i, false); }).join('')
      : '<div class="git-empty">✅ 工作区干净</div>';
    $('#gitStagedList').innerHTML = staged.length
      ? staged.map(function (e, i) { return renderItem(e, i, true); }).join('')
      : '<div class="git-empty">（暂存区为空：从上方工作区点「暂存」）</div>';

    var list = $('#gitWtList');
    list._entries = wt; list._staged = false;
    var slist = $('#gitStagedList');
    slist._entries = staged; slist._staged = true;

    function bindList(box) {
      Array.prototype.forEach.call(box.querySelectorAll('.git-item-toggle'), function (b) {
        b.addEventListener('click', function () {
          var entry = box._entries[+b.parentElement.getAttribute('data-idx')];
          if (!entry) return;
          gitApi('/api/git/stage', {
            method: 'POST',
            body: JSON.stringify({ paths: [entry.path], unstage: box._staged })
          }).then(function (r) {
            if (!r.ok) { gitOut('✗ ' + (r.err || r.error || '')); return; }
            loadGit();
          }).catch(function (e2) { gitOut('✗ ' + e2.message); });
        });
      });
      Array.prototype.forEach.call(box.querySelectorAll('.git-item-diff'), function (b) {
        b.addEventListener('click', function () {
          var entry = box._entries[+b.parentElement.getAttribute('data-idx')];
          gitApi('/api/git/diff', {
            method: 'POST',
            body: JSON.stringify({ path: entry.path, staged: box._staged, untracked: !box._staged && entry.untracked })
          }).then(function (r) {
            var body = ((r.out || '') + (r.err || '')).trim();
            if (body) gitShowOutput('变更内容 · ' + entry.path + (box._staged ? '（暂存）' : ''), body);
            else gitOut('$ git diff -- ' + entry.path + '\n（无差异）');
          }).catch(function (e2) { gitOut('✗ ' + e2.message); });
        });
      });
      Array.prototype.forEach.call(box.querySelectorAll('.git-item-del'), function (b) {
        b.addEventListener('click', function () {
          var entry = box._entries[+b.parentElement.getAttribute('data-idx')];
          if (!entry) return;
          var msg = box._staged
            ? '丢弃「' + entry.path + '」的暂存改动？（该文件回退到上次提交的状态）'
            : (entry.untracked
              ? '删除未跟踪文件「' + entry.path + '」？（文件会从磁盘移除，不可恢复）'
              : '丢弃「' + entry.path + '」的未暂存改动？（不可恢复）');
          if (!window.confirm(msg)) return;
          gitApi('/api/git/discard', {
            method: 'POST',
            body: JSON.stringify({ path: entry.path, untracked: !box._staged && entry.untracked, staged: box._staged })
          }).then(function (r) {
            if (!r.ok) gitOut('✗ 删除失败：' + (r.err || r.error || ''));
            loadGit();
          }).catch(function (e2) { gitOut('✗ ' + e2.message); });
        });
      });
    }
    bindList(list);
    bindList(slist);
  }

  function renderGitLog(log) {
    var box = $('#gitLog');
    var commits = log.commits || [];
    $('#gitLogCount').textContent = commits.length ? '(' + commits.length + ')' : '';
    if (!commits.length) {
      box.innerHTML = '<div class="git-empty">（还没有提交）</div>';
      return;
    }
    box.innerHTML = commits.map(function (c) {
      return '<div class="git-log-item">' +
        '<span class="git-log-hash">' + escapeHtml(c.hash) + '</span>' +
        '<span class="git-log-subject" title="' + escapeHtml(c.subject) + '">' + escapeHtml(c.subject) + '</span>' +
        '<span class="git-log-meta">' + escapeHtml(c.author) + ' · ' + escapeHtml(c.date) + '</span>' +
        '<button class="btn-xs git-log-reset" data-hash="' + escapeHtml(c.hash) + '" title="把分支回退到这次提交（之后的提交会被移除，改动不保留）">⏪</button>' +
        '</div>';
    }).join('');
    Array.prototype.forEach.call(box.querySelectorAll('.git-log-reset'), function (b) {
      b.addEventListener('click', function () {
        var hash = b.getAttribute('data-hash');
        if (!window.confirm('把分支回退到 ' + hash + '？\n这之后的提交都会被移除（改动不保留，不可恢复）。\n\n如果只想撤销最近一次提交并保留改动，用命令参考里的 git reset --soft。')) return;
        runGitCommand('git reset --hard ' + hash, false);
      });
    });
  }

  function loadGit() {
    gitApi('/api/git/status').then(function (st) {
      var state = $('#gitRepoState');
      if (st.not_a_repo) {
        state.hidden = false;
        state.innerHTML = '⚠ 当前项目还不是 Git 仓库 <button id="btnGitInit" class="btn-xs btn-primary">初始化仓库</button>';
        var b = $('#btnGitInit');
        if (b) b.addEventListener('click', function () {
          gitApi('/api/git/command', { method: 'POST', body: JSON.stringify({ cmd: 'git init' }) })
            .then(function () { loadGit(); });
        });
        $('#gitBranch').textContent = '分支 -';
        $('#gitWtList').innerHTML = '<div class="git-empty">（初始化后再用）</div>';
        $('#gitStagedList').innerHTML = '<div class="git-empty">（初始化后再用）</div>';
        $('#gitLog').innerHTML = '<div class="git-empty">（初始化后再用）</div>';
        return;
      }
      state.hidden = true;
      var branch = st.branch || '-';
      var mark = [];
      if (st.ahead) mark.push('↑' + st.ahead);
      if (st.behind) mark.push('↓' + st.behind);
      $('#gitBranch').textContent = '分支 ' + branch + (st.upstream ? ' · ' + st.upstream : '') + (mark.length ? ' ' + mark.join(' ') : '');
      renderGitSections(st);
      return gitApi('/api/git/log').then(renderGitLog);
    }).catch(function () {
      $('#gitWtList').innerHTML = '<div class="git-empty">加载失败（git 不可用？）</div>';
    });
  }

  function runGitCommand(cmd, confirm) {
    if (!cmd) return;
    return gitApi('/api/git/command', {
      method: 'POST',
      body: JSON.stringify({ cmd: cmd, confirm: !!confirm })
    }).then(function (r) {
      if (r.needs_confirm) {
        if (window.confirm(r.error + '\n\n' + cmd)) {
          return runGitCommand(cmd, true);
        }
        gitOut('$ ' + cmd + '\n（已取消）');
        return r;
      }
      var out = ((r.out || '') + (r.err ? (r.out ? '\n' : '') + r.err : '')).trim();
      gitShowOutput('$ ' + (r.cmd || cmd) + (r.ok ? '' : '  [exit ' + r.code + ']'), out || '（无输出）');
      if (!r.ok && r.error) gitOut('✗ ' + r.error);
      loadGit();
      return r;
    }).catch(function (e) { gitOut('✗ ' + e.message); });
  }

  function initGit() {
    $('#btnGitRefresh').addEventListener('click', loadGit);
    $('#btnGitCommit').addEventListener('click', function () {
      var msg = $('#gitCommitMsg').value.trim();
      if (!msg) { $('#gitCommitMsg').focus(); return; }
      gitApi('/api/git/commit', {
        method: 'POST', body: JSON.stringify({ message: msg })
      }).then(function (r) {
        if (r.ok) {
          $('#gitCommitMsg').value = '';
        } else {
          gitOut('✗ 提交失败：' + (r.error || r.err || ''));
        }
        loadGit();
      }).catch(function (e) { gitOut('✗ ' + e.message); });
    });
    // Enter 直接提交
    $('#gitCommitMsg').addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter') { ev.preventDefault(); $('#btnGitCommit').click(); }
    });
    $('#btnGitPush').addEventListener('click', function () {
      var branch = ($('#gitBranch').textContent.match(/分支\s+(\S+)/) || [])[1];
      var noUpstream = $('#gitBranch').textContent.indexOf('·') < 0;
      var remote = window.prompt('推送到哪个远程？（回车确认 origin）', 'origin');
      if (remote === null) return;
      remote = (remote || 'origin').trim() || 'origin';
      gitApi('/api/git/push', {
        method: 'POST',
        body: JSON.stringify({ remote: remote, branch: branch || null, set_upstream: noUpstream })
      }).then(function (r) {
        gitShowOutput('$ git push' + (r.ok ? '' : '  [exit ' + r.code + ']'),
          ((r.out || '') + (r.err || '')).trim() || '（无输出）');
        if (!r.ok) gitShowOutput('💡 提示', '还没有远程仓库？先在命令行跑：\ngit remote add origin git@github.com:用户名/仓库.git\n（推荐 SSH 地址）');
        loadGit();
      }).catch(function (e) { gitOut('✗ ' + e.message); });
    });
    $('#btnGitPull').addEventListener('click', function () {
      gitApi('/api/git/pull', { method: 'POST', body: JSON.stringify({}) }).then(function (r) {
        gitShowOutput('$ git pull' + (r.ok ? '' : '  [exit ' + r.code + ']'),
          ((r.out || '') + (r.err || '')).trim() || '（无输出）');
        loadGit();
      }).catch(function (e) { gitOut('✗ ' + e.message); });
    });
    $('#gitCmdInput').addEventListener('keydown', function (ev) {
      if (ev.key !== 'Enter') return;
      var cmd = this.value.trim();
      if (!cmd) return;
      this.value = '';
      runGitCommand(cmd, false);
    });
    // AI 生成 commit 信息
    $('#btnGitAi').addEventListener('click', function () {
      var btn = this;
      if (btn.disabled) return;
      btn.disabled = true;
      var old = btn.textContent;
      btn.textContent = '生成中…';
      gitApi('/api/git/ai-message', { method: 'POST', body: JSON.stringify({}) })
        .then(function (r) {
          if (r.message) {
            $('#gitCommitMsg').value = r.message;
          } else {
            gitOut('✗ ' + (r.error || '生成失败'));
          }
        })
        .catch(function (e) { gitOut('✗ 生成失败：' + e.message); })
        .then(function () { btn.disabled = false; btn.textContent = old; });
    });
    // 常用命令参考：📖 在大面板查看（不再挤在窄侧栏），点命令直接填入命令框
    var refBtn = $('#btnGitRef');
    var refSrc = document.getElementById('gitRefSource');
    var gdModal = document.getElementById('gitDiffModal');
    if (refBtn && refSrc && gdModal) {
      refBtn.addEventListener('click', function () {
        var body = $('#gdBody');
        if (!body) return;
        $('#gdTitle').textContent = '📖 Git 常用命令参考（点命令填入输入框）';
        body.className = 'gd-body gd-ref';
        body.innerHTML = refSrc.innerHTML;
        gdModal.hidden = false;
        body.scrollTop = 0;
      });
      // 事件委托：点参考里的某条命令 → 填入输入框并关掉大面板
      gdModal.addEventListener('click', function (ev) {
        var item = ev.target.closest ? ev.target.closest('.git-ref-item') : null;
        if (!item) return;
        var input = $('#gitCmdInput');
        input.value = item.getAttribute('data-cmd') || '';
        gdModal.hidden = true;
        input.focus();
      });
    }
    // 悬浮窗拖动：按住标题栏拖走，正文与命令输入互不干扰
    (function () {
      var head = gdModal.querySelector ? gdModal.querySelector('.modal-head') : null;
      if (!head) return;
      head.addEventListener('mousedown', function (ev) {
        if (ev.target.closest && ev.target.closest('.modal-close')) return; // 点 ✕ 不拖
        var rect = gdModal.getBoundingClientRect();
        var ox = ev.clientX - rect.left, oy = ev.clientY - rect.top;
        function mv(e) {
          var L = Math.min(Math.max(e.clientX - ox, 4), window.innerWidth - 120);
          var T = Math.min(Math.max(e.clientY - oy, 4), window.innerHeight - 60);
          gdModal.style.left = L + 'px';
          gdModal.style.top = T + 'px';
        }
        function up() {
          document.removeEventListener('mousemove', mv);
          document.removeEventListener('mouseup', up);
        }
        document.addEventListener('mousemove', mv);
        document.addEventListener('mouseup', up);
        ev.preventDefault();
      });
    })();
  }

  // ============================================================
  //  初始化
  // ============================================================
  function init() {
    initRightPanelTabs();
    initToolsTabs();
    initTasks();
    initSched();
    initMcp();
    initSkills();
    initWhitelist();
    initRules();
    initSlash();
    initMemory();
    initTerminalAI();
    initTerminalInput();
    initCheckpoints();
    initDiffGroups();
    initPorts();
    initWf();
    initGit();
    // ★ 补齐"刷新/重连后丢失的待审批计划"：plan_ready 是随 SSE 一次性下发的事件，
    //   页面一刷新就永远收不到了，而 agent 还在后端阻塞等审批。启动时主动拉一次。
    try { if (typeof checkPendingPlans === 'function') checkPendingPlans(true); } catch (e) { /* ignore */ }
    // 切回标签页 / 网络恢复时再查一次：这两个时刻最容易漏事件
    try {
      document.addEventListener('visibilitychange', () => {
        if (!document.hidden && typeof checkPendingPlans === 'function') checkPendingPlans();
      });
      window.addEventListener('online', () => {
        if (typeof checkPendingPlans === 'function') checkPendingPlans();
      });
    } catch (e) { /* ignore */ }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  // 暴露给全局
  window.ExtPanels = {
    loadTasks: loadTasks,
    loadMcpServers: loadMcpServers,
    loadSkills: loadSkills,
    loadDiffGroups: loadDiffGroups,
  };
})();

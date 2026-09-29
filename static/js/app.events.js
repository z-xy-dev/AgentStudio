'use strict';
function connectNotifications() {
  if (window._notifyES) return;
  try {
    const es = new EventSource('/api/notifications');
    window._notifyES = es;
    es.onmessage = (e) => {
      try {
        const ev = JSON.parse(e.data);
        if (ev && ev.type === 'background_done') handleBackgroundDone(ev);
        else if (ev && ev.type === 'fix_done') handleFixDone(ev);
        // ★ 后台任务实时活动（服务端 bemit 转发，2026-09-19）：notice/todo_update/
        //   tool/error 带着运行期间就推过来，用户不再盯着冻结界面猜"是不是停了"。
        else if (ev && ev.background) handleBackgroundEvent(ev);
      } catch (_) { /* ignore malformed */ }
    };
    es.onerror = () => { /* 浏览器会自动重连，无需处理 */ };
  } catch (_) { /* EventSource 不可用时静默降级 */ }
}

// 后台任务的实时事件：只做轻量呈现（toast / 状态栏 / 任务面板），
// 绝不碰 chat 流的状态（state.streaming/activeMsg 是前台 SSE 的领地）。
function handleBackgroundEvent(ev) {
  // 不是当前会话的后台任务：只弹 notice 摘要，不动本地状态栏/任务列表
  const isCurrent = !ev.conversation_id || ev.conversation_id === state.convId;
  switch (ev.type) {
    case 'notice':
      if (ev.text) {
        const warn = /限流|429|余额|错误|失败|不可用/.test(ev.text);
        showToast((warn ? '⚠️ ' : '🚀 ') + ev.text, warn ? 'warn' : 'info');
      }
      break;
    case 'todo_update':
      // 任务面板实时刷新——后台跑多久，进度条就动多久（0/5 冻结问题的直接解药）
      if (isCurrent && Array.isArray(ev.todos)) {
        state.todos = ev.todos;
        renderTodos();
      }
      break;
    case 'tool':
      if (!isCurrent) break;
      if (ev.status === 'running') {
        setStatus('🚀 ' + formatToolStatus(ev), 'tool');
      } else if (ev.status === 'done') {
        setStatus('🚀 后台运行中…（可继续聊天）', 'thinking');
      }
      break;
    case 'error':
      showToast('❌ 后台任务出错：' + String(ev.message || '').slice(0, 120), 'error');
      break;
  }
}

function handleBackgroundDone(ev) {
  try { startDoneBlink('✅'); } catch (_) {}
  try { playDoneBeep(false); } catch (_) {}
  // ★ 任务已结束：清掉 handleBackgroundEvent 留下的"🚀 后台运行中…"状态，
  //   否则状态栏永远显示在跑（冻结感的另一半来源）。
  try { if (!state.streaming) setStatus('✅ 后台任务已完成', 'done'); } catch (_) {}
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

// 修复任务完成：弹通知 + 终端状态复位 + 提供跳转查看
function handleFixDone(ev) {
  try { startDoneBlink('🔧'); } catch (_) {}
  try { playDoneBeep(false); } catch (_) {}
  const sum = (ev.summary || '').trim();
  const dur = ev.duration ? `（${ev.duration}s）` : '';
  showToast(`🔧 修复完成${dur}：${sum.slice(0, 80)}`, 'success');
  // 终端状态复位
  try { setTerminalStatus('done', '修复完成'); } catch (_) {}
  // 刷新会话列表（新建的修复会话要能看到）
  try { refreshConvList(); } catch (_) {}
  // 清除当前修复任务标记
  window._currentFixTaskId = null;
  // 给个查看按钮：点击跳转到修复会话看详细过程
  if (ev.conversation_id) {
    setTimeout(() => {
      if (confirm('修复完成！要查看完整修复过程吗？')) {
        switchConversation(ev.conversation_id);
      }
    }, 500);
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
    case 'subagent_start':
      // ★ 子 Agent 启动：状态栏显示进度 + 任务摘要 + 启动 elapsed 计时器。
      //   修主人 22:37 截图"做完一项就停了"——之前 SubAgent 跑 12 分钟没有任何信号,
      //   现在每秒刷新"🧩 子 Agent 跑中: <task> · 第 N/M 轮 · 已跑 XmYs"。
      if (ev.task) {
        state._subagent = {
          task: ev.task, mode: ev.mode || '', agent: ev.agent || '',
          startTs: Date.now(), turn: 0, max_turns: 0, action: '',
        };
        startSubagentTimer();
        updateSubagentStatus();
      }
      break;
    case 'subagent_turn':
      // 子 Agent 每轮边界：更新 turn 计数，elapsed 由定时器自动刷新
      if (state._subagent) {
        state._subagent.turn = ev.turn || 0;
        state._subagent.max_turns = ev.max_turns || 0;
        updateSubagentStatus();
      }
      break;
    case 'subagent_action':
      // ★ 子 Agent 内部"正在执行什么"（2026-09-24 主人反馈）：
      //   一个跑 12 分钟的 bash 期间，只有这条信号能说明它没死、且在干什么。
      //   没它用户只能盯着秒数猜——那跟卡死没区别。
      if (state._subagent) {
        const nm = ev.name || '';
        const dt = (ev.detail || '').replace(/\s+/g, ' ').trim();
        // ★ 人话化：后端给的 detail 是"技术摘要"（命令/路径/搜索词），
        //   这里按工具名还原成 input 形状再交给翻译层，得到"跑测试"这种人话。
        let act = dt ? (nm + '：' + dt) : nm;   // 翻译失败时的兜底（技术原文）
        if (typeof plainToolAction === 'function') {
          try {
            const fakeInput = (nm === 'Bash') ? { command: dt }
              : (nm === 'Grep' || nm === 'Glob') ? { pattern: dt }
              : (nm === 'WebSearch' || nm === 'SearchCodebase') ? { query: dt }
              : { path: dt };
            const p = plainToolAction(nm, fakeInput);
            if (p && p.text) act = p.text;
          } catch (e) { /* 保留上面的技术原文兜底 */ }
        }
        state._subagent.action = act;
        if (ev.turn) state._subagent.turn = ev.turn;
        updateSubagentStatus();
        rerenderActiveSubagentCard();
      }
      break;
    case 'subagent_end':
      // 子 Agent 完成/退出：清掉 timer，状态栏显示完成总结
      if (state._subagent) {
        stopSubagentTimer();
        const turns = ev.turns || state._subagent.turn;
        const totalSec = Math.floor((Date.now() - state._subagent.startTs) / 1000);
        setStatus(`✅ 子 Agent 完成 · 共 ${turns} 轮 · 用时 ${formatElapsed(totalSec)}`, 'done');
        state._subagent = null;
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
          input: ev.input || {},   // 供 addTimelineItem 做人话翻译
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
      // ★ 记录开始时间 + 启动跑中可见性计时器（2026-09-25 主人"还是以为停了"）：
      //   单条长命令（如 ping 睡 2.5 分钟等回归日志）执行期间，轮次不推进、
      //   心跳不发、气泡静止 —— 用户无法区分"在跑"和"死了"。
      //   现在超过 8 秒的工具会在气泡里显示转圈卡片 + 每秒跳动的已执行时长。
      if (ev.status === 'running') {
        if (!t._startTs) t._startTs = Date.now();
        startRunningToolTicker();
      }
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
      // ★ 必须把气泡相位切到 awaiting_plan：agent 此刻正阻塞在 plan_callback
      //   里（最长 plan_approval_timeout 秒），本轮并没有结束。若不切相位，
      //   后面任何一个 done 事件都会把它标成"回答完成"，用户以为跑完了，
      //   实际是卡在等自己点批准（2026-09-18 实测踩到）。
      if (m) {
        m._phase = 'awaiting_plan';
        m._awaitingPlan = true;
        // 顺手把卡在 running 的 Plan 活动标成等待，别让它一直转圈
        (m.activities || []).forEach(a => {
          if (a && a.name === 'Plan' && a.status === 'running') a.status = 'waiting';
        });
        try { renderActive(); } catch (e) { /* ignore */ }
      }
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
        // 退出码 → 状态栏/错误提示条的统一判定（exit_code=null = 后台运行中，不是失败）
        handleBashOutputEnd(ev);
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
      // ★ 限流这类"正在等待"的状态，底部状态栏也要跟着变——
      //   否则气泡里虽然写了一行提示，但主状态栏还显示"模型思考中"，
      //   用户仍会以为卡死了。这里用短摘要（不把整段原因塞进状态栏）。
      try {
        const _nt = String(ev.text || '');
        if (/正在重试|自动重试|限流/.test(_nt)) {
          const _m2 = _nt.match(/第\s*(\d+)\/(\d+)\s*次重试/);
          const _s2 = _nt.match(/等待\s*(\d+)\s*s/);
          const _brief = _m2
            ? ('⏳ 被限流，重试中（' + _m2[1] + '/' + _m2[2] + '）' + (_s2 ? '，约 ' + _s2[1] + 's' : ''))
            : '⏳ 被服务商限流，稍候自动重试…';
          setStatus(_brief, 'tool');
        }
      } catch (e) { /* ignore */ }
      break;
    case 'inject_ack': {
      // ★ 插话回执：服务端确认这条补充已经交到 agent 手里。
      //   必须给明确反馈 —— 否则用户不知道插话是"送进去了"还是"掉地上了"，
      //   只能干等，跟以前"限流不吭声"是同一类问题。
      const _im = state.messages.find(x => x._pending && x._injected &&
        String(x.content) === String(ev.text));
      if (_im) { _im._pending = false; _im._ackedAt = ev.at || Date.now(); }
      try { renderAll(); } catch (e) { /* ignore */ }
      setStatus('📥 已把你的补充交给 AI，它会带着这条继续', 'tool');
      setTimeout(() => { if (state.streaming) setStatus('✍️ 正在回复…', 'writing'); }, 2500);
      break;
    }
    case 'inject_rejected': {
      // 插话没能落地（任务先结束、插话晚到的竞态）：明确告知，别静默吞掉。
      // 用 ev.texts 精确匹配是哪条插话失败，把它的气泡标红，而不是笼统一句提示。
      const _badTexts = Array.isArray(ev.texts) ? ev.texts.map(String) : [];
      state.messages.forEach((x) => {
        if (x._pending && x._injected &&
            (_badTexts.indexOf(String(x.content)) >= 0 || !_badTexts.length)) {
          x._pending = false;
          x._injectFailed = true;
          x._notices = x._notices || [];
          x._notices.push(ev.reason || '插话未送达，请作为新消息重新发送');
        }
      });
      try { renderAll(); } catch (e) { /* ignore */ }
      setStatus('⚠️ ' + (ev.reason || '插话未送达'), 'stopped');
      break;
    }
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
      // ★ 待审批保护：agent 提交了 Plan 且仍在等用户表态时，绝不能标成"回答完成"。
      //   把 done 降级为"计划待审批"的补充说明即可，相位保持 awaiting_plan。
      const awaitingPlan = m && (m._awaitingPlan || m._phase === 'awaiting_plan');
      if (awaitingPlan) {
        setStatus('📋 计划已提交，等待你审批（批准/拒绝）', 'tool');
      } else if (turnsExhausted) {
        m._turnsExhausted = true;
        m._stopped = true;
        setStatus('⏳ 执行轮次已用尽，可发送「继续」继续', 'stopped');
      } else {
        // ★ 检查是否有未完成的任务：有则提示用户，不显示"已回答完成"
        const incomplete = (state.todos || []).filter(t => t.status !== 'completed');
        if (incomplete.length > 0) {
          setStatus(`⚠️ 回答完成，但有 ${incomplete.length} 项任务未完成`, 'done');
        } else {
          setStatus('✅ 已回答完成', 'done');
        }
      }
      if (m) {
        m._phase = awaitingPlan ? 'awaiting_plan'
                 : (turnsExhausted ? 'exhausted' : 'done');
        // ★ 关键修复：done 事件携带模型完整最终文本，始终作为权威来源同步到 content。
        //   原来只有 m.content 为空时才用 ev.text，但此时 content 已包含 notice/初始文本，
        //   导致最终回复被丢弃。现在无条件覆盖，保证用户一定看到完整回答。
        if (ev.text) {
          m.content = ev.text;
        }
        // 最终兜底：后端 _force_summary 也失败时，前端显示简短提示
        if (!m.content) {
          // ★ 三种"没正文"的原因必须分开说，别一律"（已完成处理）"糊过去：
          //   ① 在等计划审批 → 告诉用户去看那个弹窗；
          //   ② 有工具调用但没总结 → 说明操作已执行；
          //   ③ 真的什么都没有 → 如实说没有内容。
          const count = (m.tools || []).length;
          m.content = awaitingPlan
            ? '📋 AI 已分析完毕并提交了一份实施计划，正在等待你审批。请在上方的计划面板中选择「批准」或「拒绝」。'
            : (count
               ? `AI 执行了 ${count} 项操作但未能生成文字总结。可以在下方继续追问了解详情。`
               : '（本轮没有产生可显示的内容）');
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
    if (t.status !== 'running') {
      h += renderTool(t, msg);
    } else if (t.name === 'SubAgent') {
      // ★ 子 Agent 跑中卡片（2026-09-24 主人反馈）：可能跑十几分钟，必须显示"还在跑"
      h += renderRunningSubagentCard(t);
    } else if (typeof shouldShowRunningTool === 'function' && shouldShowRunningTool(t)) {
      // ★ 普通工具跑过阈值也要显示（2026-09-25 主人反馈"还是以为停了"）：
      //   实测 AI 用 `ping -n 150` 当睡眠等后台日志，一睡 2.5 分钟。
      //   期间轮次不推进 → 后端心跳不发（12 轮才一次且只在轮次边界）→
      //   气泡里这个工具又不渲染 → 用户看到的就是"彻底静止"，与死了无法区分。
      //   所以超过 8 秒一律出转圈卡片 + 每秒跳动的已执行时长。
      h += renderRunningToolCard(t);
    }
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
      if (seg.trim()) h += '<div class="flow-text msg-content">' + renderMarkdown(seg, msg) + '</div>';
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
    // ★ 长任务一轮能攒出几十条提示，绝大多数是"自动检索到 N 段代码"这类
    //   过程流水。全部平铺要占一两千 px，把本轮最后的文字总结顶出屏幕 ——
    //   用户打开会话只看到一屏提示，就会以为"AI 没给总结"。
    //   取舍：告警类（限流/失败，需要你动手）**永远展开**；普通过程提示只要
    //   超过 2 条就整组折进 <details>（一条都不丢，想看随时点开）——
    //   留 2 条展开实测仍要占 100~300px，跟下面的任务列表叠起来照样把总结顶出屏幕。
    const _isWarn = function (s) {
      return /限流|429|速率限制|频率限制|额度|余额不足|不可用/.test(s);
    };
    const _item = function (s, warn) {
      return '<div class="notice-item' + (warn ? ' notice-warn' : '') + '">'
        + (warn ? '⏳ ' : 'ℹ️ ') + escapeHtml(s) + '</div>';
    };
    const _warns = [];
    const _infos = [];
    for (let i = 0; i < msg._notices.length; i++) {
      const _nt = String(msg._notices[i] || '');
      if (_isWarn(_nt)) _warns.push(_nt); else _infos.push(_nt);
    }
    for (let i = 0; i < _warns.length; i++) h += _item(_warns[i], true);
    if (_infos.length <= 2) {
      // 就一两条时没必要折，直接看
      for (let i = 0; i < _infos.length; i++) h += _item(_infos[i], false);
    } else {
      // 用原生 <details>：不需要绑事件、重渲染后也不会丢交互
      h += '<details class="notice-more"><summary>展开 ' + _infos.length
        + ' 条过程提示</summary>';
      for (let i = 0; i < _infos.length; i++) h += _item(_infos[i], false);
      h += '</details>';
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
    // ★ 2026-09-24 审核修复：_interrupted 视觉区分"被中断"与"未做"。
    //   后端在 max_turns 撞顶时给未完成任务打 _interrupted: True，
    //   这里给它一个橙色"⚠中断"标识，用户能一眼分清"待办"与"中断遗留"。
    const interruptedTag = t._interrupted ? ' <span class="inline-todo-interrupted" title="本轮被中断，未完成">⚠中断</span>' : '';
    // ★ 2026-09-29 修：与右侧浮动面板同样的兜底 —— content 为空时不能渲染成空白行，
    //   模型偶尔把描述写进 title，后端已做别名兜底，这里再保证展示层不出空白。
    const todoText = String(t.content || t.title || t.task || t.name || '').trim();
    h += `<div class="inline-todo-item inline-todo-${t.status || 'pending'}">
      <span class="inline-todo-status">${statusHtml[t.status] || statusHtml.pending}</span>
      <span class="inline-todo-priority">${priorityIcon[t.priority] || '🟡'}</span>
      <span class="inline-todo-content ${t.status === 'completed' ? 'inline-todo-done' : ''}">${todoText ? escapeHtml(todoText) : '<span class="todo-content-empty">（该任务没有描述）</span>'}</span>${interruptedTag}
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
  } else if (phase === 'awaiting_plan') {
    // ★ 计划待审批：agent 正阻塞在 plan_callback 里等用户点批准/拒绝。
    //   必须自成一个高优先级的展示态，绝不能落进下面 done/working 的兜底，
    //   否则用户看到的是"回答完成"，而实际上什么都没有完成（2026-09-18 实测踩到）。
    statusText = '📋 等待你审批计划';
    badgeText = '待审批';
    badgeClass = 'badge-working';
    iconHtml = '<span class="spin"></span>';
  } else if (phase === 'done' || phase === 'stopped' || phase === 'exhausted' || phase === 'error') {
    // ★ 终态优先于 running：旧写法把 `phase === 'done'` 放在
    //   `(? ... || running.status === 'running')` 之后，而终态到达时 activities
    //   里常常还留着一条卡在 running 的记录（例如 Plan 工具），于是永远命中
    //   前一个分支、走不到 done —— 状态栏显示"使用工具中"或错乱。
    //   这里把四个终态提到 running 判断之前，一举修掉。
    if (phase === 'done') {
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
    } else {
      statusText = '出错了';
      badgeText = '错误';
      badgeClass = 'badge-stopped';
      iconHtml = '✕';
    }
  } else if (phase === 'working' || (running && running.status === 'running')) {
    const meta = activityMeta(running || { name: 'tool', input: {}, status: 'running' });
    statusText = meta.label;
    badgeText = '使用工具中';
    badgeClass = 'badge-working';
    iconHtml = '<span class="spin"></span>';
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
  // 流结束：按钮语义回到"普通发送"（下次按下就是新开一轮，不再是插话）
  try { setSendButtonMode('send'); } catch (e) { /* ignore */ }

  // ★ 取消所有 pending RAF，防止 RAF 在 finishStream 之后覆盖状态栏
  _contentRafPending = false;
  _contentDirty = false;
  _thinkingDirty = false;

  const wasStopped = state.activeMsg && (state.activeMsg._stopped || state.activeMsg._phase === 'stopped' || state.activeMsg._phase === 'exhausted');
  const turnsExhausted = state.activeMsg && state.activeMsg._turnsExhausted;
  // ★ 待审批优先于一切终态：agent 正阻塞在 plan_callback 里等用户点批准。
  //   SSE 流可能已因超时/缓冲而结束（finishStream 被调用），但任务并没有完成。
  //   不特判的话，这一整套"安全网"会把它刷成"✅ 已回答完成"（2026-09-18 实测踩到）。
  const awaitingPlan = !!(state.activeMsg && state.activeMsg._awaitingPlan);

  // ★ 先更新底部状态栏（无论渲染是否出错，状态栏必须正确）
  if (awaitingPlan) {
    setStatus('📋 计划已提交，等待你审批（批准/拒绝）', 'tool');
  } else if (wasStopped) {
    if (turnsExhausted) {
      setStatus('⏳ 执行轮次已用尽，可发送「继续」继续', 'stopped');
    } else {
      setStatus('⏹ 已停止', 'stopped');
    }
  } else {
    setStatus('✅ 已回答完成', 'done');
  }

  if (awaitingPlan) {
    // 保持"停止"按钮可见可用：用户随时可以中止这个等待
    el.btnAbort.hidden = false;
    el.btnAbort.disabled = false;
    el.btnAbort.innerHTML = '<span class="abort-icon"></span>停止';
    el.btnAbort.classList.remove('btn-continue');
    if (state.activeMsg) {
      state.activeMsg._phase = 'awaiting_plan';
      try { renderActive(); } catch (e) { console.error('renderActive(awaitingPlan):', e); }
      try { _finalizeBubbleStatus(state.activeRow, 'awaiting_plan'); } catch (e) { /* ignore */ }
    }
  } else if (wasStopped) {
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
      // ★ 待审批时绝不能糊成"（已完成处理）"：agent 此刻正阻塞在 plan_callback
      //   里等用户点批准，什么都没完成。要说清在等什么（2026-09-18 实测踩到）。
      const _phTxt = (state.activeMsg && state.activeMsg._awaitingPlan)
        ? '📋 AI 已提交实施计划，正在等待你审批。'
        : (wasStopped ? '⏹ 已停止生成' : '（本轮没有产生可显示的内容）');
      bubble.innerHTML = '<div class="msg-content">' + _phTxt + '</div>';
    }
  });

  // ★ 安全网：100ms 后扫描所有气泡，修复任何卡在"正在生成回答"的状态
  //   ★ 但如果气泡在等计划审批，跳过它 —— 那是个合法的中间态，不是"卡住"。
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
  // ★ 待审批时不能把 activeMsg 置空：resolvePlan 还要靠它清掉 _awaitingPlan 标记。
  //   其它分支照旧置空。
  if (!awaitingPlan) {
    state.activeMsg = null;
  }
  if (awaitingPlan) {
    // 计划待审批：保持提示可见，不要自动清除（用户可能过一会儿才回来看）
  } else if (turnsExhausted) {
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
    // ★ 待审批是个**合法的中间态**，不是"卡住"：agent 正阻塞在 plan_callback
    //   里等用户点批准。这里必须跳过，否则这套安全网会把"等待你审批计划"
    //   强刷成"回答完成" —— 用户以为跑完了，实际什么都没完成（2026-09-18 实测踩到）。
    if (bar.classList.contains('awaiting_plan')) return;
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
  bar.classList.remove('thinking', 'writing', 'working', 'awaiting_plan');
  bar.classList.add(phase);
  const textEl = bar.querySelector('.bubble-status-text');
  if (textEl) {
    if (phase === 'awaiting_plan') textEl.textContent = '📋 等待你审批计划';
    else if (phase === 'done') textEl.textContent = '回答完成';
    else if (phase === 'stopped') textEl.textContent = '已停止生成';
    else if (phase === 'exhausted') textEl.textContent = '执行轮次已用尽';
  }
  if (phase === 'awaiting_plan') {
    // 合法中间态：agent 阻塞在 plan_callback 里等用户点批准。
    // 图标用 spinner（还在等），徽标单独给一个"待审批"，视觉上区别于"已完成"。
    const badge = bar.querySelector('.bubble-status-badge');
    if (badge) { badge.textContent = '待审批'; badge.className = 'bubble-status-badge badge-working'; }
    const icon = bar.querySelector('.bubble-status-icon');
    if (icon) icon.innerHTML = '<span class="spin"></span>';
  } else if (phase === 'done') {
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
//
// ★ 2026-09-25 主人要求：「让不懂技术的用户也知道 AI 在干什么」。
//   原来的 `🔧 MultiEdit：app/client/src/pages/AIChat.tsx` 对非技术用户等于天书。
//   现在优先走 app.plain.js 的人话翻译层（`✏️ 正在改「身份管理弹窗」`），
//   翻译层缺失或抛错时退回原技术文案 —— **展示层绝不能因为翻译失败而空白**。
function formatToolStatus(ev) {
  const name = ev.name || 'tool';
  const input = ev.input || {};
  if (typeof plainStatusLine === 'function') {
    try {
      const line = plainStatusLine(name, input);
      if (line) return line;
    } catch (e) { /* fall through：翻译层异常不影响状态栏 */ }
  }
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
    case 'SubAgent':
      // 子 Agent 在 subagent_start 事件到达前会先到这里：给出初始状态文字
      return `🧩 子 Agent 跑中：${truncate(input.task || input.prompt || '', 60)}`;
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
    case 'SubAgent': return truncate(input.task || input.prompt || '', 50);
    default: return '';
  }
}

// ★ SubAgent 进度展示（2026-09-24 主人反馈）：子 Agent 跑多久都没信号 = 客户体验差到极致。
//   计时器每秒刷新状态栏：<任务摘要> · 第 N/M 轮 · 已跑 XmYs。
//   秒数在走 = AI 没卡死 = 客户不用猜"停了还是慢"。
function formatElapsed(sec) {
  if (sec < 60) return sec + 's';
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return m + 'm' + (s < 10 ? '0' : '') + s + 's';
}
let _subagentTimerId = null;
function startSubagentTimer() {
  stopSubagentTimer();
  _subagentTimerId = setInterval(updateSubagentStatus, 1000);
}
function stopSubagentTimer() {
  if (_subagentTimerId) { clearInterval(_subagentTimerId); _subagentTimerId = null; }
}
function updateSubagentStatus() {
  if (!state._subagent) return;
  const sa = state._subagent;
  const elapsedSec = Math.floor((Date.now() - sa.startTs) / 1000);
  const turnPart = sa.max_turns ? ` · 第 ${sa.turn}/${sa.max_turns} 轮` : '';
  // ★ 有"正在做什么"优先显示它——那是此刻真实的进展（如"跑测试"），
  //   比任务摘要有用得多；子 Agent 刚启动还没收到 action 时才退回任务摘要。
  //   文案刻意不说"子 Agent"（技术黑话），说"小助手"。
  const what = sa.action ? truncate(sa.action, 70) : truncate(sa.task, 50);
  const head = sa.action ? `🧩 小助手正在${what}` : `🧩 小助手去办：${what}`;
  setStatus(`${head}${turnPart} · 已跑 ${formatElapsed(elapsedSec)}`, 'tool');
}

// 收到新的 subagent_action 时重绘气泡，让卡片里的"当前动作"行跟着更新。
// updateActiveContent 只是标脏 + requestAnimationFrame 调度，频繁调用无副作用。
function rerenderActiveSubagentCard() {
  if (typeof updateActiveContent === 'function') updateActiveContent();
}

// ★ 子 Agent 跑中卡片（2026-09-24 主人反馈）：让 running 状态可见，避免 12 分钟"空白"假象。
//   卡片显示任务摘要 + spinner + 当前动作行（动作是"此刻在跑什么"，最关键的一条）。
function renderRunningSubagentCard(t) {
  const task = (t.input && (t.input.task || t.input.prompt)) || '';
  const short = truncate(task, 80);
  const sa = state._subagent || {};
  const act = sa.action ? escapeHtml(truncate(sa.action, 110)) : '';
  return '<div class="tool-block tool-running tool-subagent-running" data-tool-id="'
    + escapeHtml(t.tool_id || '') + '">'
    + '<div class="tool-header"><span class="tool-status-icon">'
    + '<span class="subagent-spinner"></span></span>'
    + '<span class="tool-name">🧩 小助手工作中</span>'
    + '<span class="tool-summary">' + escapeHtml(short) + '</span></div>'
    + (act ? '<div class="subagent-action">' + act + '</div>' : '')
    + '</div>';
}

/* ── 跑中工具可见性（2026-09-25）─────────────────────────────────────────
   长命令执行期间：轮次不推进 → 后端心跳不发（每 12 轮且只在轮次边界发）→
   气泡静止。用户无法区分"在跑"和"死了"。
   对策：跑过 8 秒的工具一律在气泡里出转圈卡片 + 每秒跳动的已执行时长。
   秒数在走 = 没卡死，这是最低成本也最可信的证据。 */
const RUNNING_TOOL_SHOW_AFTER_MS = 8000;

function runningToolElapsedMs(t) {
  if (!t || !t._startTs) return 0;
  return Date.now() - t._startTs;
}

function shouldShowRunningTool(t) {
  return !!t && t.status === 'running' && runningToolElapsedMs(t) >= RUNNING_TOOL_SHOW_AFTER_MS;
}

function renderRunningToolCard(t) {
  // 人话优先，翻译失败退回"正在调用 X"（展示层绝不能因为翻译出错就空白）
  let plain = null;
  if (typeof plainToolAction === 'function') {
    try { plain = plainToolAction(t.name, t.input); } catch (e) { plain = null; }
  }
  let stageIcon = '🔧';
  if (plain && plain.icon) {
    stageIcon = plain.icon;                    // 工具自带图标优先（如等待=⏳）
  } else if (typeof plainStage === 'function') {
    try {
      const st = plainStage(t.name);
      if (st && st.icon) stageIcon = st.icon;
    } catch (e) { /* 保持 🔧 */ }
  }
  const titleText = (plain && plain.text) ? ('正在' + plain.text) : ('正在调用 ' + String(t.name || ''));
  const subText = (plain && plain.sub) ? plain.sub : '';
  const start = t._startTs || Date.now();
  return '<div class="tool-block tool-running tool-live" data-tool-id="'
    + escapeHtml(String(t.tool_id || '')) + '">'
    + '<div class="tool-header"><span class="tool-status-icon">'
    + '<span class="subagent-spinner"></span></span>'
    + '<span class="tool-name">' + stageIcon + ' ' + escapeHtml(titleText) + '</span>'
    + (subText ? '<span class="tool-summary">' + escapeHtml(subText) + '</span>' : '')
    + '<span class="run-elapsed" data-start="' + start + '">'
    + formatElapsed(Math.floor((Date.now() - start) / 1000)) + '</span>'
    + '</div></div>';
}

// ★ 每秒跳一次：①新工具跨过阈值时整块重渲让卡片出现；②之后只改秒数文本（省开销）
function startRunningToolTicker() {
  if (state._runToolTimer) return;
  const tick = () => {
    let anyRunning = false;
    let needRender = false;
    const m = state.activeMsg;
    for (const t of ((m && m.tools) || [])) {
      if (!t || t.status !== 'running') continue;
      anyRunning = true;
      if (shouldShowRunningTool(t) && !t._shownRunning) { t._shownRunning = true; needRender = true; }
    }
    // 必须用 renderActive 整行重建（updateActiveContent 只重绘正文尾部，
    // 不会重新生成工具卡片——用它卡片根本出不来）。只在跨过阈值那一次重建。
    if (needRender && typeof renderActive === 'function') {
      try { renderActive(); } catch (e) { /* ignore */ }
    }
    document.querySelectorAll('.run-elapsed').forEach((n) => {
      const ts = Number(n.getAttribute('data-start') || 0);
      if (!ts) return;
      n.textContent = formatElapsed(Math.floor((Date.now() - ts) / 1000));
    });
    if (!anyRunning) stopRunningToolTicker();
  };
  tick();
  state._runToolTimer = setInterval(tick, 1000);
}

function stopRunningToolTicker() {
  if (state._runToolTimer) { clearInterval(state._runToolTimer); state._runToolTimer = null; }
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

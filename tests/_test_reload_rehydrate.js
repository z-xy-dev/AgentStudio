// 「刷新后复原工具卡片」—— 回归测试
// 从 static/js/app.js 抽取真实函数源码运行（不是副本），改了真代码测试自动跟上。
// 运行： node _test_reload_rehydrate.js
//
// 背景：后端落盘的是 OpenAI 格式消息（assistant.tool_calls + role:'tool' 结果），
// 不含前端展示用的 tools / files。以前刷新页面后：工具卡片整块消失，51 条
// role:'tool' 消息各自渲染成一个大气泡，把原始工具输出摊在对话里。
'use strict';
const fs = require('fs');
const path = require('path');

const { getAppSource } = require('./_appsrc.js');
const src = getAppSource();

// ---------- 抽取真实函数 ----------
function extractFn(name) {
  const re = new RegExp('(^|\\n)function ' + name + '\\s*\\(');
  const m = re.exec(src);
  if (!m) throw new Error('函数未找到: ' + name);
  const start = m.index + (m[1] ? 1 : 0);
  let i = src.indexOf('{', src.indexOf('(', start));
  let depth = 0, inStr = null, inLine = false, inBlock = false, j = i;
  for (; j < src.length; j += 1) {
    const c = src[j], n = src[j + 1];
    if (inLine) { if (c === '\n') inLine = false; continue; }
    if (inBlock) { if (c === '*' && n === '/') { inBlock = false; j += 1; } continue; }
    if (inStr) { if (c === '\\') { j += 1; continue; } if (c === inStr) inStr = null; continue; }
    if (c === '/' && n === '/') { inLine = true; j += 1; continue; }
    if (c === '/' && n === '*') { inBlock = true; j += 1; continue; }
    if (c === '"' || c === "'" || c === '`') { inStr = c; continue; }
    if (c === '{') depth += 1;
    else if (c === '}') { depth -= 1; if (depth === 0) { j += 1; break; } }
  }
  return src.slice(start, j);
}

const FNS = ['normalizePath', 'truncate', 'fileRank', 'setFileEntry',
  'updateFilesFromTool', 'rehydrateToolCards', 'collectLastTurnFiles'];
const PRELUDE = 'const FILE_KIND_RANK = { search: 0, read: 1, exec: 2, edit: 3 };';
const fnsSrc = FNS.map(extractFn).join('\n\n');
const factory = new Function('escapeHtml', PRELUDE + '\n' + fnsSrc
  + '\n\nreturn { ' + FNS.join(', ') + ' };');
const api = factory((s) => String(s == null ? '' : s));
const { rehydrateToolCards, updateFilesFromTool, collectLastTurnFiles } = api;

let pass = 0, fail = 0;
const out = [];
function ok(name, cond, extra) {
  if (cond) { pass += 1; out.push('  [ok]   ' + name); }
  else { fail += 1; out.push('  [FAIL] ' + name + (extra ? '  -> ' + extra : '')); }
}

// 造一段跟真实落盘格式一致的多轮对话（一轮 = 多条 assistant + 交替的 tool 结果）
function sample() {
  return [
    { role: 'user', content: '帮我看看这个项目', timestamp: 1 },
    { role: 'assistant', content: '先看一下文件', timestamp: 1,
      tool_calls: [{ id: 't1', type: 'function',
        function: { name: 'Read', arguments: '{"path":"src/a.js"}' } }] },
    { role: 'tool', tool_call_id: 't1', content: 'export const a = 1;', timestamp: 1 },
    { role: 'assistant', content: '再改一行', timestamp: 1,
      tool_calls: [{ id: 't2', type: 'function',
        function: { name: 'Edit', arguments: '{"path":"src/a.js","old_string":"1","new_string":"2"}' } }] },
    { role: 'tool', tool_call_id: 't2', content: '已修改 src/a.js（影响 3→5 行，行数变化：+2 行）', timestamp: 1 },
    { role: 'assistant', content: '', timestamp: 1,
      tool_calls: [
        { id: 't3', type: 'function', function: { name: 'Bash', arguments: '{"command":"rm -rf /tmp/build && cat src/b.js"}' } },
        { id: 't4', type: 'function', function: { name: 'Memory', arguments: '{"action":"save","text":"结论"}' } },
      ] },
    { role: 'tool', tool_call_id: 't3', content: '[用户拒绝了该操作]', timestamp: 1 },
    { role: 'tool', tool_call_id: 't4', content: '[Memory] 已保存到 [project_facts]', timestamp: 1 },
    { role: 'assistant', content: '## 结论\n全部做完了。', timestamp: 1 },
  ];
}

// ==================== A. 工具卡片复原 ====================
out.push('\n[A] tools 复原：从 tool_calls + role:tool 结果重建');
{
  const msgs = rehydrateToolCards(sample());
  const withCards = msgs.filter((m) => m.tools);
  ok('A1 三条带 tool_calls 的 assistant 的工具合起来拿到 tools（合并后只剩 head 一条）',
    withCards.length === 1 && withCards[0].tools.length === 4,
    '实际 ' + withCards.length + ' 条 / tools=' + (withCards[0] ? withCards[0].tools.length : 0));
  // ★ 2026-09-30 起一轮只留一个气泡：工具卡片全部归并到本轮**首条**（turn[0]），
  //   所以不能再按"每条 assistant 各自带几个 tools"断言 —— 那是合并前的形态。
  //   新契约：本轮所有工具都在 head.tools 里，一条不丢。
  ok('A2 三条 assistant 的工具都归并到本轮首条（1+1+2=4）',
    withCards.length === 1 && withCards[0].tools.length === 4,
    'cards=' + withCards.length + ' tools=' + (withCards[0] && withCards[0].tools.length));
  ok('A3 input 已解析成对象（不是 JSON 字符串）',
    withCards[0].tools[0].input && withCards[0].tools[0].input.path === 'src/a.js',
    JSON.stringify(withCards[0].tools[0].input));
  ok('A4 input 解析成功时不含 _raw 兜底',
    withCards[0].tools[0].input._raw === undefined);
  ok('A5 output 取到对应的 tool 结果',
    withCards[0].tools[0].output === 'export const a = 1;', withCards[0].tools[0].output);
  ok('A6 tool_id 与 tool_calls 的 id 一致', withCards[0].tools[0].tool_id === 't1'
    && withCards[0].tools[3].tool_id === 't4',
    withCards[0].tools.map((t) => t.tool_id).join(','));
  ok('A7 工具名保留', withCards[0].tools[3].name === 'Memory');
  ok('A8 无 tool_calls 的 assistant 不产生 tools',
    msgs[msgs.length - 1].tools === undefined || msgs[msgs.length - 1]._hidden === true);
  ok('A9 user 消息不受影响', msgs[0].role === 'user' && !msgs[0].tools);
}

// ==================== B. 拒绝 / 完成状态 ====================
out.push('\n[B] 状态推断：被拒绝的工具要显示 ⛔');
{
  const msgs = rehydrateToolCards(sample());
  // ★ 合并后所有工具都挂在 head（本轮首条 assistant）上，不再挂在各自的原消息上
  const head = msgs.find((m) => m.role === 'assistant' && !m._hidden);
  const t3 = head.tools.find((t) => t.tool_id === 't3');
  const t4 = head.tools.find((t) => t.tool_id === 't4');
  ok('B1 "[用户拒绝了该操作]" → denied', t3.status === 'denied', t3.status);
  ok('B2 正常结果 → done', t4.status === 'done', t4.status);
  ok('B3 拒绝时的 output 仍然保留', t3.output === '[用户拒绝了该操作]', t3.output);
}

// ==================== C. 原始工具输出不再渲染成气泡 ====================
out.push('\n[C] role:tool 消息标记 _hidden（内容已在工具卡片里）');
{
  const raw = sample();
  const msgs = rehydrateToolCards(raw);
  const toolMsgs = msgs.filter((m) => m.role === 'tool');
  ok('C1 全部 4 条 role:tool 都 _hidden', toolMsgs.length === 4
    && toolMsgs.every((m) => m._hidden === true), 'hidden=' + toolMsgs.filter((m) => m._hidden).length);
  // ★ 合并后同轮的尾巴 assistant 会被标记 _hidden（它不该再单独出一个气泡）。
  //   要守的是"user 永不被隐藏"+"每轮恰有一个可见 assistant"，而不是"assistant 都不隐藏"。
  const _visAsst = msgs.filter((m) => m.role === 'assistant' && !m._hidden);
  ok('C2 user 永不被隐藏，且每轮恰有一个可见 assistant',
    msgs.filter((m) => m.role === 'user').every((m) => !m._hidden) && _visAsst.length === 1,
    '可见 assistant=' + _visAsst.length);
  ok('C3 原始消息条数不变（fork 用的列表结构没被破坏）', msgs.length === raw.length);
  ok('C4 role:tool 的 content 没被改写（模型历史不受影响）',
    msgs[2].content === 'export const a = 1;');
}

// ==================== D. 文件卡片复原（复用实时路径的逻辑） ====================
// 实时渲染里一整轮只有一个气泡、共用一份 files，卡片挂在"首次打开该文件的工具"后面；
// 落盘却拆成多条 assistant。所以复原时要"整轮累积 + 只挂到首次打开它的那条消息"，
// 这样刷新前后看到的文件卡片位置完全一致，且同一文件不会出现两次。
out.push('\n[D] files 复原：与实时渲染一致（每个文件只出现一次）');
{
  const msgs = rehydrateToolCards(sample());
  const first = msgs[1].files || {};   // Read src/a.js（t1）
  const editMsg = msgs[3].files || {}; // Edit src/a.js（t2）
  const bashMsg = msgs[5].files || {}; // Bash（t3）+ Memory（t4）
  ok('D1 文件挂在"首次打开它"的工具那条消息上', first['src/a.js'] && first['src/a.js'].toolId === 't1',
    JSON.stringify(Object.keys(first)));
  ok('D2 后续 Edit 消息不再重复挂同一文件（卡片不会出现两次）', !editMsg['src/a.js'],
    JSON.stringify(Object.keys(editMsg)));
  ok('D3 Read→Edit 升级后 kind=edit，归属仍是 t1（卡片不跳位）',
    first['src/a.js'] && first['src/a.js'].kind === 'edit',
    first['src/a.js'] && first['src/a.js'].kind);
  ok('D4 Edit 的行数角标被解析出来（不丢 +N）',
    first['src/a.js'] && first['src/a.js'].lineInfo === '3→5' && first['src/a.js'].lineDiff === '+2',
    first['src/a.js'] && (first['src/a.js'].lineInfo + '/' + first['src/a.js'].lineDiff));
  ok('D5 Bash 命令里的路径被提取成 exec 条目',
    Object.values(bashMsg).some((f) => f.kind === 'exec'),
    JSON.stringify(Object.keys(bashMsg)));
  ok('D5b 选项（-rf）不被当成文件',
    !Object.keys(bashMsg).includes('-rf'), JSON.stringify(Object.keys(bashMsg)));
  ok('D6 与实时路径产出同样数量的文件条目（整轮只有 1 个源文件）',
    Object.keys(msgs[1].files || {}).concat(Object.keys(editMsg), Object.keys(bashMsg))
      .filter((k) => k === 'src/a.js').length === 1);
}

// ==================== E. 同一轮里重复的徽章/状态栏 ====================
out.push('\n[E] 一轮多条 assistant：只有首条留徽章、末条留完成状态');
{
  const msgs = rehydrateToolCards(sample());
  const asstIdx = [];
  msgs.forEach((m, i) => { if (m.role === 'assistant') asstIdx.push(i); });
  ok('E1 本轮共 4 条 assistant', asstIdx.length === 4, '实际 ' + asstIdx.length);
  ok('E2 首条不 quiet（保留模型徽章）', !msgs[asstIdx[0]]._quiet);
  ok('E3 中间两条 quiet（不重复显示徽章/状态栏）',
    msgs[asstIdx[1]]._quiet === true && msgs[asstIdx[2]]._quiet === true);
  ok('E4 末条不 quiet（保留"回答完成"）', !msgs[asstIdx[3]]._quiet);
  // 下一轮不受上一轮影响：每轮各自"首尾保留、中间 quiet"
  const msgs2 = rehydrateToolCards([
    { role: 'user', content: 'a' },
    { role: 'assistant', content: 'x1' }, { role: 'assistant', content: 'x2' }, { role: 'assistant', content: 'x3' },
    { role: 'user', content: 'b' },
    { role: 'assistant', content: 'y1' }, { role: 'assistant', content: 'y2' }, { role: 'assistant', content: 'y3' },
  ]);
  ok('E5 被 user 消息分隔的两轮互不影响',
    !msgs2[1]._quiet && msgs2[2]._quiet === true && !msgs2[3]._quiet
    && !msgs2[5]._quiet && msgs2[6]._quiet === true && !msgs2[7]._quiet,
    [1, 2, 3, 5, 6, 7].map((i) => msgs2[i]._quiet ? 'q' : '-').join(''));
  // 单条一轮（最常见）不该被标记 quiet
  const msgs3 = rehydrateToolCards([{ role: 'user', content: 'a' }, { role: 'assistant', content: 'x' }]);
  ok('E6 只有一条 assistant 的轮次不 quiet', !msgs3[1]._quiet);
}

// ==================== F. 健壮性 ====================
out.push('\n[F] 脏数据不崩、且幂等');
{
  let threw = null, msgs = null;
  try {
    msgs = rehydrateToolCards([
      { role: 'assistant', content: '', tool_calls: [{ id: 'x1', function: { name: 'Bash', arguments: '{坏 JSON' } }] },
      { role: 'assistant', content: '', tool_calls: [{ id: 'x2' }] },              // 没有 function
      { role: 'assistant', content: '', tool_calls: [{ id: 'x3', function: { name: 'Read', arguments: '' } }] },
      { role: 'tool', tool_call_id: null, content: 'x' },                          // 没有 tool_call_id
      null,                                                                        // 空条目
    ]);
  } catch (e) { threw = e; }
  ok('F1 脏数据不抛异常', !threw, threw && threw.message);
  // ★ 这 3 条 assistant 属于同一轮 → 合并后工具全在 head（msgs[0]）上，按 tool_id 取
  // ★ 这批脏数据里含 null 条目（就是要验证"不崩"），filter 必须防空
  const _fHead = msgs && msgs.filter((m) => m && m.role === 'assistant' && !m._hidden)[0];
  const _ftools = (_fHead && _fHead.tools) || [];
  const _byId = (id) => _ftools.filter((t) => t.tool_id === id)[0];
  ok('F2 非法 JSON 参数有 _raw 兜底', _byId('x1') && _byId('x1').input
    && typeof _byId('x1').input._raw === 'string', JSON.stringify(_byId('x1') && _byId('x1').input));
  ok('F3 缺 function 时不崩、名字有兜底', _byId('x2') && _byId('x2').name === 'tool',
    JSON.stringify(_byId('x2') && _byId('x2').name));
  ok('F4 空 arguments 不崩', _byId('x3') && _byId('x3').input
    && Object.keys(_byId('x3').input).length === 0);
  ok('F5 没有 tool_call_id 的 tool 消息也被隐藏',
    msgs && msgs.filter((m) => m && m.role === 'tool').every((m) => m._hidden === true));

  // 幂等：已经复原过的消息不该被重复追加
  const once = rehydrateToolCards(sample());
  const onceHead = once.filter((m) => m.role === 'assistant' && !m._hidden)[0];
  const n1 = onceHead.tools.length;
  const twice = rehydrateToolCards(once);
  const twiceHead = twice.filter((m) => m.role === 'assistant' && !m._hidden)[0];
  ok('F6 重复调用幂等（不会重复追加 tools）', twiceHead.tools.length === n1,
    n1 + ' -> ' + twiceHead.tools.length);
}

// ==================== G. 与实时路径同源 ====================
out.push('\n[G] 复用 updateFilesFromTool，而不是另写一套提取逻辑');
{
  const fnsBody = extractFn('rehydrateToolCards');
  ok('G1 rehydrateToolCards 内部调用 updateFilesFromTool',
    /updateFilesFromTool\s*\(/.test(fnsBody));
  ok('G2 没有另写路径提取正则（不重复实现）',
    !/setFileEntry\s*\(/.test(fnsBody), '发现直接调用 setFileEntry');
  // 同一个事件喂给实时路径与复原路径，结果必须一致
  const liveMsg = { files: {}, tools: [] };
  const ev = { name: 'Read', tool_id: 'zz', input: { path: 'src/b.js' }, output: 'x', status: 'done' };
  updateFilesFromTool(liveMsg, ev, { tool_id: 'zz' }, 'zz');
  const reMsg = rehydrateToolCards([
    { role: 'assistant', content: '', tool_calls: [{ id: 'zz', function: { name: 'Read', arguments: '{"path":"src/b.js"}' } }] },
    { role: 'tool', tool_call_id: 'zz', content: 'x' },
  ])[0];
  ok('G3 实时路径与复原路径产出一致的文件条目',
    JSON.stringify(reMsg.files['src/b.js']) === JSON.stringify(liveMsg.files['src/b.js']),
    JSON.stringify(reMsg.files['src/b.js']) + ' vs ' + JSON.stringify(liveMsg.files['src/b.js']));
}

// ==================== H. 右侧文件面板：刷新后按"最近一轮"复原 ====================
out.push('\n[H] collectLastTurnFiles：右侧面板与实时一致');
{
  const msgs = rehydrateToolCards(sample());
  const last = collectLastTurnFiles(msgs);
  ok('H1 最近一轮动过的文件都在（含被 Edit 升级的）', !!last['src/a.js']
    && last['src/a.js'].kind === 'edit', JSON.stringify(Object.keys(last)));
  // 再接一轮：面板只反映最后那一轮
  const more = rehydrateToolCards(msgs.concat([
    { role: 'user', content: '第二轮' },
    { role: 'assistant', content: '', tool_calls: [{ id: 'u1', function: { name: 'Read', arguments: '{"path":"src/c.js"}' } }] },
    { role: 'tool', tool_call_id: 'u1', content: 'c' },
  ]));
  const last2 = collectLastTurnFiles(more);
  ok('H2 只取最近一轮，不含更早那轮的文件', !!last2['src/c.js'] && !last2['src/a.js'],
    JSON.stringify(Object.keys(last2)));
  ok('H3 没有 user 分隔时也能收敛（不越界）', Object.keys(collectLastTurnFiles([])).length === 0);
  ok('H4 全空会话返回空对象（面板显示"暂无文件操作"）',
    Object.keys(collectLastTurnFiles([{ role: 'assistant', content: 'x' }])).length === 0);
}

// ==================== I. 一轮合并回一个气泡（2026-09-30 修）====================
// 背景：刷新/切会话后，原来按落盘的每条 assistant 各建一行 → 一条长任务
// 被拆成上百个气泡，最后的文字总结被顶到一万多 px 之外，用户以为"AI 没总结"。
// 现在 rehydrateToolCards 会把 `[user, ...asst]` 归成一轮，只留 turn[0] 渲染。
out.push('\n[I] 一轮一个气泡：落盘 assistant 合并，narr_break 重建');
{
  const msgs = rehydrateToolCards(sample());
  const users = msgs.filter((m) => m.role === 'user').length;
  const asstVisible = msgs.filter((m) => m.role === 'assistant' && !m._hidden);
  // sample() 只有 1 条 user，所以整段是同一轮 → 可见 assistant 应为 1
  ok('I1 一轮只留一个可见 assistant（其余 _hidden）',
    users === 1 && asstVisible.length === 1, 'user=' + users + ' asst=' + asstVisible.length);
  const head = asstVisible[0];
  ok('I2 合并后的正文 = 各段拼起来（含最后那段结论）',
    (head.content || '').indexOf('结论') >= 0 && (head.content || '').indexOf('再改一行') >= 0,
    (head.content || '').slice(0, 60));
  ok('I3 工具卡片一条不丢（原 4 个工具全在）',
    (head.tools || []).length === 4, 'tools=' + ((head.tools || []).length));
  ok('I4 重建出 narr_break 切分点（不是把正文全堆末尾）',
    Array.isArray(head._narrBreaks) && head._narrBreaks.length >= 1,
    'breaks=' + ((head._narrBreaks || []).length));
  ok('I5 尾巴被标 _hidden 且不再带 tools（不重复渲染）',
    msgs.filter((m) => m.role === 'assistant' && m._hidden).every((m) => m.tools === undefined));
}

console.log(out.join('\n'));
console.log('\n结果: ' + pass + ' 通过 / ' + fail + ' 失败');
process.exit(fail ? 1 : 0);

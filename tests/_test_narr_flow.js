// 叙述与动作交错流（v22 narration-flow）—— 回归测试
// 从 static/js/app.js 抽取真实函数源码运行（不是副本），改了真代码测试自动跟上。
// 运行： NODE_PATH=<含 jsdom 的 node_modules 目录> \
//        node _test_narr_flow.js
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

const FNS = ['_mdIsRowLine', '_mdIsSepLine', '_openTableAt', '_tableContinuationEnd',
  '_stitchTableFragments', '_narrTail', 'buildNarrationFlow'];
const fnsSrc = FNS.map(extractFn).join('\n\n');

let pass = 0, fail = 0;
const out = [];
function ok(name, cond, extra) {
  if (cond) { pass += 1; out.push('  ✅ ' + name); }
  else { fail += 1; out.push('  ❌ ' + name + (extra ? '  → ' + extra : '')); }
}

// ---------- 依赖桩：全部打成可定位的标记，用来断言"叙述 → 动作"的先后顺序 ----------
const STUBS = {
  // 渲染「说明」正文段
  renderMarkdown: (c) => '[md:' + String(c == null ? '' : c).slice(0, 6) + ']',
  // 渲染工具卡片（带工具 id）
  renderTool: (t) => '[tool:' + (t && t.tool_id) + ']',
  // 渲染该工具打开的文件卡片（把归属 toolId 透出来，方便断言"动作紧跟在说明之后"）
  renderFileChips: (files, toolId) => '[chips:' + toolId + ']',
};

const factory = new Function(
  'renderTool', 'renderFileChips', 'renderMarkdown',
  fnsSrc + '\n\nreturn { ' + FNS.join(', ') + ' };');
const api = factory(STUBS.renderTool, STUBS.renderFileChips, STUBS.renderMarkdown);
const { _narrTail, buildNarrationFlow, _stitchTableFragments } = api;

// 构造一个工具
function tool(id, name, status) {
  return { tool_id: id, name: name || 'Read', status: status || 'done', input: {}, output: '' };
}

// ==================== A. 无切分标记：保持"过程在上、结论在下"原样 ====================
out.push('\n[A] 无 narr_break 的旧会话 / 后台回填：结论统一排最后');
{
  const msg = {
    role: 'assistant', _phase: 'done', content: '最终结论',
    tools: [tool('t1', 'Read'), tool('t2', 'Read')],
    files: {},
  };
  const html = buildNarrationFlow(msg);
  const i1 = html.indexOf('[tool:t1]');
  const i2 = html.indexOf('[tool:t2]');
  const iMd = html.indexOf('[md:');
  ok('A1 两个工具卡片都渲染了', i1 >= 0 && i2 >= 0);
  ok('A2 正文（结论）排在所有工具卡片之后', i1 < iMd && i2 < iMd, `t1=${i1} t2=${i2} md=${iMd}`);
  ok('A3 没有 flow-text 块（没切分就不交错）', !html.includes('flow-text'));
}

// ==================== B. 单轮切分：说明一句 → 跟着这次动作 ====================
out.push('\n[B] 一轮叙述 + 工具：说明在上、动作在下、正文（结论）收尾');
{
  const msg = {
    role: 'assistant', _phase: 'writing', content: '先读一下配置。',
    tools: [tool('t1', 'Read'), tool('t2', 'Read')],
    files: {},
    _narrBreaks: [{ len: 6, tids: ['t1', 't2'] }],
  };
  const html = buildNarrationFlow(msg);
  const iFlow = html.indexOf('flow-text');
  const i1 = html.indexOf('[tool:t1]');
  const i2 = html.indexOf('[tool:t2]');
  // 结尾的"正文/结论"尾巴里 renderMarkdown 渲染的是切分点之后的剩余正文（这里是"。"）
  const iTail = html.indexOf('[md:。]');
  ok('B1 叙述段 flow-text 在最前', iFlow >= 0 && iFlow < i1, `flow=${iFlow} t1=${i1}`);
  ok('B2 工具卡片 t1 紧跟在叙述之后', iFlow < i1);
  ok('B3 两个工具按 tids 顺序：t1 < t2', i1 < i2, `t1=${i1} t2=${i2}`);
  ok('B4 全部动作都在结论尾巴之前', i2 < iTail, `t2=${i2} tail=${iTail}`);
  ok('B5 叙述正文确实被切进 flow-text（含"先读"）', html.includes('先读'));
}

// ==================== C. 多轮切分：说明 → 动作 → 再说明 → 再动作 → 结论 ====================
out.push('\n[C] 多轮叙述 + 多个工具：严格按 narr_break 顺序交错');
{
  // 内容 = T1(10) + T2(10) + "final"(5) = 25 字符；
  // 切分点设在 10、20，则 slice(10,20)=T2、slice(20)="final"，便于断言尾巴。
  const content = '0123456789ABCDEFGHIJfinal';
  const msg = {
    role: 'assistant', _phase: 'writing', content,
    tools: [tool('t1', 'Read'), tool('t2', 'Edit')],
    files: {},
    _narrBreaks: [
      { len: 10, tids: ['t1'] },
      { len: 20, tids: ['t2'] },
    ],
  };
  const html = buildNarrationFlow(msg);
  const flowIdx = [];
  let from = 0;
  while (true) {
    const x = html.indexOf('flow-text', from);
    if (x < 0) break;
    flowIdx.push(x); from = x + 1;
  }
  const i1 = html.indexOf('[tool:t1]');
  const i2 = html.indexOf('[tool:t2]');
  // 结论尾巴渲染的是最后一个切分点之后的正文 "final"
  const iTail = html.indexOf('[md:final]');
  ok('C1 有两段叙述流', flowIdx.length === 2, 'flow count=' + flowIdx.length);
  ok('C2 顺序：叙述1 < t1 < 叙述2 < t2 < 正文',
    flowIdx[0] < i1 && i1 < flowIdx[1] && flowIdx[1] < i2 && i2 < iTail,
    `f1=${flowIdx[0]} t1=${i1} f2=${flowIdx[1]} t2=${i2} tail=${iTail}`);
}

// ==================== G. 异常兜底：不在任何 tids 里的工具，落在结论尾巴之后 ====================
out.push('\n[G] 兜底：异常漏标的工具排在结论尾巴之后（不破坏前面的交错）');
{
  const content = '先读配置。';
  const msg = {
    role: 'assistant', _phase: 'writing', content,
    tools: [tool('t1', 'Read'), tool('t2', 'Edit')],
    files: {},
    _narrBreaks: [{ len: 5, tids: ['t1'] }], // t2 故意漏标
  };
  const html = buildNarrationFlow(msg);
  const iTail = html.indexOf('[md:。]');      // 尾巴正文 "。"
  const i2 = html.indexOf('[tool:t2]');
  ok('G1 漏标工具 t2 仍被渲染（兜底）', i2 >= 0);
  ok('G2 漏标工具排在结论尾巴之后', i2 > iTail, `t2=${i2} tail=${iTail}`);
}

// ==================== D. 叙述为空串（只有空白）：不渲染空壳 flow-text ====================
out.push('\n[D] 叙述段为空白时：不生成空 flow-text，直接落动作');
{
  const msg = {
    role: 'assistant', _phase: 'writing', content: '   ',
    tools: [tool('t1', 'Read')],
    files: {},
    _narrBreaks: [{ len: 3, tids: ['t1'] }],
  };
  const html = buildNarrationFlow(msg);
  ok('D1 没有空白 flow-text 块', !html.includes('flow-text'));
  ok('D2 工具卡片仍渲染', html.includes('[tool:t1]'));
}

// ==================== E. _narrTail：流式增量只重绘最后一个切分点之后的正文 ====================
out.push('\n[E] _narrTail 实时尾巴计算');
{
  const msg = { content: 'abcdefghij', _narrBreaks: [{ len: 3 }, { len: 6 }] };
  const tail = _narrTail(msg);
  ok('E1 取最大切分点之后的内容', tail === 'ghij', 'tail=' + tail);

  const msg2 = { content: 'hello', _narrBreaks: [] };
  ok('E2 无切分点 → 返回整段正文', _narrTail(msg2) === 'hello');

  const msg3 = { content: 'xyz', _narrBreaks: null };
  ok('E3 _narrBreaks 为空/null 不报错', _narrTail(msg3) === 'xyz');

  const msg4 = { content: 'ab', _narrBreaks: [{ len: 9 }] };
  ok('E4 切分点超过正文长度 → 安全截断为""', _narrTail(msg4) === '');
}

// ==================== F. 每个工具只渲染一次（placed 去重） ====================
out.push('\n[F] 同一工具被多个切分点引用也只出现一次');
{
  const msg = {
    role: 'assistant', _phase: 'writing', content: 'aabbcc',
    tools: [tool('t1', 'Read')],
    files: {},
    _narrBreaks: [
      { len: 2, tids: ['t1'] },
      { len: 4, tids: ['t1'] },
    ],
  };
  const html = buildNarrationFlow(msg);
  const count = (html.match(/\[tool:t1\]/g) || []).length;
  ok('F1 t1 卡片只渲染一次', count === 1, 'count=' + count);
}

// ==================== H. 表格被切分：跨 narr_break 拼回一块 ====================
out.push('\n[H] 表格中途插工具：被切开的表格在渲染前拼回一块');
{
  const seg1 = '查一下各模型余额。\n\n| 模型 | 余额 |\n|---|---|\n';
  const seg2 = '| deepseek | ¥5.88 |\n';
  const seg3 = '\n汇总：两家都正常。';
  const content = seg1 + seg2 + seg3;
  const msg = {
    role: 'assistant', _phase: 'done', content,
    tools: [tool('t1', 'Skill')],
    files: {},
    _narrBreaks: [
      { len: seg1.length, tids: ['t1'] },
      { len: seg1.length + seg2.length, tids: [] },
    ],
  };
  // 直接验证拼接函数：表头块吸收后续的表格行
  const segs = [seg1, seg2, seg3];
  _stitchTableFragments(segs);
  ok('H1 续行并回前段', segs[0].includes('|---|---|') && segs[0].includes('| deepseek | ¥5.88 |'),
    JSON.stringify(segs));
  ok('H2 中段被吸收成空串', segs[1] === '', JSON.stringify(segs[1]));
  ok('H3 尾段只剩总结正文', segs[2] === seg3, JSON.stringify(segs[2]));

  const html = buildNarrationFlow(msg);
  const flowCount = (html.match(/flow-text/g) || []).length;
  const iTool = html.indexOf('[tool:t1]');
  // ★ 2026-09-24 修复：现在 buildNarrationFlow 中间段也带 msg-content 类（修表格
  //   无边框 bug），所以 indexOf 找的是最早出现的位置（中间段，在工具前），
  //   用 lastIndexOf 找**最末尾**的 msg-content 才是叙述流尾巴。
  const iTail = html.lastIndexOf('msg-content');
  ok('H4 表格拼合后只剩 1 段叙述块（原来会被劈成 2 段）', flowCount === 1, 'count=' + flowCount);
  ok('H5 叙述流尾段在拼合表格之后', iTool > 0 && iTail > iTool, `tool=${iTool} tail=${iTail}`);
}

// ==================== H2. 完整表格 + 新表格不误拼 ====================
out.push('\n[H2] 完整表格后跟新表格：不误拼');
{
  const segs = ['| h1 | h2 |\n|---|---|\n| a | b |\n\n中间正文', '| h3 | h4 |\n|---|---|\n| c | d |'];
  _stitchTableFragments(segs);
  ok('H2-1 新表格保持独立', segs[1] === '| h3 | h4 |\n|---|---|\n| c | d |', JSON.stringify(segs[1]));
  ok('H2-2 前段原样', segs[0] === '| h1 | h2 |\n|---|---|\n| a | b |\n\n中间正文');
}

console.log('叙述与动作交错流（v22）—— 回归测试');
out.forEach((l) => console.log(l));
console.log(`\n结果: ${pass} 通过 / ${fail} 失败`);
process.exit(fail ? 1 : 0);

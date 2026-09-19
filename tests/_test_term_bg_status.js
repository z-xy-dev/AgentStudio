'use strict';
// 回归：后台任务**启动成功**时不得弹出「检测到命令执行失败」（2026-09-19 截图）。
//
// 事故：用户在 interview-assistant 里跑全量回归，终端顶部挂着红色
// 「⚠ 检测到命令执行失败 · 🔧 让 AI 分析并修复」提示条，而实际上
// 测试全绿、后台任务正常启动。
//
// 根因：exec_cmd._bash_background 在等完 6 秒启动输出后，会带
//   is_end:true、exit_code:**null** 推一批启动输出（null 的语义是
//   "任务已启动、仍在跑"）。前端旧写法只认 0 / -1 / -2，
//   其余一律走 else 分支 → setTerminalStatus('error') + showDebugBanner(null)
//   → 每个正常启动的后台任务都会误报失败，而且提示条文案是"退出码 null"。
//
// 修法：退出码判定收敛到 handleBashOutputEnd，null/undefined = 运行中。
// 运行： node tests/_test_term_bg_status.js
const fs = require('fs');
const path = require('path');

const { getAppSource } = require('./_appsrc.js');
const src = getAppSource();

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

let fails = 0;
function ok(desc, cond, detail) {
  console.log((cond ? '[PASS] ' : '[FAIL] ') + desc + (cond ? '' : '  -> ' + detail));
  if (!cond) fails += 1;
}

// ---------- 用真实函数源码搭最小环境 ----------
// ★ 注意：**不能**把真实的 showDebugBanner/hideDebugBanner 声明和 handleBashOutputEnd
//   拼在同一作用域里——函数声明会遮蔽同名形参，桩就永远收不到调用（第一版踩到）。
//   所以分支判定与文案渲染分别搭两个环境。
function makeEnv() {
  const calls = [];
  const mod = new Function(
    'setTerminalStatus', 'showDebugBanner', 'hideDebugBanner',
    extractFn('handleBashOutputEnd') + '\n\nreturn { handleBashOutputEnd };'
  )(
    (s, t) => calls.push(['status', s, t]),
    (c) => calls.push(['banner', c]),
    () => calls.push(['hideBanner'])
  );
  return { mod, calls };
}

function makeBannerEnv() {
  const textNode = { textContent: '' };
  const el = { termDebugBanner: { hidden: true, querySelector: () => textNode } };
  const mod = new Function(
    'el',
    extractFn('showDebugBanner') + '\n' + extractFn('hideDebugBanner') +
    '\n\nreturn { showDebugBanner, hideDebugBanner };'
  )(el);
  return { mod, el, textNode };
}

const BG_STARTED = {
  type: 'bash_output', tool_id: 't1',
  line: '[后台命令正在运行中 · task_id=bg-38b3af98ea78 · PID=42632]',
  is_end: true, exit_code: null,
};

console.log('== 1. 核心：后台任务启动成功（exit_code=null）不得报失败 ==');
{
  const { mod, calls } = makeEnv();
  mod.handleBashOutputEnd(BG_STARTED);
  const kinds = calls.map(c => c[0]);
  ok('不弹错误提示条', !kinds.includes('banner'), JSON.stringify(calls));
  ok('隐藏提示条（清掉上一次的残留）', kinds.includes('hideBanner'), JSON.stringify(calls));
  ok('状态栏不是 error', !calls.some(c => c[0] === 'status' && c[1] === 'error'), JSON.stringify(calls));
  ok('状态栏是 running/后台运行中',
    calls.some(c => c[0] === 'status' && c[1] === 'running'), JSON.stringify(calls));
}
{
  const { mod, calls } = makeEnv();
  mod.handleBashOutputEnd({ type: 'bash_output', is_end: true }); // exit_code 缺省
  ok('exit_code 字段缺省（undefined）同样不报失败',
    !calls.some(c => c[0] === 'banner'), JSON.stringify(calls));
}

console.log('== 2. 真正的失败/停止/超时仍要吭声（不许把闸门一起关掉） ==');
{
  const { mod, calls } = makeEnv();
  mod.handleBashOutputEnd({ is_end: true, exit_code: 0 });
  ok('退出码 0 → 已完成 + 不弹条',
    calls.some(c => c[0] === 'status' && c[1] === 'done') && !calls.some(c => c[0] === 'banner'),
    JSON.stringify(calls));
}
{
  const { mod, calls } = makeEnv();
  mod.handleBashOutputEnd({ is_end: true, exit_code: -1 });
  ok('退出码 -1（用户停止）→ 已停止 + 不弹条',
    calls.some(c => c[0] === 'status' && c[1] === 'error' && c[2] === '已停止') &&
    calls.some(c => c[0] === 'hideBanner'), JSON.stringify(calls));
}
{
  const { mod, calls } = makeEnv();
  mod.handleBashOutputEnd({ is_end: true, exit_code: -2 });
  ok('退出码 -2（超时）→ 弹条（文案不带"退出码"）',
    calls.some(c => c[0] === 'banner' && c[1] === 'TIMEOUT'), JSON.stringify(calls));
}
{
  const { mod, calls } = makeEnv();
  mod.handleBashOutputEnd({ is_end: true, exit_code: 1 });
  ok('退出码 1 → 弹条（真实失败必须提示）',
    calls.some(c => c[0] === 'banner' && c[1] === 1), JSON.stringify(calls));
}

console.log('== 3. 非 is_end 事件不受影响 ==');
{
  const { mod, calls } = makeEnv();
  mod.handleBashOutputEnd({ type: 'bash_output', line: 'ok', is_end: false });
  mod.handleBashOutputEnd(null);
  mod.handleBashOutputEnd(undefined);
  ok('is_end=false / null / undefined 都不动状态（且不抛）', calls.length === 0, JSON.stringify(calls));
}

console.log('== 4. 提示条文案 ==');
{
  const { mod, textNode } = makeBannerEnv();
  mod.showDebugBanner(1);
  ok('真实退出码 → 带退出码数字', textNode.textContent === '检测到命令执行失败（退出码 1）', textNode.textContent);
  mod.showDebugBanner('TIMEOUT');
  ok('超时 → 文案不带"退出码"', textNode.textContent === '检测到命令超时被终止', textNode.textContent);
}
{
  const { mod } = makeBannerEnv();
  const bannerSrc = extractFn('showDebugBanner');
  ok('提示条源码不把退出码直接拼进文案（超时有专门文案）',
    bannerSrc.includes('TIMEOUT') && bannerSrc.includes('检测到命令超时被终止'), bannerSrc);
}

console.log('== 5. 源码留痕（防退化） ==');
const eventsSrc = fs.readFileSync(path.join(__dirname, '..', 'static', 'js', 'app.events.js'), 'utf8');
const usageSrc = fs.readFileSync(path.join(__dirname, '..', 'static', 'js', 'app.usage.js'), 'utf8');
ok('app.events.js 通过 handleBashOutputEnd 判定退出码',
  eventsSrc.includes('handleBashOutputEnd(ev)'), '未接线');
ok('app.events.js 里不再有内联的「退出码 ${code}」分支',
  !eventsSrc.includes('setTerminalStatus(\'error\', `退出码 ${code}`)'), '旧分支还在');
ok('app.usage.js 写明 null = 后台运行中',
  usageSrc.includes('exit_code === null') && usageSrc.includes('后台运行中'), '缺少 null 分支');
ok('exec_cmd.py 仍然用 exit_code=None 表示"仍在跑"（前后端契约一致）',
  fs.readFileSync(path.join(__dirname, '..', 'agent', 'tools', 'exec_cmd.py'), 'utf8')
    .includes('"is_end": True, "exit_code": None}'));

console.log();
if (fails) { console.log('FAILED: ' + fails + ' 项'); process.exit(1); }
console.log('ALL-PASS 15/15');

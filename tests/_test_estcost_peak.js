'use strict';
// _test_estcost_peak.js — 前端 estCost 的峰值倍率（peak_multiplier）口径测试
//
// 背景：后端 harness._cost 在高峰时段（北京时间 9-12 / 14-18）会把成本
// 整体乘 pricing.peak_multiplier（DeepSeek 配了 2）。前端 estCost 旧版
// **完全没有这段逻辑** → 白天显示的花费只有真实值的一半（低报），
// 而低报比高报更危险：用户会以为还有预算，直到被成本熔断拦下。
//
// 这个测试守住三件事：
//   ① 非高峰：不加倍（= 老行为，不能因为加了峰值逻辑就无差别翻倍）
//   ② 高峰：  按 peak_multiplier 精确加倍
//   ③ 拿不到后端下发的时段窗口时：退回"不加倍"（宁可低报也不虚报）
//
// 峰值判定依赖 state.peakWindows（后端 /api/balance 下发），
// 这里直接构造 state 来驱动，不 mock 时间（前端不用自己的时钟判断，
// 见 app.core.js 的 _isPeakByServerWindows 注释）。

const fs = require('fs');
const path = require('path');

const CORE = path.join(__dirname, '..', 'static', 'js', 'app.core.js');
const src = fs.readFileSync(CORE, 'utf8');

let pass = 0, fail = 0;
function check(name, cond, extra) {
  if (cond) { pass++; console.log('  ok   ' + name); }
  else { fail++; console.log('  FAIL ' + name + (extra !== undefined ? '  → ' + JSON.stringify(extra) : '')); }
}

// 从 app.core.js 抽出 estCost + _isPeakByServerWindows（连带函数一起 eval，
// 避免"自己验自己"：不复制实现，直接跑真实代码）
function grab(name) {
  const re = new RegExp('(?:^|\\n)function ' + name + '\\s*\\([\\s\\S]*?\\n\\}');
  const m = src.match(re);
  if (!m) throw new Error('找不到函数 ' + name);
  return m[0];
}

const sandbox = {};
const code = grab('_isPeakByServerWindows') + '\n' + grab('estCost') + '\n' +
  'globalThis._isPeakByServerWindows = _isPeakByServerWindows;' +
  'globalThis.estCost = estCost;';
// state 用沙箱里的假对象（真实 state 在 app.core.js 顶部，带一堆 DOM 查询）
const runner = new Function('state', 'Date', code + '\nreturn {estCost, _isPeakByServerWindows};');

// DeepSeek 真实档位：input 1.5 / output 6 / cache_input 0.02 / unit 1e6
const PRICING = { input: 1.5, output: 6, unit: 1000000, cache_input: 0.02,
                  currency: 'USD', peak_multiplier: 2 };

// 北京时间 10:00 = 高峰
const BJ_PEAK = new Date('2026-09-23T10:00:00+08:00');
// 北京时间 20:00 = 非高峰
const BJ_OFF = new Date('2026-09-23T20:00:00+08:00');
const WINDOWS = [{ start: 9, end: 12 }, { start: 14, end: 18 }];

function mkState(windows) { return { peakWindows: windows }; }
// 让被测代码里的 Date.now()/new Date(...) 都拿到我们指定的时刻。
// getTimezoneOffset 保持真实值（被测代码用它做时区换算，伪造它等于把
// 被测逻辑本身绕过去了）。
function mkDate(ts) {
  const RealDate = Date;
  function FakeDate(v) {
    return v === undefined ? new RealDate(ts) : new RealDate(v);
  }
  FakeDate.now = () => ts;
  FakeDate.prototype = RealDate.prototype;
  FakeDate.parse = RealDate.parse;
  FakeDate.UTC = RealDate.UTC;
  return FakeDate;
}

console.log('[1] 非高峰（20:00）：不加倍');
{
  const r = runner(mkState(WINDOWS), mkDate(BJ_OFF));
  check('_isPeakByServerWindows() = false', r._isPeakByServerWindows() === false);
  // 1M 输入全未命中 = 1.5 / 1M 输出 = 6
  const c = r.estCost({ prompt_tokens: 1000000, completion_tokens: 1000000,
                        cache_hit_tokens: 0 }, PRICING);
  check('成本 = 1.5 + 6 = 7.5（未加倍）', Math.abs(c - 7.5) < 1e-9, c);
}

console.log('[2] 高峰（10:00）：整体 ×2');
{
  const r = runner(mkState(WINDOWS), mkDate(BJ_PEAK));
  check('_isPeakByServerWindows() = true', r._isPeakByServerWindows() === true);
  const c = r.estCost({ prompt_tokens: 1000000, completion_tokens: 1000000,
                        cache_hit_tokens: 0 }, PRICING);
  check('成本 = 7.5 × 2 = 15（已加倍）', Math.abs(c - 15) < 1e-9, c);
}

console.log('[3] 峰值 + 缓存命中 组合（两个倍率不能互相吃掉）');
{
  const r = runner(mkState(WINDOWS), mkDate(BJ_PEAK));
  // 1M 输入全命中（0.02） + 1M 输出（6） = 6.02 → ×2 = 12.04
  const c = r.estCost({ prompt_tokens: 1000000, completion_tokens: 1000000,
                        cache_hit_tokens: 1000000 }, PRICING);
  check('成本 = (0.02 + 6) × 2 = 12.04', Math.abs(c - 12.04) < 1e-9, c);
}

console.log('[4] 拿不到后端时段（老后端/请求失败）：退回不加倍');
{
  const r1 = runner(mkState([]), mkDate(BJ_PEAK));
  check('peakWindows=[] 即使 10:00 也不加倍', r1._isPeakByServerWindows() === false);
  const c1 = r1.estCost({ prompt_tokens: 1000000, completion_tokens: 0,
                          cache_hit_tokens: 0 }, PRICING);
  check('成本 = 1.5（不加倍，不虚报）', Math.abs(c1 - 1.5) < 1e-9, c1);

  const r2 = runner(mkState(null), mkDate(BJ_PEAK));
  check('peakWindows=null 不抛异常且不加倍', r2._isPeakByServerWindows() === false);
}

console.log('[5] 窗口边界（end 不含，与后端 _peak_now 同语义）');
{
  const W = mkState(WINDOWS);
  const at = (h) => runner(W, mkDate(new Date('2026-09-23T' + String(h).padStart(2, '0') + ':00:00+08:00')))
    ._isPeakByServerWindows();
  check('08:00 非高峰', at(8) === false);
  check('09:00 高峰（start 含）', at(9) === true);
  check('11:00 高峰', at(11) === true);
  check('12:00 非高峰（end 不含）', at(12) === false);
  check('13:00 非高峰', at(13) === false);
  check('14:00 高峰（start 含）', at(14) === true);
  check('17:00 高峰', at(17) === true);
  check('18:00 非高峰（end 不含）', at(18) === false);
  check('23:00 非高峰', at(23) === false);
}

console.log('[6] peak_multiplier 缺省 / 为 1 → 无峰谷，乘不乘都一样');
{
  const r = runner(mkState(WINDOWS), mkDate(BJ_PEAK));
  const noPm = { input: 1.5, output: 6, unit: 1000000, cache_input: null };
  const c1 = r.estCost({ prompt_tokens: 1000000, completion_tokens: 0, cache_hit_tokens: 0 }, noPm);
  check('未配 peak_multiplier：高峰也不加倍', Math.abs(c1 - 1.5) < 1e-9, c1);

  const pm1 = Object.assign({}, noPm, { peak_multiplier: 1 });
  const c2 = r.estCost({ prompt_tokens: 1000000, completion_tokens: 0, cache_hit_tokens: 0 }, pm1);
  check('peak_multiplier=1：高峰也不加倍', Math.abs(c2 - 1.5) < 1e-9, c2);
}

console.log('[7] 后端仍下发 peak_windows（真源不失效）');
{
  // 直接读 harness.py 源码确认常量还在、且 _peak_now 用它（防止有人把
  // peak_windows_bj 删了但前端还指望它）
  const H = fs.readFileSync(path.join(__dirname, '..', 'agent', 'harness.py'), 'utf8');
  check('harness 定义了 _PEAK_WINDOWS_BJ', /_PEAK_WINDOWS_BJ\s*=\s*\(\(9,\s*12\),\s*\(14,\s*18\)\)/.test(H));
  check('harness 暴露 peak_windows_bj()', /def peak_windows_bj\(/.test(H));
  check('_peak_now 复用同一常量', /return any\(a <= h < b for a, b in _PEAK_WINDOWS_BJ\)/.test(H));
  // server.py 要在 /api/balance 里下发（2026-09-23 拆分后实现位于 webapp/routes_config.py）
  const S = fs.readFileSync(path.join(__dirname, '..', 'server.py'), 'utf8')
    + fs.readdirSync(path.join(__dirname, '..', 'webapp')).filter(f => f.endsWith('.py'))
        .map(f => fs.readFileSync(path.join(__dirname, '..', 'webapp', f), 'utf8')).join('');
  check('server 在 /api/balance 下发 peak_windows', /"peak_windows": pw/.test(S));
  check('前端 fetchBalances 消费 peak_windows', /d\.peak_windows/.test(src));
}

console.log('\n结果: ' + pass + ' 通过 / ' + fail + ' 失败');
process.exit(fail ? 1 : 0);

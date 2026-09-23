'use strict';
// estCost 的缓存分档计价测试（2026-09-23）。
//
// 背景（实测缺陷）：
//   前端 estCost 把 prompt_tokens **全部按全价**算，完全没看 cache_hit_tokens。
//   而 usage.json 旧版也根本没记这个字段（server.py 3 个 record 调用点都丢了），
//   于是"累积预估花费"长期虚高。deepseek 实测 input=1.5 / cache_input=0.02，
//   相差 75 倍；缓存命中率实测 99.5%，所以虚高幅度是数倍量级。
//
// 本测试把前端 estCost 与后端 harness._cost 的口径逐例对照，
// 保证两边算法一致（前端显示的 ¥ 必须和后端成本熔断用的 ¥ 同源同口径）。
//
// 运行：node tests/_test_estcost_cache.js

const fs = require('fs');
const path = require('path');

const ROOT = path.dirname(__dirname);
const src = fs.readFileSync(path.join(ROOT, 'static', 'js', 'app.core.js'), 'utf8');
const m = src.match(/function estCost\([\s\S]*?\n\}/);
if (!m) {
  console.log('[FAIL] 在 app.core.js 里找不到 estCost 定义');
  process.exit(1);
}
// eslint-disable-next-line no-eval
const estCost = eval(m[0] + '\nestCost;');

function pad(s, n) { s = String(s); while (s.length < n) s += ' '; return s; }

// 期望值按后端 harness._cost 的公式手算，不调用前端逻辑（避免"自己验自己"）
function expected(t, p) {
  const unit = p.unit || 1000000;
  const inT = Number(t.prompt_tokens) || 0;
  const outT = Number(t.completion_tokens) || 0;
  const hit = Math.min(Math.max(Number(t.cache_hit_tokens) || 0, 0), Math.max(inT, 0));
  const miss = inT - hit;
  const cp = (p.cache_input === null || p.cache_input === undefined) ? (p.input || 0) : p.cache_input;
  return (miss * (p.input || 0) + hit * cp + outT * (p.output || 0)) / unit;
}

const DS = { input: 1.5, output: 4.5, cache_input: 0.02, unit: 1000000 };
const CL = { input: 3, output: 15, cache_input: 0.3, unit: 1000000 };
const NO_CACHE = { input: 2.8, output: 8.4, unit: 1000000 };

const cases = [
  ['全未命中=全价', { prompt_tokens: 1000000, completion_tokens: 100000, cache_hit_tokens: 0 }, DS],
  ['deepseek 99%命中', { prompt_tokens: 1000000, completion_tokens: 100000, cache_hit_tokens: 990000 }, DS],
  ['claude 90%命中', { prompt_tokens: 1000000, completion_tokens: 100000, cache_hit_tokens: 900000 }, CL],
  ['无cache_input回退全价', { prompt_tokens: 1000000, completion_tokens: 100000, cache_hit_tokens: 900000 }, NO_CACHE],
  ['命中>总量被夹住', { prompt_tokens: 1000, completion_tokens: 0, cache_hit_tokens: 99999 }, DS],
  ['命中为负被夹成0', { prompt_tokens: 1000, completion_tokens: 0, cache_hit_tokens: -50 }, DS],
  ['旧数据无该字段', { prompt_tokens: 1000000, completion_tokens: 100000 }, DS],
  ['纯输出无输入', { prompt_tokens: 0, completion_tokens: 100000, cache_hit_tokens: 0 }, DS],
  ['全命中只剩输出价', { prompt_tokens: 1000000, completion_tokens: 0, cache_hit_tokens: 1000000 }, DS],
];

let pass = 0, fail = 0;
console.log('=== estCost 缓存分档计价（对照后端 harness._cost 口径）===');
for (const item of cases) {
  const n = item[0], t = item[1], p = item[2];
  const got = estCost(t, p);
  const exp = expected(t, p);
  const ok = Math.abs(got - exp) < 1e-9;
  ok ? pass++ : fail++;
  console.log((ok ? '  PASS  ' : '  FAIL  ') + pad(n, 24) + ' got=' + got.toFixed(6) + ' exp=' + exp.toFixed(6));
}

// 关键回归：命中确实必须比不命中便宜（防止哪天有人又把 hit 丢了）
console.log('');
console.log('=== 语义断言：缓存命中必须降价 ===');
const tHit = { prompt_tokens: 1000000, completion_tokens: 0, cache_hit_tokens: 900000 };
const tMiss = { prompt_tokens: 1000000, completion_tokens: 0, cache_hit_tokens: 0 };
const cHit = estCost(tHit, DS), cMiss = estCost(tMiss, DS);
const cheaper = cHit < cMiss * 0.5;
cheaper ? pass++ : fail++;
console.log((cheaper ? '  PASS  ' : '  FAIL  ') + '90% 命中的成本显著低于全价  ' +
            cHit.toFixed(4) + ' vs ' + cMiss.toFixed(4));
const fullPrice = Math.abs(cMiss - 1.5) < 1e-9;
fullPrice ? pass++ : fail++;
console.log((fullPrice ? '  PASS  ' : '  FAIL  ') + '全未命中 = 全价（1.5/百万）');

console.log('');
console.log('汇总: ' + pass + ' 通过, ' + fail + ' 失败');
process.exit(fail ? 1 : 0);

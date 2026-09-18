// 用真实 config.json + 真实 app.js 的倍率函数，在一个最小 DOM 里跑 fillModelSelect 与
// renderModelList 的核心逻辑，验证「界面真的会显示倍率」。
// 不走 headless 打真页面：真页面有 EventSource 长连接，--dump-dom 永远等不到 load。
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { JSDOM } = require('jsdom');

const ROOT = path.join(__dirname, '..');
const { getAppSource } = require('./_appsrc.js');
const src = getAppSource();
const cfg = JSON.parse(fs.readFileSync(path.join(ROOT, 'config.json'), 'utf8').replace(/^\uFEFF/, ''));

// 抠出倍率纯函数 + fillModelSelect
const s1 = src.indexOf('const USD_CNY_RATE');
const s2 = src.indexOf('function handleUsage(ev)');
const s3 = src.indexOf('function fillModelSelect');
let s4 = src.indexOf('function modelLabel(id)');
if (s1 < 0 || s2 < 0 || s3 < 0 || s4 < 0) { console.log('FAIL 找不到函数区间'); process.exit(1); }
const rateBlock = src.slice(s1, s2);
const fillBlock = src.slice(s3, s4);

const dom = new JSDOM('<!doctype html><body><select id="modelSelect"></select><div id="modelHint"></div></body>');
const sandbox = {
  document: dom.window.document,
  window: dom.window,
  curSymbol: (c) => (c === 'CNY' ? '\u00a5' : (c === 'USD' ? '$' : (c || ''))),
  state: { modelLabels: {}, modelRates: {} },
  el: {
    modelSelect: dom.window.document.getElementById('modelSelect'),
    modelHint: dom.window.document.getElementById('modelHint'),
  },
  updateModelHint: () => {},
  updateModelInfoChip: () => {},
  module: {}, exports: {},
};
vm.runInContext(
  rateBlock + '\n' + fillBlock +
  '\nmodule.exports={fillModelSelect,modelRateBase,modelRateLabel,modelRateFull,blendedPriceUsd};',
  vm.createContext(sandbox)
);
const M = sandbox.module.exports;

let pass = 0, fail = 0;
function ck(n, c, x) { if (c) { pass++; console.log('PASS ' + n); } else { fail++; console.log('FAIL ' + n + (x ? '  ' + x : '')); } }

// 真正调用 fillModelSelect —— 和页面走同一条代码路径
M.fillModelSelect(cfg.models, cfg.active_model_id, cfg.model_rate_base_id);

const opts = Array.from(sandbox.el.modelSelect.options);
console.log('\n--- fillModelSelect 实际写进下拉的文字 ---');
opts.forEach(o => console.log('  ' + o.textContent));
console.log('');

ck('下拉项数 = 模型数 ' + cfg.models.length, opts.length === cfg.models.length, 'got ' + opts.length);
ck('有 DeepSeek V4.1-Flash', opts.some(o => /V4\.1-Flash/.test(o.textContent)));
ck('有 DeepSeek V4-Pro', opts.some(o => /V4-Pro/.test(o.textContent)));
ck('Flash 标 ×1.00', opts.some(o => /V4\.1-Flash/.test(o.textContent) && /\u00d71\.00/.test(o.textContent)));
ck('Pro 标出倍率且非 1.00', opts.some(o => /V4-Pro/.test(o.textContent) && /\u00d73\.\d\d/.test(o.textContent)),
  (opts.find(o => /V4-Pro/.test(o.textContent)) || {}).textContent);
ck('Claude 标 ×22.xx', opts.some(o => /Claude/.test(o.textContent) && /\u00d72[0-9]\./.test(o.textContent)),
  (opts.find(o => /Claude/.test(o.textContent)) || {}).textContent);
ck('免费模型显示「免费」', opts.some(o => /GLM-4\.5-Flash/.test(o.textContent) && /\u514d\u8d39/.test(o.textContent)),
  (opts.find(o => /GLM-4\.5-Flash/.test(o.textContent)) || {}).textContent);
// Goq/Gemini 这些「有免费额度但超额收费」的档，必须显示真实倍率而不是「免费」
ck('Groq GPT-OSS-20B 显示真实倍率（不是「免费」）',
  opts.some(o => /GPT-OSS-20B/.test(o.textContent) && /\u00d7/.test(o.textContent) && !/\u514d\u8d39/.test(o.textContent)),
  (opts.find(o => /GPT-OSS-20B/.test(o.textContent)) || {}).textContent);
ck('Groq Qwen3.8-27B 显示真实倍率（曾误标免费）',
  opts.some(o => /Qwen3\.8-27B/.test(o.textContent) && /\u00d7/.test(o.textContent) && !/\u514d\u8d39/.test(o.textContent)),
  (opts.find(o => /Qwen3\.8-27B/.test(o.textContent)) || {}).textContent);
ck('所有带倍率的项都含单价 $', opts.filter(o => /\u00d7/.test(o.textContent)).every(o => /\$/.test(o.textContent)));
ck('带 ●(已配 key) 后缀仍保留', opts.some(o => /●/.test(o.textContent)));

// data-label 供命令面板搜索用：应是干净名字（不含 ×）
const dl = opts.map(o => o.getAttribute('data-label'));
ck('每个 option 都有 data-label', dl.every(x => x && x.length), JSON.stringify(dl));
ck('data-label 不含倍率后缀（搜索不被 ×N 干扰）', dl.every(x => x && !/\u00d7/.test(x) && !/\$/.test(x)), JSON.stringify(dl));

// data-label 也不该带「(免费)」这种营销后缀 —— 免费额度≠免费，写在名字里会误导
ck('data-label 不含「免费」字样', dl.every(x => x && !/\u514d\u8d39/.test(x)),
  JSON.stringify(dl.filter(x => /\u514d\u8d39/.test(x))));

// 回归锁：label 本身不得带价格。
// 曾经的真 bug —— 配置里把 label 写成「智谱 GLM-4.5-Air ($0.20/$1.10)」，
// 结果下拉里显示成「… ($0.20/$1.10)  ×1.62 · $0.20/$1.10」，价格重复两遍；
// 而且命令面板搜索时输入 "$" 会命中这档，纯粹是噪音。
// 价格由 pricing 字段自动算，label 只放名字。
const rawLabels = cfg.models.map(m => m.label || '');
ck('配置 label 不含价格符号 $（价格由 pricing 自动算）',
  rawLabels.every(x => !/\$/.test(x)),
  JSON.stringify(rawLabels.filter(x => /\$/.test(x))));

// title 悬停说明
const withTitle = opts.filter(o => o.getAttribute('title'));
ck('有 title 悬停说明', withTitle.length > 0);
ck('title 含单价与折算说明', withTitle.some(o => /每百万 token/.test(o.getAttribute('title'))),
  (withTitle[0] || {}).getAttribute ? withTitle[0].getAttribute('title') : '');

// state 里存了倍率供 modelHint / 命令面板复用
ck('state.modelRates 已填充', Object.keys(sandbox.state.modelRates).length === cfg.models.length,
  JSON.stringify(Object.keys(sandbox.state.modelRates)));
ck('state.modelRates 值与下拉一致',
  sandbox.state.modelRates['deepseek-pro'] && /\u00d73\.77/.test(sandbox.state.modelRates['deepseek-pro']),
  sandbox.state.modelRates['deepseek-pro']);

// 空/异常输入不能崩
try {
  M.fillModelSelect([], null, 'deepseek');
  M.fillModelSelect(null, null, null);
  M.fillModelSelect([{ id: 'x', label: 'X', model: 'x' }], 'x', 'deepseek');  // 无 pricing
  ck('空列表 / 无 pricing 模型不抛错', true);
} catch (e) {
  ck('空列表 / 无 pricing 模型不抛错', false, e.message);
}

console.log('\n汇总: ' + pass + ' 通过, ' + fail + ' 失败');
process.exit(fail ? 1 : 0);

// 用真实 config.json + 真实前端的倍率函数，在一个最小 DOM 里跑 fillModelSelect，
// 验证「下拉列表保持精简，倍率/单价走旁边的信息条与详情卡」这一设计契约。
//
// 不走 headless 打真页面：真页面有 EventSource 长连接，--dump-dom 永远等不到 load。
//
// ⚠️ 2026-09-18 重写说明：
//   旧版断言"下拉里带 ×倍数 · ¥单价 + title 悬停"，那是**已被弃用的旧设计**——
//   后来为了让下拉干净，倍率/价格整体挪到了 modelInfoChip（信息条）和
//   modelDetailPopover（详情卡），下拉只剩「名字 + ●/○ + 免费 + ⚠️」。旧断言
//   因此长期红着（8 项失败），属于失效断言而非真 bug。本版按现设计重写，
//   并保留"不用旧设计"的反向用例，防止谁把噪音又加回下拉里。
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
  state: { modelLabels: {}, modelRates: {}, modelBlocked: {} },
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
ck('免费模型显示「免费」', opts.some(o => /GLM-4\.5-Flash/.test(o.textContent) && /\u514d\u8d39/.test(o.textContent)),
  (opts.find(o => /GLM-4\.5-Flash/.test(o.textContent)) || {}).textContent);
ck('带 ●(已配 key) 后缀仍保留', opts.some(o => /●/.test(o.textContent)));

// ── 设计契约：下拉保持精简（旧设计已弃用）──
// 下拉里放 ×倍数 / 单价 / title 悬停，会让 19 行的列表变成一堵数字墙，
// 而用户此刻只想知道"选哪个"。倍率与价格改由 modelInfoChip / 详情卡承担。
ck('下拉不再内联倍率 ×N（已挪到信息条/详情卡）',
  opts.every(o => !/\u00d7/.test(o.textContent)),
  JSON.stringify(opts.filter(o => /\u00d7/.test(o.textContent)).map(o => o.textContent)));
ck('下拉不再内联价格 $（已挪到信息条/详情卡）',
  opts.every(o => !/\$/.test(o.textContent) && !/\u00a5/.test(o.textContent)),
  JSON.stringify(opts.filter(o => /\$|\u00a5/.test(o.textContent)).map(o => o.textContent)));
ck('下拉不再写 title 悬停（同理由详情卡承担）', opts.every(o => !o.getAttribute('title')));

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

// state 里存了倍率供 modelHint / 命令面板 / 详情卡复用 —— 下拉不显示，但必须算出来
ck('state.modelRates 已填充', Object.keys(sandbox.state.modelRates).length === cfg.models.length,
  JSON.stringify(Object.keys(sandbox.state.modelRates)));
ck('state.modelRates 值与倍率函数一致（deepseek-pro 是 ×N · <币种>单价 格式）',
  !!sandbox.state.modelRates['deepseek-pro']
  && /\u00d7[\d.]+ · [\$\u00a5]/.test(sandbox.state.modelRates['deepseek-pro']),
  sandbox.state.modelRates['deepseek-pro']);
// 倍率函数本身仍必须正确 —— 信息条/详情卡靠它
const _base = M.modelRateBase(cfg.models, cfg.model_rate_base_id);
const _flash = cfg.models.find(m => m.id === 'deepseek');
const _pro = cfg.models.find(m => m.id === 'deepseek-pro');
ck('倍率基准档标 ×1.00',
  /\u00d71\.00/.test(M.modelRateLabel(_flash, _base)), M.modelRateLabel(_flash, _base));
// 币种随配置走（本 config 用 ¥），所以断言币种无关：只要求"×倍数 · 单价/单价"
ck('Pro 档倍率 > 1 且带单价',
  /\u00d7[\d.]+ · [\$\u00a5][\d.]+ ?\/ ?[\$\u00a5][\d.]+/.test(M.modelRateLabel(_pro, _base)),
  M.modelRateLabel(_pro, _base));
ck('modelRateFull 含折算口径说明',
  /每百万 token/.test(M.modelRateFull(_pro, _base)), M.modelRateFull(_pro, _base));
ck('免费档 modelRateLabel 返回「免费」', M.modelRateLabel(
  cfg.models.find(m => m.id === 'glm4.5-flash') || { pricing: { input: 0, output: 0, currency: 'USD', unit: 1000000 } }, _base) === '\u514d\u8d39');
// 免费额度≠免费：Groq 这类超额收费的档绝不能标「免费」
const _groq20 = cfg.models.find(m => /GPT-OSS-20B/i.test(m.label || ''));
if (_groq20) {
  ck('Groq GPT-OSS-20B 不算免费档（免费额度≠免费）',
    M.modelRateLabel(_groq20, _base) !== '\u514d\u8d39', M.modelRateLabel(_groq20, _base));
}

// ── thinking 档警示必须显示，但**绝不**替用户改选择 ──
const _marked = JSON.parse(JSON.stringify(cfg.models));
_marked.forEach(m => { if (m.id === 'deepseek') m.reasoning_blocked = true; });
M.fillModelSelect(_marked, 'deepseek', cfg.model_rate_base_id);
const _opts2 = Array.from(sandbox.el.modelSelect.options);
ck('reasoning_blocked 档位在下拉里带 ⚠️ 警示',
  _opts2.some(o => o.value === 'deepseek' && /\u26a0\ufe0f/.test(o.textContent)),
  (_opts2.find(o => o.value === 'deepseek') || {}).textContent);
ck('state.modelBlocked 记录了该档',
  sandbox.state.modelBlocked['deepseek'] === true);
ck('★ 前端不改用户的选择（active 仍是 deepseek，未被自动换成别的档）',
  sandbox.el.modelSelect.value === 'deepseek', sandbox.el.modelSelect.value);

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

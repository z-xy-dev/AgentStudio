// 用 jsdom + vm 把 app.js 里的倍率纯函数抠出来单测
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { JSDOM } = require('jsdom');

const ROOT = path.join(__dirname, '..');
const APP = path.join(ROOT, 'static', 'js', 'app.js');
const src = fs.readFileSync(APP, 'utf8');

// 语法闸门：整份 app.js 必须能被解析（改坏了这里先红）
try {
  new vm.Script(src, { filename: 'app.js' });
} catch (e) {
  console.log('FAIL app.js 语法错误: ' + e.message);
  process.exit(1);
}
console.log('PASS app.js 语法可解析');

const startI = src.indexOf('const USD_CNY_RATE');
const endI = src.indexOf('function handleUsage(ev)');
if (startI < 0 || endI < 0 || endI < startI) {
  console.log('FAIL 找不到倍率函数区间');
  process.exit(1);
}
const block = src.slice(startI, endI);
const dom = new JSDOM('<!doctype html><body></body>');
const sandbox = {
  document: dom.window.document,
  curSymbol: (c) => (c === 'CNY' ? '\u00a5' : (c === 'USD' ? '$' : (c || ''))),
  module: {}, exports: {},
};
vm.runInContext(block + '\nmodule.exports={blendedPriceUsd,modelRateBase,modelRateLabel,modelRateFull};', vm.createContext(sandbox));
const M = sandbox.module.exports;

let pass = 0, fail = 0;
function ck(name, cond, extra) {
  if (cond) { pass++; console.log('PASS ' + name); }
  else { fail++; console.log('FAIL ' + name + (extra ? '  ' + extra : '')); }
}

const cfg = JSON.parse(fs.readFileSync(path.join(ROOT, 'config.json'), 'utf8').replace(/^\uFEFF/, ''));
const models = cfg.models;
const base = M.modelRateBase(models, cfg.model_rate_base_id);

console.log('\n--- 各模型实际算出来的倍率（基准 = ' + (cfg.model_rate_base_id || 'auto') + '）---');
models.forEach(m => {
  console.log('  ' + (m.label || m.id).padEnd(26) + ' ' + M.modelRateLabel(m, base));
});
console.log('');

// 1) 币种一致性：本轮把所有单价统一成 USD。若又混入 CNY，倍率会失真
const mixed = models.filter(m => m.pricing && m.pricing.input && String(m.pricing.currency).toUpperCase() !== 'USD');
ck('所有非免费模型的单价币种已统一为 USD（混币种会让倍率失真）', mixed.length === 0,
  '仍混有: ' + mixed.map(m => m.id + '=' + m.pricing.currency).join(','));

// 2) 基准必须等于配置指定档的价格
const ds = models.find(m => m.id === 'deepseek');
const pDs = M.blendedPriceUsd(ds.pricing);           // 0.15*0.75 + 0.60*0.25 = 0.2625
ck('DeepSeek Flash 混合价 = $0.2625/M', Math.abs(pDs - (0.15 * 0.75 + 0.60 * 0.25)) < 1e-9, 'got ' + pDs);
ck('基准 = 配置指定的 deepseek（倍率恰好 1.00x）', Math.abs(base - pDs) < 1e-12, 'base=' + base + ' pDs=' + pDs);
ck('deepseek 显示 ×1.00', M.modelRateLabel(ds, base).startsWith('\u00d71.00'), M.modelRateLabel(ds, base));

// 3) 免费模型不能当分母、显示「免费」
const freeM = models.find(m => m.pricing && m.pricing.input === 0 && m.pricing.output === 0);
ck('存在免费模型 glm-4.5-flash', !!freeM);
ck('基准为正（免费模型被排除在分母外）', base > 0, 'base=' + base);
ck('免费模型显示「免费」', freeM && M.modelRateLabel(freeM, base) === '\u514d\u8d39',
  freeM && M.modelRateLabel(freeM, base));

// 4) Pro 倍率 ≈ 3.77x（0.66*0.75 + 1.98*0.25 = 0.99 ÷ 0.2625）
const pro = models.find(m => m.id === 'deepseek-pro');
ck('新增的 deepseek-pro 在列表里', !!pro);
if (pro) {
  const r = M.blendedPriceUsd(pro.pricing) / pDs;
  ck('Pro/Flash 倍率 ≈ 3.77x', r > 3.6 && r < 3.95, 'got ' + r.toFixed(3));
}

// 5) Kimi 修正后必须显著贵于 Flash（原来 ¥1.2/¥4.8 被算成只贵 1.2 倍，是错的）
const kimi = models.find(m => m.id === 'kimi');
if (kimi) {
  const rKimi = M.blendedPriceUsd(kimi.pricing) / pDs;
  ck('Kimi 倍率 > 2x（回归：原配置单价偏低 5 倍以上，会误导用户以为它很便宜）',
    rKimi > 2, 'got ' + rKimi.toFixed(2));
}

// 6) 无 pricing / 空列表不能崩，倍率串不能出现 NaN
ck('pricing 缺失返回空串不抛错', M.modelRateLabel({ id: 'x' }, base) === '');
ck('空模型列表时倍率为 null 不抛错', M.modelRateBase([], 'deepseek') === null);
ck('基准 id 不存在时回退到最便宜档（不返回 null）',
  M.modelRateBase(models, 'no-such-model') > 0, 'got ' + M.modelRateBase(models, 'no-such-model'));
ck('基准为 auto 时取最便宜档', M.modelRateBase(models, 'auto') > 0);
models.forEach(m => {
  const lbl = M.modelRateLabel(m, base);
  ck('倍率串无 NaN/Infinity/undefined: ' + m.id, !/NaN|Infinity|undefined/.test(lbl), lbl);
});

// 7) 工具提示文案含单价与折算说明
if (pro) {
  const full = M.modelRateFull(pro, base);
  ck('modelRateFull 含「倍」与「每百万 token」', /倍/.test(full) && /每百万 token/.test(full), full);
}

console.log('\n汇总: ' + pass + ' 通过, ' + fail + ' 失败');
process.exit(fail ? 1 : 0);

'use strict';
// 前端在 2026-09-18 拆成 11 个按依赖顺序加载的 classic script 模块。
// 回归测试里"抽真实函数源码"的逻辑应读这 11 个模块的拼接体（与浏览器等价），
// 而不是已不存在的单一 app.js。
const fs = require('fs');
const path = require('path');
const MODULES = [
  'app.core.js', 'app.usage.js', 'app.editor.js', 'app.diff.js', 'app.filetree.js',
  'app.render.js', 'app.events.js', 'app.plan.js', 'app.conv.js', 'app.ui.js',
  'app.bootstrap.js',
];
function getAppSource() {
  const base = path.join(__dirname, '..', 'static', 'js');
  return MODULES.map(m => fs.readFileSync(path.join(base, m), 'utf8')).join('\n;\n');
}
module.exports = { getAppSource, MODULES };

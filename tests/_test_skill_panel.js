/* 技能面板渲染回归测试 —— 直接跑 panels.js 里的**真实** renderSkillsList。
 *
 * 为什么要有这个测试：
 *   技能现在有三个来源（内置 / 用户级 / 项目级）。只有「项目级」能在本项目的
 *   界面里编辑删除；内置和用户级动的是别人的文件，必须隐藏编辑/删除按钮，
 *   否则用户一点就报错。这个行为靠肉眼看不牢，必须用真代码验。
 *
 * 跑法（_run_all_tests.py 会自动带上 NODE_PATH）：
 *   node _test_skill_panel.js
 */
const fs = require('fs');
const path = require('path');

const PANELS = path.join(__dirname, '..', 'static', 'js', 'panels.js');
const src = fs.readFileSync(PANELS, 'utf8');

/** 从源码里按花括号配对抠出一个函数的完整文本（跳过字符串与注释）。 */
function extractFunction(source, name) {
  const sig = 'function ' + name + '(';
  const start = source.indexOf(sig);
  if (start < 0) throw new Error('找不到函数 ' + name);

  let i = source.indexOf('{', start + sig.length - 1);
  if (i < 0) throw new Error(name + ' 没有函数体');

  let depth = 0;
  let inS = null;         // 当前字符串引号
  let inLine = false;     // 行注释
  let inBlock = false;    // 块注释
  for (let p = i; p < source.length; p++) {
    const c = source[p];
    const nxt = source[p + 1];

    if (inLine) { if (c === '\n') inLine = false; continue; }
    if (inBlock) { if (c === '*' && nxt === '/') { inBlock = false; p++; } continue; }
    if (inS) {
      if (c === '\\') { p++; continue; }
      if (c === inS) inS = null;
      continue;
    }
    if (c === '/' && nxt === '/') { inLine = true; p++; continue; }
    if (c === '/' && nxt === '*') { inBlock = true; p++; continue; }
    if (c === '"' || c === "'" || c === '`') { inS = c; continue; }

    if (c === '{') depth++;
    else if (c === '}') {
      depth--;
      if (depth === 0) return source.slice(start, p + 1);
    }
  }
  throw new Error(name + ' 的花括号没有配平');
}

// ── 测试脚手架 ─────────────────────────────────────────────
let pass = 0, fail = 0;
const failures = [];
function check(name, cond, detail) {
  if (cond) { pass++; console.log('  [ok] ' + name); }
  else { fail++; failures.push(name); console.log('  [FAIL] ' + name + (detail ? '   ' + detail : '')); }
}

const fnSrc = extractFunction(src, 'renderSkillsList');

let captured = null;
const $ = function () { return { set innerHTML(v) { captured = v; }, get innerHTML() { return captured; } }; };
const $$ = function () { return []; };
function escapeHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

const renderSkillsList = new Function('$', '$$', 'escapeHtml',
  fnSrc + '\n return renderSkillsList;')($, $$, escapeHtml);

function render(skills) {
  captured = null;
  renderSkillsList(skills);
  return captured || '';
}

// ── --html：把**真实内置技能**渲染成 HTML，供 headless Chrome 量盒模型 ──
// 用真实 SKILL.md 的 frontmatter，避免"量的是我手抄的假数据"。
if (process.argv[2] === '--html') {
  const skillMd = path.join(__dirname, '..', 'builtin_skills', 'disk-space-doctor', 'SKILL.md');
  const raw = fs.readFileSync(skillMd, 'utf8');
  const fm = raw.slice(3, raw.indexOf('---', 3));
  let desc = '', name = 'disk-space-doctor', trigs = [];
  fm.split('\n').forEach(function (line) {
    const ci = line.indexOf(':');
    if (ci < 0) return;
    const k = line.slice(0, ci).trim().toLowerCase();
    const v = line.slice(ci + 1).trim();
    if (k === 'name') name = v;
    if (k === 'description') desc = v;
    if (k === 'triggers') trigs = v.split(',').map(t => t.trim()).filter(Boolean).slice(0, 4);
  });
  process.stdout.write(render([{ id: 'disk-space-doctor', name: name, source: 'builtin',
                                 description: desc, triggers: trigs }]));
  process.exit(0);
}

const BUILTIN = { id: 'disk-space-doctor', name: 'disk-space-doctor', source: 'builtin',
                  description: '给 C 盘做空间体检', triggers: ['c盘满了', '磁盘空间'] };
const USER_SK = { id: 'my-tool', name: 'my-tool', source: 'user',
                  description: '用户自己的工具', triggers: [] };
const PROJ_SK = { id: 'proj-rule', name: 'proj-rule', source: 'project',
                  description: '项目专属规则', triggers: [] };

console.log('='.repeat(66));
console.log('技能面板：来源徽章与按钮可见性');
console.log('='.repeat(66));

// 内置技能
let html = render([BUILTIN]);
check('内置技能渲染出名称', html.indexOf('disk-space-doctor') >= 0);
check('内置技能显示「内置」徽章', html.indexOf('>内置<') >= 0 && html.indexOf('skill-source-builtin') >= 0);
check('内置技能**不出现**编辑按钮', html.indexOf('btn-skill-edit') < 0);
check('内置技能**不出现**删除按钮', html.indexOf('btn-skill-delete') < 0);
check('内置技能给出为什么不能编辑的说明', html.indexOf('随产品提供') >= 0);
check('内置技能仍显示触发词', html.indexOf('c盘满了') >= 0);

// 项目技能 —— 必须保留增删改
html = render([PROJ_SK]);
check('项目技能显示「项目」徽章', html.indexOf('>项目<') >= 0 && html.indexOf('skill-source-project') >= 0);
check('项目技能保留编辑按钮', html.indexOf('btn-skill-edit') >= 0);
check('项目技能保留删除按钮', html.indexOf('btn-skill-delete') >= 0);
check('项目技能不出现只读说明', html.indexOf('skill-readonly') < 0);

// 用户级技能
html = render([USER_SK]);
check('用户级技能显示「用户」徽章', html.indexOf('>用户<') >= 0 && html.indexOf('skill-source-user') >= 0);
check('用户级技能不出现编辑/删除按钮',
  html.indexOf('btn-skill-edit') < 0 && html.indexOf('btn-skill-delete') < 0);

// 缺 source 字段的老技能必须按「项目」处理，不能把编辑按钮弄丢
html = render([{ id: 'legacy', name: 'legacy', description: '旧技能', triggers: [] }]);
check('缺 source 时按项目技能处理（保留编辑按钮）',
  html.indexOf('btn-skill-edit') >= 0 && html.indexOf('>项目<') >= 0);

// 空列表
html = render([]);
check('空列表给出空状态提示', html.indexOf('暂无技能') >= 0);

// 转义
html = render([{ id: 'x', name: '<img src=x onerror=alert(1)>', source: 'project',
                 description: 'a & b', triggers: [] }]);
check('技能名被 HTML 转义（不注入标签）', html.indexOf('<img src=x') < 0 && html.indexOf('&lt;img') >= 0);
check('描述里的 & 被转义', html.indexOf('a &amp; b') >= 0);

// 长描述：列表里靠 CSS 裁到 3 行，但 title 要带全文，否则用户看不到完整说明
const LONG = '很长的描述'.repeat(40);
html = render([{ id: 'long', name: 'long', source: 'builtin', description: LONG, triggers: [] }]);
check('长描述带 title 属性（悬停可见全文）', html.indexOf('title="' + LONG + '"') >= 0);
check('长描述在 DOM 里仍是全文（裁切交给 CSS，不丢信息）',
  html.indexOf(LONG) >= 0 && html.split(LONG).length - 1 >= 2);

console.log('='.repeat(66));
console.log('结果: ' + pass + ' 通过 / ' + fail + ' 失败');
if (failures.length) { console.log('失败项:'); failures.forEach(f => console.log('   - ' + f)); }
console.log('='.repeat(66));
process.exit(fail ? 1 : 0);

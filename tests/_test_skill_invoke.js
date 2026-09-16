/* 技能「怎么用」说明 & 调用 token 的回归测试。
 *
 * 为什么要有这个测试：
 *   功能能跑 ≠ 用户知道怎么用。所以有两件必须钉住的事：
 *     1) 技能面板顶部有常驻的用法说明（自然语言自动匹配 / $id 显式调用）；
 *     2) 每张卡片给出显式调用的 token（$<id>），点一下能填进聊天输入框。
 *   第 2 条是真实交互（往 #input 插文本），必须用真 DOM 验，不能只看字符串。
 *
 * 跑法（_run_all_tests.py 会自动带上 NODE_PATH）：
 *   node _test_skill_invoke.js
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
  let depth = 0, inS = null, inLine = false, inBlock = false;
  for (let p = i; p < source.length; p++) {
    const c = source[p], nxt = source[p + 1];
    if (inLine) { if (c === '\n') inLine = false; continue; }
    if (inBlock) { if (c === '*' && nxt === '/') { inBlock = false; p++; } continue; }
    if (inS) { if (c === '\\') { p++; continue; } if (c === inS) inS = null; continue; }
    if (c === '/' && nxt === '/') { inLine = true; p++; continue; }
    if (c === '/' && nxt === '*') { inBlock = true; p++; continue; }
    if (c === '"' || c === "'" || c === '`') { inS = c; continue; }
    if (c === '{') depth++;
    else if (c === '}') { depth--; if (depth === 0) return source.slice(start, p + 1); }
  }
  throw new Error(name + ' 的花括号没有配平');
}

let pass = 0, fail = 0;
const failures = [];
function check(name, cond, detail) {
  if (cond) { pass++; console.log('  [ok] ' + name); }
  else { fail++; failures.push(name); console.log('  [FAIL] ' + name + (detail ? '   ' + detail : '')); }
}

const JSDOM = require('jsdom').JSDOM;
const dom = new JSDOM(
  '<!doctype html><html><body>' +
  '<div id="skillsTabView" class="file-tab-panel"><div id="skillsList"></div></div>' +
  '<textarea id="input"></textarea>' +
  '</body></html>'
);
const document = dom.window.document;

const fnSrc = extractFunction(src, 'renderSkillsList');

// flashChip / copyText 在真实文件里是模块级函数，这里注入桩以便断言"走了哪条路"
const flashed = [];
const copied = [];
function flashChip(chip, msg) { flashed.push(msg); }
function copyText(text, chip) { copied.push(text); }

function escapeHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
const $ = function (sel) { return document.querySelector(sel); };
const $$ = function (sel) { return Array.prototype.slice.call(document.querySelectorAll(sel)); };

const renderSkillsList = new Function(
  '$', '$$', 'escapeHtml', 'flashChip', 'copyText', 'Event',
  fnSrc + '\n return renderSkillsList;'
)($, $$, escapeHtml, flashChip, copyText, dom.window.Event);

const SKILL = { id: 'disk-space-doctor', name: '磁盘空间体检', source: 'builtin',
                description: '给 C 盘做空间体检', triggers: ['c盘满了', '磁盘空间'] };

function renderAndGetChip() {
  renderSkillsList([SKILL]);
  return document.querySelector('.skill-invoke-chip');
}

console.log('='.repeat(66));
console.log('A. 卡片上的「调用 token」');
console.log('='.repeat(66));
let chip = renderAndGetChip();
check('卡片渲染出调用 token', !!chip);
check('token 文本 = $disk-space-doctor', chip && chip.textContent === '$disk-space-doctor',
  chip && chip.textContent);
check('token 带 data-invoke（代码里拿得到 id）',
  chip && chip.getAttribute('data-invoke') === 'disk-space-doctor');
check('token 有悬停提示', chip && /填入输入框/.test(chip.getAttribute('title') || ''));
check('token 在触发词之前（先看到"怎么调"，再看"说什么词"）',
  document.querySelector('.skill-item-invoke') && document.querySelector('.skill-item-triggers') &&
  (document.querySelector('.skill-item-invoke').compareDocumentPosition(
     document.querySelector('.skill-item-triggers')) & 4) !== 0);

console.log('='.repeat(66));
console.log('B. 点 token 填进输入框（真交互）');
console.log('='.repeat(66));
const input = document.getElementById('input');

// B1. 空输入框 → 直接填入
input.value = '';
chip = renderAndGetChip();
chip.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true }));
check('点一下把 token 填进输入框', input.value === '$disk-space-doctor ', JSON.stringify(input.value));
check('填完给了反馈', flashed.indexOf('已填入 ✓') >= 0);
check('没有误走复制分支', copied.length === 0);

// B2. 有内容 + 光标在中间 → 插在光标处
input.value = 'AB';
input.setSelectionRange(1, 1);
chip = renderAndGetChip();
chip.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true }));
check('插在光标处而不是覆盖原内容', input.value === 'A$disk-space-doctor B', JSON.stringify(input.value));

// B3. 输入框不存在 → 退回复制，不能什么都不做
const removed = input.parentNode.removeChild(input);
chip = renderAndGetChip();
chip.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true }));
check('找不到输入框时退回复制', copied.indexOf('$disk-space-doctor ') >= 0, JSON.stringify(copied));
document.body.appendChild(removed);

console.log('='.repeat(66));
console.log('C. 面板顶部的用法说明（index.html）');
console.log('='.repeat(66));
const page = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
check('存在用法说明块 .skills-help', page.indexOf('class="skills-help"') >= 0);
check('说明块在技能列表上方（不滚到最底下才看见）',
  page.indexOf('class="skills-help"') >= 0 &&
  page.indexOf('class="skills-help"') < page.indexOf('id="skillsList"'));
check('说明了「直接说需求，AI 自己挑」', page.indexOf('AI 会自己挑技能') >= 0);
check('说明里举了自然语言例子（清理 C 盘）', page.indexOf('帮我清理一下 C 盘') >= 0);
check('说明了「$ + id 显式调用」', page.indexOf('加 id') >= 0);
check('说明里给出了具体 token 例子（$disk-space-doctor）', page.indexOf('$disk-space-doctor') >= 0);
check('说明了技能正文是按需加载的（可解释性，挂在标题提示里）', page.indexOf('按需加载') >= 0);
check('说明块没有多余的脚注行（侧栏窄，高度要克制）', page.indexOf('skills-help-foot') < 0);

console.log('='.repeat(66));
console.log('结果: ' + pass + ' 通过 / ' + fail + ' 失败');
if (failures.length) { console.log('失败项:'); failures.forEach(f => console.log('   - ' + f)); }
console.log('='.repeat(66));
process.exit(fail ? 1 : 0);

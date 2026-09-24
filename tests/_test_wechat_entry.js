/* 手机远程控制（企业微信）入口 & 说明 的回归测试。
 *
 * 为什么要有这个测试：
 *   功能能跑 ≠ 用户知道能用。用户原话："在项目页面说明一下可以连接企业微信啊不然用户怎么知道"。
 *   所以钉住三件事：
 *     1) 界面里有**常驻入口**（顶栏 📱 按钮）——欢迎页在会话有内容时就看不见了，光靠欢迎页不够；
 *     2) 欢迎页「这些可能还没发现」区有一张卡片，写了人话说明（企业微信 / 白名单 / 点开有步骤）；
 *     3) 两个入口点下去真的会打开 /static/wechat_setup.html（真 DOM 真点击，不看字符串了事）。
 *
 * 写断言时的两个坑（实测踩过，别再犯）：
 *   - 图标是标签**内容**，不是属性：`<button ...>📱</button>`。只截开标签的正则抓不到它。
 *   - "手机远程控制"这几个字**先出现在顶栏按钮的 title 里**，`indexOf` 会指向按钮而不是欢迎页卡片；
 *     定位卡片要用完整元素正则的**匹配位置**，别用关键词 indexOf。
 *
 * 跑法（_run_all_tests.py 会自动带上 NODE_PATH）：
 *   node _test_wechat_entry.js
 */
const fs = require('fs');
const path = require('path');
const { JSDOM } = require('jsdom');

const ROOT = path.join(__dirname, '..');
const INDEX = path.join(ROOT, 'index.html');
const { getAppSource } = require('./_appsrc.js');
const SETUP = path.join(ROOT, 'static', 'wechat_setup.html');
const SETUP_URL = '/static/wechat_setup.html';

const html = fs.readFileSync(INDEX, 'utf8');
const appjs = getAppSource();
const BRIDGE = path.join(ROOT, 'agent', 'wechat_bridge.py');
const bridgePy = fs.existsSync(BRIDGE) ? fs.readFileSync(BRIDGE, 'utf8') : '';
const SERVER_PY = path.join(ROOT, 'server.py');
const serverPy = (fs.existsSync(SERVER_PY) ? fs.readFileSync(SERVER_PY, 'utf8') : '') + fs.readdirSync(path.join(ROOT, 'webapp')).filter(f => f.endsWith('.py')).map(f => fs.readFileSync(path.join(ROOT, 'webapp', f), 'utf8')).join('').replace(/@bp.route/g, '@app.route');

let pass = 0, fail = 0;
const failures = [];
function check(name, cond, detail) {
  if (cond) { pass++; console.log('  [ok] ' + name); }
  else { fail++; failures.push(name); console.log('  [FAIL] ' + name + (detail ? '   ' + detail : '')); }
}

/** 抠出某个 el.xxx 绑定语句（从真实源码里取，不手抄一份逻辑）。 */
function extractBindStatement(source, key) {
  const re = new RegExp('if \\(el\\.' + key + '\\)[^;]*;');
  const m = source.match(re);
  return m ? m[0] : null;
}

console.log('='.repeat(66));
console.log('A. 常驻入口：顶栏 📱 按钮（index.html）');
console.log('='.repeat(66));
check('index.html 里有 #btnWechat', html.indexOf('id="btnWechat"') >= 0);
const btnEl = (html.match(/<button[^>]*id="btnWechat"[\s\S]*?<\/button>/) || [''])[0];
const btnAttr = (btnEl.match(/^<button[^>]*>/) || [''])[0];   // 仅开标签：查属性
check('是顶栏图标按钮（class 里有 icon-btn）', /class="[^"]*icon-btn/.test(btnAttr), btnAttr);
check('悬停提示写明是「手机远程控制」', /title="[^"]*手机远程控制/.test(btnAttr), btnAttr);
check('悬停提示写明走「企业微信」（否则用户不知道用什么连）',
  /title="[^"]*企业微信/.test(btnAttr), btnAttr);
check('提示里说明了"在手机上发消息、电脑干活"这层体验',
  /title="[^"]*发消息/.test(btnAttr), btnAttr);
check('按钮文案是图标 📱（顶栏只有图标，不占宽度）', /📱/.test(btnEl), btnEl);
check('按钮没有内联 onclick（事件统一在 app.js 绑，避免两套写法）',
  btnAttr.indexOf('onclick') < 0, btnAttr);

console.log('='.repeat(66));
console.log('B. 按钮真的能打开设置页（真点击）');
console.log('='.repeat(66));
const bindStmt = extractBindStatement(appjs, 'btnWechat');
check('app.js 里有 el.btnWechat 的点击绑定', !!bindStmt, String(bindStmt));
check('绑定里出现 el.btnWechat（不是别的按钮）', /el\.btnWechat\s*\.onclick/.test(bindStmt || ''), String(bindStmt));
check('绑定里指向 ' + SETUP_URL, (bindStmt || '').indexOf(SETUP_URL) >= 0, String(bindStmt));
check('新标签页打开（_blank）', /_blank/.test(bindStmt || ''), String(bindStmt));
check('app.js 的 el 映射里有 btnWechat（少了它绑定会被防御性判空跳过 → 点了没反应）',
  /btnWechat:\s*document\.getElementById\('btnWechat'\)/.test(appjs));

// 真点击：把真实按钮标记挂进 jsdom，执行从 app.js 抠出来的那条绑定，然后点它
const dom = new JSDOM('<!doctype html><html><body>' + btnEl + '</body></html>',
  { runScripts: 'dangerously' });
const opened = [];
const winStub = { open: function (url, target) { opened.push([url, target]); return null; } };
const elStub = { btnWechat: dom.window.document.getElementById('btnWechat') };
// 绑定语句里用的是 window.open，这里把 window 换成桩来观察副作用
new Function('el', 'window', bindStmt)(elStub, winStub);
dom.window.document.getElementById('btnWechat').click();
check('点击后调用了 window.open', opened.length === 1, JSON.stringify(opened));
check('打开的就是设置页 ' + SETUP_URL, opened[0] && opened[0][0] === SETUP_URL, JSON.stringify(opened));
check('在新标签页打开', opened[0] && opened[0][1] === '_blank', JSON.stringify(opened));

// 元素不存在时不能抛错（app.js 的防御性绑定纪律）
let threw = null;
try { new Function('el', 'window', bindStmt)({}, winStub); } catch (e) { threw = e; }
check('顶栏按钮缺失时绑定不抛错（防御性绑定）', threw === null, threw && String(threw));

console.log('='.repeat(66));
console.log('C. 欢迎页「这些可能还没发现」里的说明卡片（index.html）');
console.log('='.repeat(66));
const cardRe = /<div[^>]*class="welcome-feature wf-sm"[^>]*title="[^"]*手机远程控制[^"]*"[\s\S]*?<\/div>/;
const cardMatch = html.match(cardRe);
const cardEl = cardMatch ? cardMatch[0] : '';
const cardAttr = (cardEl.match(/^<div[^>]*>/) || [''])[0];
const moreIdx = html.indexOf('welcome-features-more');
const cardIdx = cardMatch ? cardMatch.index : -1;
const gridEnd = html.indexOf('welcome-hint');
check('欢迎页有「手机远程控制」说明卡片', !!cardMatch);
check('卡片在「还没发现」区网格内（不是主功能格，也不是页面其它地方）',
  moreIdx >= 0 && cardIdx > moreIdx && gridEnd > cardIdx,
  'more=' + moreIdx + ' card=' + cardIdx + ' gridEnd=' + gridEnd);
check('卡片是 wf-sm 小卡片', /wf-sm/.test(cardAttr), cardAttr);
check('卡片提示写明"官方接口 / 零封号风险"（这是用户最关心的顾虑）',
  /官方接口/.test(cardAttr), cardAttr);
check('卡片提示写明"不需要公网 IP"（决定能不能用起来的关键前提）',
  /不需要公网 IP/.test(cardAttr), cardAttr);
check('卡片提示写明白名单机制（否则"发了没反应"会让人困惑）',
  /白名单/.test(cardAttr), cardAttr);
check('卡片提示里给了首次使用的动作（点「连接」）', /连接/.test(cardAttr), cardAttr);
check('卡片自身带 onclick（与其它欢迎页卡片一致）', cardAttr.indexOf('onclick') > 0, cardAttr);
check('卡片文案是「手机远程控制」', /手机远程控制/.test(cardEl), cardEl);

// 真点击卡片：内联 onclick 要在真 DOM 里生效
const cardOpened = [];
const cardDom = new JSDOM('<!doctype html><html><body>' + cardEl + '</body></html>',
  { runScripts: 'dangerously', beforeParse: function (w) {
      w.open = function (url, target) { cardOpened.push([url, target]); };
    } });
cardDom.window.document.querySelector('.welcome-feature').click();
check('点卡片会打开设置页', cardOpened.length === 1, JSON.stringify(cardOpened));
check('卡片打开的就是 ' + SETUP_URL,
  cardOpened[0] && cardOpened[0][0] === SETUP_URL,
  JSON.stringify(cardOpened));

console.log('='.repeat(66));
console.log('D. 目标设置页存在且说清了怎么连');
console.log('='.repeat(66));
check('static/wechat_setup.html 存在', fs.existsSync(SETUP));
const setup = fs.existsSync(SETUP) ? fs.readFileSync(SETUP, 'utf8') : '';
check('设置页写了「企业微信」', setup.indexOf('企业微信') >= 0);
check('设置页写了「智能机器人」', setup.indexOf('智能机器人') >= 0);
check('设置页写了「长连接」（与配置后台一致的选项）', setup.indexOf('长连接') >= 0);
check('设置页写明白名单为空 = 完全封闭', setup.indexOf('白名单为空') >= 0);
check('设置页能填 BotID / Secret', /bot_id|BotID|Bot ID/.test(setup) &&
  /secret/i.test(setup));

console.log('='.repeat(66));
console.log('E. 版本号一致性（改了前端必须两处同升）');
console.log('='.repeat(66));
const verAttr = (html.match(/\/static\/js\/app\.bootstrap\.js\?v=([\w.]+)/) || [])[1];
const appVer = (appjs.match(/APP_VER\s*=\s*'([^']+)'/) || [])[1];
check('index.html 里 app.bootstrap.js 带 ?v=', !!verAttr, String(verAttr));
check('app.js 里有 APP_VER', !!appVer, String(appVer));
check('两处版本号一致（' + appVer + '）', verAttr && appVer && ('v' + verAttr) === appVer,
  verAttr + ' vs ' + appVer);

console.log('='.repeat(66));
console.log('F. 手机侧会话在本机列表里能认出来（via=wechat 标记）');
console.log('='.repeat(66));
check('app.js 渲染时读 via 字段', /c\.via\s*===\s*'wechat'/.test(appjs),
  '未找到 via === wechat 判断');
const badgeBlock = (appjs.match(/if \(c\.via === 'wechat'\) \{[\s\S]*?\n    \}/) || [])[0] || '';
check('via=wechat 时插入来源标', badgeBlock.indexOf('conv-via') >= 0, badgeBlock.slice(0, 120));
check('来源标文案为「手机」', badgeBlock.indexOf("textContent = '手机'") >= 0 ||
  badgeBlock.indexOf('手机') >= 0);
check('来源标有 tooltip 解释', badgeBlock.indexOf('title =') >= 0);
const css = fs.existsSync(path.join(ROOT, 'static/css/app.css'))
  ? fs.readFileSync(path.join(ROOT, 'static/css/app.css'), 'utf8') : '';
check('app.css 定义了 .conv-via 样式', /\.conv-item \.conv-via\s*\{/.test(css));
check('服务端 /api/conversations 带出 via 字段',
  /"via":\s*c\.get\("via"/.test(serverPy), '未在列表接口带出 via');
check('桥接有 save_conv 落盘钩子',
  /save_conv=save_conversation/.test(serverPy) && /self\.save_conv/.test(bridgePy));

console.log('='.repeat(66));
console.log('G. 手机侧跑完自动刷新（不用手动刷页面）');
console.log('='.repeat(66));
check('桥接有 notify_fn 推送钩子',
  /notify_fn/.test(bridgePy), '未找到 notify_fn');
check('桥接跑完会推 background_done 事件',
  /"type":\s*"background_done"/.test(bridgePy), '未推送 background_done');
check('推送事件带 conversation_id',
  /"conversation_id":\s*conv_id/.test(bridgePy), '推送未带会话 id');
check('推送事件标明 via=wechat',
  /"via":\s*"wechat"/.test(bridgePy), '推送未标明来源');
check('服务端把 notify_all 注入桥接',
  /notify_fn=notify_all/.test(serverPy), '未注入 notify_all');
check('服务端有 SSE 通知通道 /api/notifications',
  /\/api\/notifications/.test(serverPy));

// handleBackgroundDone 必须刷新会话列表（关键：这就是"要手动刷新"的根因）
const hbd = (appjs.match(/function handleBackgroundDone\(ev\)\s*\{[\s\S]*?\n\}/) || [])[0] || '';
check('handleBackgroundDone 里调用了 refreshConvList',
  hbd.indexOf('refreshConvList()') >= 0, hbd.slice(0, 200));
check('手机侧通知有专属文案', /📱/.test(hbd));
check('手机侧跑完走 announcePhoneConversation',
  /announcePhoneConversation/.test(hbd), '未处理跨项目场景');
const apc = (appjs.match(/async function announcePhoneConversation\(ev\)\s*\{[\s\S]*?\n\}/) || [])[0] || '';
check('announcePhoneConversation 存在且按 id 取会话',
  apc.length > 0 && /\/api\/conversations\//.test(apc), apc.slice(0, 160));
check('announcePhoneConversation 处理"不属于当前项目"的情况',
  /state\.projectDir !== pd/.test(apc), '未处理跨项目');

// 推送必须先落盘：前端收到通知就去拉会话，落盘晚了会读到旧内容
// 注意：不能用 /def worker\(\):[\s\S]*?threading\.Thread/ 截取 —— worker 内部
// 会自己起心跳线程（threading.Thread），惰性匹配会在心跳那行就截断，
// 把后面的 _persist/_notify 全漏掉（2026-09-16 实测踩到）。
// 改为从 def worker() 一直取到文件下一个顶层 def（列 0 起首的 def）。
const iW = bridgePy.indexOf('def worker():');
const afterW = iW >= 0 ? bridgePy.slice(iW + 1) : '';
const jNextDef = afterW.search(/\ndef /);            // 下一个顶层 def 的位置
const workerBlock = iW >= 0
  ? bridgePy.slice(iW, iW + 1 + (jNextDef >= 0 ? jNextDef : afterW.length))
  : '';
const iSave = workerBlock.indexOf('self._persist(');
const iNotify = workerBlock.indexOf('self._notify(');
check('worker 块能完整截取到（回归：曾因心跳线程导致截断）',
  iSave >= 0 && iNotify >= 0, 'blockLen=' + workerBlock.length +
  ' save@' + iSave + ' notify@' + iNotify);
check('worker 里先落盘再推送', iSave >= 0 && iNotify >= 0 && iSave < iNotify,
  'save@' + iSave + ' notify@' + iNotify);

console.log('='.repeat(66));
console.log('H. 手机侧会话跨项目也能在列表里看到 / 点开（"点了不显示"的根因）');
console.log('='.repeat(66));
// 根因：手机侧会话固定挂在 default_project_dir 名下。用户一在界面里切了项目，
// 按 project_dir 查列表就查不到它 —— 表现为"手机上刚聊完，电脑列表里没有/点了没反应"。
const rcl = (appjs.match(/async function refreshConvList\(\)\s*\{[\s\S]*?\n\}/) || [])[0] || '';
check('refreshConvList 额外查 scope=all', rcl.indexOf('scope=all') >= 0, rcl.slice(0, 200));
check('只并入 via=wechat 的会话（不混入别的项目的普通对话）',
  /c\.via === 'wechat'/.test(rcl), rcl.slice(0, 300));
check('并入前按 id 去重（避免同一会话出现两次）',
  /seen\.has\(c\.id\)/.test(rcl), rcl.slice(0, 300));
check('并入后按 updated_at 重排（最近的排最前）',
  /updated_at/.test(rcl) && /sort/.test(rcl), rcl.slice(0, 300));
check('合并失败不影响主列表（有 try/catch 兜底）',
  rcl.indexOf('合并失败不影响主列表') >= 0, rcl.slice(0, 300));
// 后端 scope=all 分支
check('服务端支持 scope=all 分支', /request\.args\.get\("scope"\) == "all"/.test(serverPy),
  '未找到 scope=all 分支');
const scopeBlock = (serverPy.match(/if request\.args\.get\("scope"\) == "all":[\s\S]*?return jsonify\(\{"conversations"/) || [])[0] || '';
check('scope=all 只取 via=="wechat" 的会话', /c\.get\("via"\) == "wechat"/.test(scopeBlock),
  scopeBlock.slice(0, 260));
// loadConversation 跨项目切换要可见（静默切走会让用户以为点错了）
check('loadConversation 跨项目时提示用户',
  /已切到该对话所属项目/.test(appjs), '未提示项目已切换');
check('loadConversation 跨项目时刷新文件树（否则左侧树还是旧项目）',
  /loadFileTree\(\)/.test(appjs), '未刷新文件树');

// 真跑一遍：当前项目设成"别的目录"，列表里那个手机会话属于另一个项目。
// 断言列表能显示它，且点下去真的渲染出消息行（这就是用户报的"点了不显示"）。
(async () => {
  const dom2 = new JSDOM(html, { runScripts: 'dangerously', pretendToBeVisual: true,
    url: 'http://127.0.0.1:8999/' });
  const w = dom2.window;
  const CONV = {
    id: 'abc123def456', title: '你好',
    project_dir: 'C:\\Users\\ZXY\\Desktop\\interview-assistant',
    updated_at: 1789529463.2, created_at: 1789529459.0, via: 'wechat', images: [],
    messages: [
      { role: 'user', content: '你好', timestamp: 1789529463.2 },
      { role: 'assistant', content: '你好！我是 AI 助手。', timestamp: 1789529463.2 },
    ],
  };
  const OTHER = 'C:\\Users\\ZXY\\Desktop\\AgentStudio';
  w.fetch = async (url) => {
    const u = String(url);
    if (u.indexOf('/api/config') === 0) {
      return { ok: true, json: async () => ({ server: { default_project_dir: OTHER }, models: [], active_model_id: 'deepseek' }) };
    }
    if (u.indexOf('/api/version') === 0) return { ok: true, json: async () => ({ ok: true, ver: 'v20260916v50' }) };
    if (u.indexOf('/api/conversations/') === 0) return { ok: true, json: async () => JSON.parse(JSON.stringify(CONV)) };
    if (u.indexOf('/api/conversations?scope=all') === 0) {
      return { ok: true, json: async () => ({ conversations: [{ id: CONV.id, title: CONV.title, updated_at: CONV.updated_at, via: 'wechat' }] }) };
    }
    if (u.indexOf('/api/conversations?project_dir=') === 0) {
      const pd = decodeURIComponent(u.split('project_dir=')[1] || '');
      // 当前项目（OTHER）下没有会话 → 修复前列表是空的
      const list = pd === CONV.project_dir
        ? [{ id: CONV.id, title: CONV.title, updated_at: CONV.updated_at, via: 'wechat' }] : [];
      return { ok: true, json: async () => ({ conversations: list }) };
    }
    return { ok: true, json: async () => ({}) };
  };
  w.EventSource = function () { this.close = function () {}; };
  w.confirm = () => true;
  try { w.eval(appjs); } catch (e) { /* 初始化里的非致命错误忽略 */ }
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  await wait(400);
  const doc = w.document;
  check('跨项目时列表里能看到手机会话（修复前为空）',
    doc.querySelectorAll('#convList .conv-item').length === 1,
    doc.getElementById('convList').innerHTML.slice(0, 200));
  const titleEl = doc.querySelector('#convList .conv-item .title');
  check('会话标题可点击', !!titleEl);
  if (titleEl) {
    titleEl.click();
    await wait(500);
    check('点开后真的渲染出消息行',
      doc.querySelectorAll('#messages .msg-row').length === 2,
      '实际 ' + doc.querySelectorAll('#messages .msg-row').length + ' 行');
    check('欢迎屏已隐藏（否则看着像"没反应"）',
      doc.getElementById('welcomeScreen').hidden === true);
    check('项目路径跟着切到该会话所属项目',
      doc.getElementById('projectDir').value === CONV.project_dir,
      doc.getElementById('projectDir').value);
    check('标题栏显示该会话标题',
      doc.getElementById('convTitle').textContent === '你好',
      doc.getElementById('convTitle').textContent);
  }

  // 交给第 I 段，全部跑完再统一 report（否则这里 process.exit 会把 I 段截断）
  await sectionI();
  report();
})();

function report() {
  console.log('='.repeat(66));
  console.log('结果: ' + pass + ' 通过 / ' + fail + ' 失败');
  if (failures.length) { console.log('失败项:'); failures.forEach(f => console.log('   - ' + f)); }
  console.log('='.repeat(66));
  process.exit(fail ? 1 : 0);
}

async function sectionI() {
console.log('='.repeat(66));
console.log('I. 手机侧「放开操作权限 + /项目 切换」（2026-09-16 新增）');
console.log('='.repeat(66));
// 用户要求"操控者也是我，放开操作权限"，且手机上要能切换项目。
// 微信里**没有确认弹窗**，所以这里钉住的是"安全边界确实写在代码里"：
//   ① 开关默认关（配置文件模板必须是 false）
//   ② 开了也有敏感目录黑名单兜底
//   ③ /项目 指令真的改会话目录，且真的传给了 run_agent
//   ④ 设置页要能看见/切换这两个状态（否则用户不知道自己有没有放开）

// ---- 后端：开关与黑名单 ----
check('桥接有 open_destructive 开关（从 config.wechat 读）',
  /open_destructive/.test(bridgePy), '未找到 open_destructive');
check('破坏性操作在未开开关时被拒（默认安全）',
  /if not self\.open_destructive:/.test(bridgePy), '未找到未开开关时的拒绝分支');
check('桥接有敏感目录黑名单',
  /_default_sensitive_dirs/.test(bridgePy), '未找到黑名单');
check('敏感路径检查函数存在',
  /def _hit_sensitive/.test(bridgePy), '未找到 _hit_sensitive');
check('命中黑名单时留痕（便于 UI 解释为什么没干活）',
  /命中敏感目录保护/.test(bridgePy), '未找到黑名单拒绝原因');
check('黑名单覆盖系统目录（%SystemRoot%）',
  /SystemRoot/.test(bridgePy), '未覆盖系统目录');
check('黑名单覆盖本程序自身 config.json（改坏就起不来）',
  /"config\.json"/.test(bridgePy), '未覆盖 config.json');
check('黑名单可用环境变量追加',
  /AGENTSTUDIO_WECHAT_SENSITIVE_DIRS/.test(bridgePy), '未支持环境变量追加');
check('路径比较按分量（有 _is_under，避免前缀误判）',
  /def _is_under/.test(bridgePy), '未找到 _is_under');

// ---- 后端：/项目 指令 ----
check('桥接有 /项目 指令处理',
  /def _handle_project_cmd/.test(bridgePy), '未找到 _handle_project_cmd');
check('/项目 在进入 agent 之前被拦下（不白烧一轮 token）',
  /if self\._handle_project_cmd\(msg, conv, conv_id\):/.test(bridgePy),
  '未找到指令拦截');
check('/项目 切换会写入会话文件（多轮保持）',
  /latest\["project_dir"\] = target/.test(bridgePy), '未写回会话文件');
check('每会话用各自的 project_dir（不是构造期固定值）',
  /def _conv_project_dir/.test(bridgePy) &&
  /run_pd = self\._conv_project_dir\(conv\)/.test(bridgePy),
  '未实现按会话取目录');
check('会话里的目录已被删掉时回退到默认目录',
  /if pd and os\.path\.isdir\(pd\):/.test(bridgePy), '未做目录存在性回退');
check('切换成功会推事件让浏览器刷新',
  /已切换到项目/.test(bridgePy), '未推送切换事件');

// ---- 服务端：配置接口同步新字段 ----
// 注意：这里断言的是"接口认识这两个字段"，不要绑死到某个具体实现写法
// （曾写成 cfg["open_destructive"] = bool(...)，后来改成严格解析 _as_bool 就误报失败）
check('服务端 /api/wechat/config 接受 open_destructive',
  /"open_destructive"\s+in\s+body/.test(serverPy) &&
  /cfg\["open_destructive"\]\s*=/.test(serverPy), '未处理 open_destructive');
check('服务端 /api/wechat/config 接受 projects 列表',
  /isinstance\(body\.get\("projects"\),\s*list\)/.test(serverPy) &&
  /cfg\["projects"\]\s*=/.test(serverPy), '未处理 projects');
check('服务端用严格布尔解析（bool("false") 的坑）',
  /_as_bool/.test(serverPy), '未使用 _as_bool');
check('服务端把开关同步到运行中的桥接',
  /wechat_bridge\.open_destructive = /.test(serverPy), '未同步 open_destructive');
check('服务端重新校验可选项目（避免选到已删目录）',
  /wechat_bridge\.projects = wechat_bridge\._load_projects/.test(serverPy),
  '未重算 projects');

// ---- 配置文件：默认必须安全 ----
const cfgExample = fs.existsSync(path.join(ROOT, 'config.example.json'))
  ? fs.readFileSync(path.join(ROOT, 'config.example.json'), 'utf8') : '';
check('config.example.json 里 open_destructive 默认 false（模板必须安全）',
  /"open_destructive"\s*:\s*false/.test(cfgExample),
  '模板默认值不是 false');

// ---- 设置页：能看见状态、能改 ----
check('设置页有「是否放开破坏性操作」状态行',
  /id="s-destr"/.test(setup), '未找到 s-destr');
check('设置页有破坏性开关复选框',
  /id="destr-toggle"/.test(setup), '未找到 destr-toggle');
check('开关带说明文字（写清楚哪些目录永不放行）',
  /id="destr-note"/.test(setup), '未找到 destr-note');
check('设置页有可选项目列表容器',
  /id="projlist"/.test(setup), '未找到 projlist');
check('设置页能添加项目目录',
  /id="proj-input"/.test(setup), '未找到 proj-input');
check('设置页说明发 /项目 来切换',
  /\/项目/.test(setup), '设置页未提到 /项目');
check('loadStatus 会回填破坏性开关状态',
  /destr-toggle"\)\.checked = !!body\.open_destructive/.test(setup),
  '未回填开关状态');
check('切换开关有二次确认（能真删文件的开关）',
  /confirm\(/.test(setup) && /function toggleDestr/.test(setup), '未找到 toggleDestr 确认');
check('切换开关会把状态写回服务端',
  /open_destructive:/.test(setup), '未提交 open_destructive');

// 真跑一遍设置页的 JS：点开关 → 请求体里带上 open_destructive
// 坑：设置页的 <script> 是内联的，runScripts:'dangerously' 会**立刻执行**它，
// 那时 fetch 还没装好 → 直接 ReferenceError 崩掉。必须在 beforeParse 里先装桩。
const posted = [];
const setupDom = new JSDOM(setup, {
  runScripts: 'dangerously', pretendToBeVisual: true,
  url: 'http://127.0.0.1:8999/static/wechat_setup.html',
  beforeParse: function (w) {
    w.fetch = async (url, opts) => {
      const u = String(url);
      if (u.indexOf('/api/wechat/config') === 0 && opts && opts.method === 'POST') {
        posted.push(JSON.parse(opts.body || '{}'));
        return { ok: true, json: async () => ({ ok: true }) };
      }
      if (u.indexOf('/api/wechat/config') === 0) {
        return { ok: true, json: async () => ({ open_destructive: false, projects: [] }) };
      }
      return { ok: true, json: async () => ({ ok: true, status: {} }) };
    };
    w.EventSource = function () { this.close = function () {}; };
    w.confirm = () => true;
  },
});
const sw = setupDom.window;
const swWait = (ms) => new Promise((r) => setTimeout(r, ms));
await swWait(200);
const box = sw.document.getElementById('destr-toggle');
check('设置页渲染出了破坏性开关元素', !!box);
if (box) {
  // 走真实交互路径：勾上 + 触发 change（比直接调函数更接近用户行为）
  box.checked = true;
  const ev = sw.document.createEvent('Event');
  ev.initEvent('change', true, true);
  box.dispatchEvent(ev);
  await swWait(300);
  const hit = posted.some(p => p.open_destructive === true);
  check('打开开关后真的把 open_destructive=true 提交给服务端', hit,
    JSON.stringify(posted));
}
}

// 允许直接单跑本文件（此时上面那段 IIFE 已经调过 sectionI，不再重复）

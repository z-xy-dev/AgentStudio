// 人话翻译层（app.plain.js）—— 回归测试
//
// 背景（2026-09-25 主人要求）：「AI 工作全流程可视化，让不懂技术的用户也知道
// AI 在干什么，而不是只有你知道 AI 做到哪了」。此前界面上全是
// `🔧 MultiEdit`、`📄 读取文件：app/client/src/pages/AIChat.tsx` 这种技术黑话。
//
// 本测试锁死三件事：
//  1. 翻译确实产出人话（不是换个技术词）；
//  2. 技术细节**不丢**（真实路径/命令必须留在 sub 里，只翻成人话而抹掉细节
//     是另一种信息丢失）；
//  3. 翻译层绝不能出错 —— 任何异常输入都必须退回原文，不能返回空/抛错。
//
// 运行： node tests/_test_plain_language.js
'use strict';
const path = require('path');
const fs = require('fs');

const P = require(path.join(__dirname, '..', 'static', 'js', 'app.plain.js'));

let pass = 0, fail = 0;
function ok(name, cond, msg) {
  if (cond) { pass += 1; out.push(`  PASS  ${name}`); }
  else { fail += 1; out.push(`  FAIL  ${name}${msg ? ' — ' + msg : ''}`); }
}
const out = [];

// ── 1. 文件名 → 人话 ────────────────────────────────────────────────
out.push('\n[1] 文件名 → 人话');
{
  const cases = [
    ['AIChat.tsx', 'AI 聊天'],
    ['PersonaManagerModal.tsx', '身份管理弹窗'],
    ['FolderPickerModal.tsx', '文件夹选择器弹窗'],
    ['verify-docs.cjs', '验证文档'],
    ['_run_all_tests.py', '运行全部测试'],
    ['subagent.py', '子助手'],
    ['chromeLocator.cjs', '浏览器定位'],
    ['compaction.py', '压缩'],
    ['balance_watch.py', '余额监控'],
    ['user_profile.py', '用户资料'],
    ['server.py', '服务端'],
    ['__init__.py', '初始化'],
  ];
  for (const [input, expect] of cases) {
    const got = P.plainFileName(input);
    ok(`文件名 ${input} → ${expect}`, got === expect, `实际 "${got}"`);
  }
}

// ── 2. 中文词之间不加空格（排版自然度）────────────────────────────────
out.push('\n[2] 中文之间不加空格，中英之间保留');
{
  const cn = P.plainFileName('PersonaManagerModal.tsx');
  ok('全中文无空格', !/[\u4e00-\u9fff]\s[\u4e00-\u9fff]/.test(cn), `实际 "${cn}"`);
  const mix = P.plainFileName('AIChat.tsx');
  ok('中英之间保留空格', mix === 'AI 聊天', `实际 "${mix}"`);
}

// ── 3. 认不出的词保留原样（不硬编一个看起来像的答案）──────────────────
out.push('\n[3] 认不出的词保留英文，绝不硬翻');
{
  const got = P.plainFileName('zzqq_unknown_thing.py');
  ok('未知词保留', got.indexOf('unknown') >= 0, `实际 "${got}"`);
  ok('未知词不产生中文', !/[\u4e00-\u9fff]/.test(got) || got.indexOf('unknown') >= 0, `实际 "${got}"`);
}

// ── 4. 路径 → 人话（兼容 / 与 \）─────────────────────────────────────
out.push('\n[4] 路径 → 人话（Windows 与 POSIX 分隔符）');
{
  ok('POSIX 路径', P.plainPath('app/client/src/pages/AIChat.tsx') === 'AI 聊天',
    P.plainPath('app/client/src/pages/AIChat.tsx'));
  const win = P.plainPath('C:\\x\\src\\utils\\helpers.py');
  ok('Windows 路径', win === '辅助', `实际 "${win}"`);
  ok('空路径返回空', P.plainPath('') === '');
}

// ── 5. Bash 命令 → 人话意图 ──────────────────────────────────────────
out.push('\n[5] Bash 命令 → 人话意图');
{
  const cases = [
    ['python _run_all_tests.py', '跑测试'],
    ['npx tsc --noEmit', '检查代码有没有写错'],
    ['npm run build', '打包构建'],
    ['git commit -m wip', '保存这次改动'],
    ['git push origin main', '推送到远端仓库'],
    ['pip install requests', '安装依赖包'],
    ['dir dist\\assets', '列出文件'],
  ];
  for (const [cmd, expect] of cases) {
    const got = P.plainCommand(cmd);
    ok(`命令 "${cmd.slice(0, 24)}" → ${expect}`, got === expect, `实际 "${got}"`);
  }
  ok('认不出返回 null（调用方退回原命令）', P.plainCommand('zzqq --weird') === null);
}

// ── 6. 核心：人话主文案 + 技术细节副行（两者都要）─────────────────────
out.push('\n[6] plainToolAction：人话为主，技术细节不丢');
{
  const a = P.plainToolAction('MultiEdit', { path: 'app/client/src/pages/AIChat.tsx' });
  ok('主文案是人话', a.text === '改「AI 聊天」', `实际 "${a.text}"`);
  ok('副行保留真实路径', a.sub === 'app/client/src/pages/AIChat.tsx', `实际 "${a.sub}"`);

  const b = P.plainToolAction('Bash', { command: 'python _run_all_tests.py' });
  ok('命令类主文案是人话', b.text === '跑测试', `实际 "${b.text}"`);
  ok('命令类副行保留原命令', b.sub === 'python _run_all_tests.py', `实际 "${b.sub}"`);

  const c = P.plainToolAction('Read', { file_path: 'agent/tools/subagent.py' });
  ok('file_path 也认', c.text.indexOf('子助手') >= 0, `实际 "${c.text}"`);

  const d = P.plainToolAction('Grep', { pattern: 'def foo' });
  ok('搜索类带关键词', d.text.indexOf('def foo') >= 0, `实际 "${d.text}"`);

  const e = P.plainToolAction('SubAgent', { task: '跑全量回归' });
  ok('子 Agent 说人话', e.text.indexOf('小助手') >= 0, `实际 "${e.text}"`);
}

// ── 7. 状态行：含阶段图标 + "正在" ───────────────────────────────────
out.push('\n[7] 状态行：阶段图标 + 正在 + 人话');
{
  const s1 = P.plainStatusLine('Bash', { command: 'python _run_all_tests.py' });
  ok('验证阶段图标', s1.indexOf('🧪') === 0, `实际 "${s1}"`);
  ok('含"正在"', s1.indexOf('正在') > 0, `实际 "${s1}"`);

  const s2 = P.plainStatusLine('MultiEdit', { path: 'a/PersonaManagerModal.tsx' });
  ok('改代码阶段图标', s2.indexOf('✏️') === 0, `实际 "${s2}"`);

  const s3 = P.plainStatusLine('Read', { path: 'x/helpers.py' });
  ok('了解情况阶段图标', s3.indexOf('🔍') === 0, `实际 "${s3}"`);
}

// ── 8. 阶段归类 ─────────────────────────────────────────────────────
out.push('\n[8] 阶段归类');
{
  ok('Read 属于了解情况', (P.plainStage('Read') || {}).label === '了解情况');
  ok('Edit 属于改代码', (P.plainStage('Edit') || {}).label === '改代码');
  ok('Bash 属于验证', (P.plainStage('Bash') || {}).label === '验证');
  ok('未知工具返回 null（不硬猜）', P.plainStage('ZzqqTool') === null);
}

// ── 9. 等待类命令（2026-09-25 实测：AI 拿 ping 当 sleep，一次睡 3 分钟）──
out.push('\n[9] 等待类命令 → 「等待 N 秒」');
{
  const w1 = P.plainToolAction('Bash', { command: 'ping -n 200 127.0.0.1 >nul' });
  ok('ping -n 200 识别为等待', /等待/.test(w1.text), JSON.stringify(w1));
  ok('等待时长算对（200 秒 = 3 分 20 秒）', /3 分 20 秒/.test(w1.text), JSON.stringify(w1));

  // 真实日志里那条：ping 后面还接着别的命令 → "等待…后继续"
  const w2 = P.plainToolAction('Bash', { command: 'ping -n 140 127.0.0.1 >nul & python -X utf8 -c y' });
  ok('ping 后接命令 → 「后继续」', /后继续/.test(w2.text), JSON.stringify(w2));

  ok('sleep 30 → 等待 30 秒', /等待 30 秒/.test((P.plainToolAction('Bash', { command: 'sleep 30' }) || {}).text || ''));
  ok('Start-Sleep -Seconds 45 → 等待 45 秒',
    /等待 45 秒/.test((P.plainToolAction('Bash', { command: 'Start-Sleep -Seconds 45' }) || {}).text || ''));

  // 图标：等待不能归到「🧪验证」，必须是 ⏳
  ok('等待图标是 ⏳（不是🧪）', w1.icon === '⏳', JSON.stringify(w1));
  ok('状态行带 ⏳', /⏳/.test(P.plainStatusLine('Bash', { command: 'ping -n 150 127.0.0.1' })));

  // 不能误伤正常命令
  // ★ 不误伤：Linux 的 `timeout N cmd` 是"限时运行命令"，不是睡眠
  ok('timeout 600 cmd 不被判成等待',
    !/等待/.test((P.plainToolAction('Bash', { command: 'timeout 600 bash run.sh' }) || {}).text || ''));
  ok('Windows 的 timeout /t 10 仍是等待',
    /等待 10 秒/.test((P.plainToolAction('Bash', { command: 'timeout /t 10' }) || {}).text || ''));
  ok('正常命令不被误判为等待',
    (P.plainToolAction('Bash', { command: 'python _run_all_tests.py' }) || {}).icon !== '⏳');
  ok('等待命令仍保留真实命令（sub 不丢）', /ping/.test(w1.sub || ''), JSON.stringify(w1));
}

// ── 10. 健壮性：任何异常输入都不能抛错/返回空 ─────────────────────────
out.push('\n[10] 健壮性：异常输入退回原文，绝不空白或抛错');
{
  let threw = false;
  try {
    P.plainToolAction(null, null);
    P.plainToolAction('Bash', {});
    P.plainToolAction(undefined, undefined);
    P.plainFileName(null);
    P.plainFileName('');
    P.plainPath(null);
    P.plainCommand(null);
    P.plainCommand('');
    P.plainStatusLine('Zzqq', {});
    P.plainStatusLine(null, null);
    P.plainFileName({ toString() { throw new Error('boom'); } });
  } catch (e) { threw = true; out.push('       抛错: ' + e.message); }
  ok('全部异常输入不抛错', !threw);

  const r = P.plainToolAction(null, null);
  ok('兜底仍有文案（不返回空串）', !!r && typeof r.text === 'string', JSON.stringify(r));
  const s = P.plainStatusLine(null, null);
  ok('状态行兜底非空', typeof s === 'string' && s.length > 0, JSON.stringify(s));
}

// ── 11. 跑中工具可见性（2026-09-25 主人"还是以为停了"）────────────────
out.push('\n[11] 跑中工具必须看得见（源码级）');
{
  const ROOT = path.join(__dirname, '..');
  const rd = (p) => { try { return fs.readFileSync(path.join(ROOT, p), 'utf8'); } catch (e) { return ''; } };
  const ev = rd('static/js/app.events.js');
  const css = rd('static/css/app.css');

  ok('emitTool 不再只优待 SubAgent（普通跑中工具也渲染）',
    /shouldShowRunningTool/.test(ev) && /renderRunningToolCard/.test(ev));
  ok('定义了 renderRunningToolCard', /function renderRunningToolCard/.test(ev));
  ok('工具开始执行时记录 _startTs', /_startTs/.test(ev));
  ok('有每秒跳动的计时器', /function startRunningToolTicker/.test(ev) && /startRunningToolTicker\(\)/.test(ev));
  ok('计时器用 renderActive 整行重建（updateActiveContent 只会重绘正文尾部，卡片出不来）',
    /needRender[\s\S]{0,200}renderActive/.test(ev));
  ok('没有跑中工具时计时器自停（不泄漏 interval）', /function stopRunningToolTicker/.test(ev));

  // ★ 假修复防线：前端引用了 class 但 CSS 里没定义 → 转圈渲染成空白 = 看着改了其实没变
  ok('CSS 定义了 .run-elapsed（秒数）', /\.run-elapsed\s*\{/.test(css));
  ok('CSS 定义了 .subagent-spinner（转圈）', /\.subagent-spinner\s*\{/.test(css));
  ok('CSS 定义了 .tool-live', /\.tool-live/.test(css));
}

console.log('人话翻译层（app.plain.js）—— 回归测试');
out.forEach((l) => console.log(l));
console.log(`\n结果: ${pass} 通过 / ${fail} 失败`);
process.exit(fail ? 1 : 0);

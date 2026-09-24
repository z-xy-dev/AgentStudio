'use strict';
/* ============================================================================
 * app.plain.js — "人话翻译层"
 *
 * 为什么要有这个模块（2026-09-25 主人要求）：
 *   主人原话：「我要的效果是 AI 工作全流程可视化，让不懂技术的用户也知道 AI
 *   在干什么，而不是只有你知道 AI 做到哪了」。
 *
 *   此前界面上全是技术黑话：`🔧 MultiEdit`、`📄 读取文件：src/pages/AIChat.tsx`、
 *   `🔧 Bash：npx tsc --noEmit`。懂技术的人勉强能猜，不懂技术的人看了等于没看
 *   —— 那跟"AI 在黑盒里干活"没区别。
 *
 * 设计原则：
 *   1. **人话为主**：主文案必须是"改了 AI 聊天页面"这种，不能出现工具名/扩展名。
 *   2. **技术细节不丢**：真实路径/命令降到副行（小字），技术用户仍能查证。
 *      只翻成人话而抹掉细节，是另一种"信息丢失"。
 *   3. **绝不能出错**：本模块是纯展示层，任何异常都必须退回原文，
 *      绝不能因为翻译失败就让界面空白或报错（主人"偏好固定简单不出错"）。
 *   4. **不猜不确定之事**：认不出就保留原样，不硬编一个看起来像的答案。
 * ========================================================================== */

/* ── 工具名 → 人话动作 ───────────────────────────────────────────────── */
const PLAIN_TOOL_VERB = {
  Read: '看', ReadFile: '看',
  Write: '新建', WriteFile: '新建', CreateFile: '新建',
  Edit: '改', MultiEdit: '改', EditFile: '改', Replace: '改',
  DeleteFile: '删', Delete: '删', Remove: '删',
  Bash: '执行', Terminal: '执行', Exec: '执行',
  Grep: '搜索', Search: '搜索', SearchCodebase: '搜索代码库',
  Glob: '找文件', ListFiles: '看文件列表', ListDir: '看文件列表',
  TodoWrite: '列待办', TodoRead: '看待办',
  SubAgent: '派小助手', Task: '派小助手',
  WebSearch: '联网查', WebFetch: '打开网页',
  ImageGen: '生成图片', VideoGen: '生成视频',
  GitCommit: '保存改动', GitDiff: '看改动', GitStatus: '看改动',
  CodeReview: '检查代码', Review: '检查',
  ApplyPatch: '应用改动', Patch: '打补丁',
  Memory: '记笔记', Skill: '用技能',
  BrowserOpen: '打开浏览器', Screenshot: '截图',
};

/* ── 阶段归类：让用户知道 AI 现在处于哪个大阶段 ────────────────────────
 * 刻意**不预设"共几步"** —— AI 不会预先声明总步骤数，硬猜一个必然错。
 * 只显示当前阶段的性质，简单且不会出错。 */
const PLAIN_STAGE = {
  Read: { icon: '🔍', label: '了解情况' }, ReadFile: { icon: '🔍', label: '了解情况' },
  Grep: { icon: '🔍', label: '了解情况' }, Search: { icon: '🔍', label: '了解情况' },
  Glob: { icon: '🔍', label: '了解情况' }, ListFiles: { icon: '🔍', label: '了解情况' },
  ListDir: { icon: '🔍', label: '了解情况' }, SearchCodebase: { icon: '🔍', label: '了解情况' },
  CodeReview: { icon: '🔍', label: '了解情况' }, Review: { icon: '🔍', label: '了解情况' },
  GitDiff: { icon: '🔍', label: '了解情况' }, GitStatus: { icon: '🔍', label: '了解情况' },
  WebSearch: { icon: '🔍', label: '查资料' }, WebFetch: { icon: '🔍', label: '查资料' },

  Edit: { icon: '✏️', label: '改代码' }, MultiEdit: { icon: '✏️', label: '改代码' },
  EditFile: { icon: '✏️', label: '改代码' }, Write: { icon: '✏️', label: '改代码' },
  WriteFile: { icon: '✏️', label: '改代码' }, CreateFile: { icon: '✏️', label: '改代码' },
  DeleteFile: { icon: '✏️', label: '改代码' }, Delete: { icon: '✏️', label: '改代码' },
  ApplyPatch: { icon: '✏️', label: '改代码' }, Patch: { icon: '✏️', label: '改代码' },
  Replace: { icon: '✏️', label: '改代码' },

  Bash: { icon: '🧪', label: '验证' }, Terminal: { icon: '🧪', label: '验证' },
  Exec: { icon: '🧪', label: '验证' }, SubAgent: { icon: '🧪', label: '派人去办' },
  Task: { icon: '🧪', label: '派人去办' },

  TodoWrite: { icon: '📋', label: '列计划' }, TodoRead: { icon: '📋', label: '列计划' },
  GitCommit: { icon: '📝', label: '收尾' },
  ImageGen: { icon: '🎨', label: '生成图片' }, VideoGen: { icon: '🎨', label: '生成视频' },
  Memory: { icon: '📝', label: '记录' }, Skill: { icon: '⚙️', label: '执行' },
};

/* ── 文件名里的常见英文词 → 中文 ──────────────────────────────────────── */
const PLAIN_WORD = {
  ai: 'AI', chat: '聊天', conversation: '对话', message: '消息', msg: '消息',
  user: '用户', users: '用户', account: '账号', profile: '资料', auth: '登录',
  login: '登录', logout: '退出', register: '注册', signup: '注册',
  config: '配置', configuration: '配置', setting: '设置', settings: '设置',
  option: '选项', options: '选项', env: '环境',
  server: '服务端', client: '客户端', app: '应用', application: '应用',
  page: '页面', pages: '页面', view: '视图', views: '视图', screen: '界面',
  component: '组件', components: '组件', comp: '组件', widget: '控件',
  layout: '布局', header: '头部', footer: '底部', sidebar: '侧边栏', nav: '导航',
  modal: '弹窗', dialog: '弹窗', form: '表单', button: '按钮', btn: '按钮',
  util: '工具', utils: '工具', helper: '辅助', helpers: '辅助', tool: '工具', tools: '工具',
  service: '服务', services: '服务', api: '接口', route: '路由', routes: '路由',
  model: '模型', models: '模型', data: '数据', db: '数据库', database: '数据库',
  store: '存储', state: '状态', cache: '缓存', log: '日志', logger: '日志',
  error: '错误', errors: '错误', exception: '异常', debug: '调试',
  test: '测试', tests: '测试', spec: '测试', specs: '测试', mock: '模拟',
  verify: '验证', validation: '校验', validate: '校验', check: '检查', checker: '检查',
  index: '入口', main: '主', entry: '入口', init: '初始化', boot: '启动',
  build: '构建', dist: '发布包', bundle: '打包', release: '发布', deploy: '部署',

  // ── 文档与开发常用词（2026-09-25 补：实测 verify-docs / PersonaManagerModal
  //    / _run_all_tests / subagent 这几个高频名翻不出来）──
  doc: '文档', docs: '文档', document: '文档', documentation: '文档',
  readme: '说明', changelog: '更新记录', license: '许可',
  manager: '管理', manage: '管理', management: '管理', handler: '处理器',
  controller: '控制器', provider: '提供方', factory: '工厂', builder: '构建器',
  run: '运行', runner: '运行器', all: '全部', new: '新建', old: '旧',
  create: '创建', update: '更新', insert: '插入', delete: '删除',
  add: '添加', clear: '清空', reset: '重置', refresh: '刷新', open: '打开', close: '关闭',
  sub: '子', subagent: '子助手',
  loop: '循环', registry: '注册表', harness: '测试台',
  compaction: '压缩', compact: '压缩', compress: '压缩',
  chunk: '分块', chunks: '分块', embedding: '向量', vector: '向量',
  semantic: '语义', token: '用量', tokens: '用量', usage: '用量',
  balance: '余额', cost: '成本', price: '价格', budget: '预算',
  guard: '防护', sensitive: '敏感', secret: '密钥', mask: '脱敏',
  decision: '决策', decisions: '决策', workflow: '流程', rule: '规则', rules: '规则',
  probe: '探针', audit: '审计', report: '报告',
  chrome: '浏览器', locator: '定位', port: '端口', terminal: '终端',
  panels: '面板', timeline: '时间线', status: '状态', watch: '监控',
  picker: '选择器', selector: '选择器', watcher: '监控',
  style: '样式', styles: '样式', css: '样式', theme: '主题',
  image: '图片', img: '图片', icon: '图标', icons: '图标', avatar: '头像',
  file: '文件', files: '文件', folder: '文件夹', dir: '目录', path: '路径',
  upload: '上传', download: '下载', import: '导入', export: '导出',
  search: '搜索', filter: '筛选', sort: '排序', list: '列表', table: '表格',
  panel: '面板', card: '卡片', item: '项', items: '项', detail: '详情',
  editor: '编辑器', preview: '预览', viewer: '查看器',
  plan: '计划', task: '任务', tasks: '任务', todo: '待办', todos: '待办',
  history: '历史', archive: '归档', backup: '备份',
  prompt: '提示词', agent: '助手', bot: '机器人', skill: '技能', skills: '技能',
  memory: '记忆', context: '上下文', session: '会话', project: '项目',
  workspace: '工作区', window: '窗口', tab: '标签页',
  webhook: '回调', notify: '通知', notification: '通知', email: '邮件',
  payment: '支付', order: '订单', product: '商品', cart: '购物车',
  chr: '字符', sanitize: '净化', distill: '提炼', glossary: '术语',
  learn: '学习', practice: '练习', interview: '面试',
  persona: '身份', attachment: '附件',
};

/* ── Bash 命令 → 人话意图（按优先级从上往下匹配）───────────────────────── */
const PLAIN_CMD_RULES = [
  [/(_run_all_tests|pytest|npm\s+test|yarn\s+test|pnpm\s+test|jest|vitest|go\s+test|cargo\s+test)/i, '跑测试'],
  [/(tsc|--noEmit|type-?check|mypy|pyright)/i, '检查代码有没有写错'],
  [/(vite\s+build|npm\s+run\s+build|yarn\s+build|pnpm\s+build|webpack|rollup|esbuild|next\s+build)/i, '打包构建'],
  [/(npm\s+run\s+dev|yarn\s+dev|vite$|vite\s+dev|webpack\s+serve)/i, '启动本地服务'],
  [/git\s+commit/i, '保存这次改动'],
  [/git\s+push/i, '推送到远端仓库'],
  [/git\s+(status|diff|log)/i, '查看改动内容'],
  [/git\s+(add|checkout|branch|merge|rebase|pull|fetch|clone)/i, '操作 Git 版本'],
  [/(pip\s+install|npm\s+install|npm\s+i\s|yarn\s+add|pnpm\s+add|apt\s+install|brew\s+install)/i, '安装依赖包'],
  [/(curl|wget|Invoke-WebRequest)\b/i, '访问网络地址'],
  [/(^|\s)(dir|ls|tree)(\s|$)/i, '列出文件'],
  [/(^|\s)(cat|type|head|tail|more)(\s|$)/i, '查看文件内容'],
  [/(^|\s)(cp|copy|mv|move|xcopy|robocopy)(\s|$)/i, '复制或移动文件'],
  [/(^|\s)(rm|del|rd|rmdir|Remove-Item)(\s|$)/i, '删除文件'],
  [/(^|\s)echo\s/i, '输出信息'],
  [/(python|python3|py)\s+\S+\.py/i, '运行 Python 脚本'],
  [/(node|npx)\s+\S+\.(cjs|mjs|js)/i, '运行 Node 脚本'],
  [/(node|python|python3|py)\s/i, '运行脚本'],
  [/\.exe\b/i, '运行程序'],
];

/* ── 永不抛错的 String() ───────────────────────────────────────────────
 * 工具参数来自模型输出，理论上可能是任何东西（包括 toString() 会抛的对象）。
 * 展示层对"取字符串"这种操作必须零风险 —— 抛一次就会让整条状态栏空白。 */
function safeStr(v) {
  try { return v == null ? '' : String(v); } catch (e) { return ''; }
}

/* ── 纯函数：工具名 → 人话动词 ───────────────────────────────────────── */
function plainToolVerb(name) {
  return PLAIN_TOOL_VERB[name] || null;
}

/* ── 纯函数：工具名 → 阶段 {icon,label} ──────────────────────────────── */
function plainStage(name) {
  return PLAIN_STAGE[name] || null;
}

/* ── 文件名 → 人话 ────────────────────────────────────────────────────
 * 'AIChat.tsx'      → 'AI 聊天'
 * 'verify-docs.cjs' → '文档验证'
 * 'user_profile.py' → '用户资料'
 * 认不出的词保留英文（不硬编一个看起来像的答案）。 */
function plainFileName(basename) {
  try {
    let s = safeStr(basename);
    // 先记住扩展名再剥掉 —— 样式文件需要靠它补"样式"
    // （否则 App.css 只剩"应用"，用户根本看不出那是个样式文件）
    const extM = s.match(/\.([a-z0-9]+)$/i);
    const ext = extM ? extM[1].toLowerCase() : '';
    s = s.replace(/\.[a-z0-9]+$/i, '');
    // 前后下划线/点（__init__ / .env）
    s = s.replace(/^[_.]+|[_.]+$/g, '');
    if (!s) return '';
    // 分词：CamelCase / snake_case / kebab-case / 数字边界
    const parts = s
      .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
      .replace(/([A-Z]+)([A-Z][a-z])/g, '$1 $2')
      .split(/[\s_\-.]+|(?<=[a-zA-Z])(?=\d)/)
      .filter(Boolean);
    const out = [];
    for (const p of parts) {
      const lower = p.toLowerCase();
      out.push(PLAIN_WORD[lower] || p);
    }
    let result = joinWords(out);
    // 样式/文档类补类型词：App.css → "应用样式"、README.md → "说明"（否则看不出是啥）
    const STYLE_EXT = { css: 1, scss: 1, less: 1, sass: 1 };
    const DOC_EXT = { md: 1, markdown: 1, txt: 1 };
    if (STYLE_EXT[ext] && result.indexOf('样式') < 0) result = joinWords([result, '样式']);
    else if (DOC_EXT[ext] && !result) result = '说明';
    return result;
  } catch (e) {
    // ★ 兜底绝不能重复"失败的那个操作"。
    //   第一版这里写的是 `return safeStr(basename)` —— 若 basename 的
    //   toString() 本身会抛（测试用 {toString(){throw}} 构造过），catch 里
    //   再调一次 String() 会**二次抛出**，等于兜了个寂寞。兜底只返回安全常量。
    return '';
  }
}

/* 判断一个字符是不是 CJK（用于决定要不要空格）*/
function isCJKChar(ch) {
  if (!ch) return false;
  const c = ch.charCodeAt(0);
  return (c >= 0x4e00 && c <= 0x9fff)     // 中日韩统一表意文字
      || (c >= 0x3400 && c <= 0x4dbf)     // 扩展 A
      || (c >= 0x3040 && c <= 0x30ff);    // 日文假名
}

/* 拼接词表：中文之间**不加**空格，中英/英英之间保留。
 *   ['身份','管理','弹窗'] → '身份管理弹窗'   （全中文，不要空格）
 *   ['AI','聊天']          → 'AI 聊天'        （英中之间要空格）
 * 若一律 join(' ') 会出现"身份 管理 弹窗"这种不自然的中文排版。 */
function joinWords(words) {
  let s = '';
  for (let i = 0; i < words.length; i++) {
    const w = String(words[i] || '');
    if (!w) continue;
    if (!s) { s = w; continue; }
    const prevLast = s.charAt(s.length - 1);
    const curFirst = w.charAt(0);
    const needSpace = !(isCJKChar(prevLast) && isCJKChar(curFirst));
    s += (needSpace ? ' ' : '') + w;
  }
  return s.trim();
}

/* ── 路径 → 人话（取文件名部分翻译）─────────────────────────────────────
 * 'app/client/src/pages/AIChat.tsx' → 'AI 聊天'
 * 分隔符兼容 / 与 \（Windows）。 */
function plainPath(p) {
  try {
    const s = safeStr(p).trim();
    if (!s) return '';
    const seg = s.split(/[\\/]/).filter(Boolean);
    const base = seg.length ? seg[seg.length - 1] : s;
    return plainFileName(base);
  } catch (e) {
    return '';   // 同 plainFileName：兜底不重复会失败的操作
  }
}

/* ── Bash 命令 → 人话意图 ─────────────────────────────────────────────
 * 'python _run_all_tests.py' → '跑测试'
 * 'npx tsc --noEmit'         → '检查代码有没有写错'
 * 认不出返回 null（调用方退回显示原命令）。 */
function plainCommand(cmd) {
  try {
    const s = safeStr(cmd);
    if (!s.trim()) return null;
    // ★ 纯等待命令优先识别（2026-09-25 实测）：
    //   AI 会拿 `ping -n 200 127.0.0.1 >nul` 当 sleep 等后台日志，一次睡 3 分钟。
    //   若不单独识别，它会被当成普通命令（"执行命令"），用户看到界面静止就以为死了。
    //   翻译成"等待 N 秒后继续"，用户立刻明白是在等、且能估出还要多久。
    const w = plainWaitIntent(s);
    if (w) return w;
    for (const [re, label] of PLAIN_CMD_RULES) {
      if (re.test(s)) return label;
    }
    return null;
  } catch (e) {
    return null;
  }
}

// 「用命令凑出来的 sleep」→ 人话等待意图。认不出返回 null，交给后面的规则。
const PLAIN_WAIT_RULES = [
  // ping -n N 是 Windows 下最常见的凑合睡眠（-n 次数 ≈ 秒数）
  [/ping\s+-\w*\s*n\s+(\d+)/i, 1],
  [/(?:^|[&|;\s])sleep\s+(\d+)/i, 1],
  [/Start-Sleep\s+(?:-Seconds\s+|-s\s+)?(\d+)/i, 1],
  // ★ 只认 Windows 的 `timeout /t N`（纯等待）。
  //   Linux 的 `timeout N cmd` 是"限时运行命令"，不是睡眠 —— 判成等待会误导。
  [/(?:^|[&|;]\s*)timeout\s+\/t\s+(\d+)/i, 1],
];

function plainWaitIntent(s) {
  try {
    for (const [re, scale] of PLAIN_WAIT_RULES) {
      const m = safeStr(s).match(re);
      if (!m) continue;
      const n = parseInt(m[1], 10);
      if (!isFinite(n) || n <= 0) continue;
      const sec = n * scale;
      const dur = sec >= 60
        ? (Math.floor(sec / 60) + ' 分 ' + (sec % 60) + ' 秒')
        : (sec + ' 秒');
      // 后面还接着别的命令（& / && / ;）→ 说明是"先等，再干别的"
      const chained = /[&;|]{1,2}\s*\S/.test(safeStr(s).replace(re, ' '));
      return chained ? ('等待 ' + dur + '后继续') : ('等待 ' + dur);
    }
    return null;
  } catch (e) {
    return null;   // 认不出就算了，绝不因此让界面出错
  }
}

/* ── 核心：工具调用 → 一句人话（主文案）─────────────────────────────────
 * 返回 { text, sub }：
 *   text = 人话主文案（给不懂技术的人看）
 *   sub  = 技术细节（真实路径/命令，给技术用户查证）
 * 任何异常都退回原文，绝不返回空串。 */
function plainToolAction(name, input) {
  const inp = input || {};
  try {
    const verb = plainToolVerb(name) || '操作';
    // 1) 文件路径类：改/看/新建/删 + 「人话文件名」
    if (inp.path || inp.file_path || inp.file) {
      const raw = inp.path || inp.file_path || inp.file;
      const human = plainPath(raw);
      if (human) return { text: `${verb}「${human}」`, sub: safeStr(raw) };
      return { text: `${verb}文件`, sub: safeStr(raw) };
    }
    // 2) 命令类
    if (inp.command) {
      const sub = safeStr(inp.command).replace(/\s+/g, ' ').trim();
      // 等待类命令单独挑出来：图标用 ⏳（归到"🧪验证"阶段看着别扭）
      const w = plainWaitIntent(inp.command);
      if (w) return { text: w, sub, icon: '⏳' };
      const human = plainCommand(inp.command);
      return { text: human ? human : '执行命令', sub };
    }
    // 3) 搜索/匹配类
    if (inp.pattern) {
      return { text: `搜索「${safeStr(inp.pattern).slice(0, 40)}」`, sub: safeStr(inp.pattern) };
    }
    if (inp.query) {
      return { text: `查资料：「${safeStr(inp.query).slice(0, 40)}」`, sub: '' };
    }
    // 4) 子 Agent
    if (inp.task || inp.prompt) {
      const t = safeStr(inp.task || inp.prompt).replace(/\s+/g, ' ').trim();
      return { text: `派小助手去：${t.slice(0, 40)}`, sub: '' };
    }
    // 5) 生成类
    if (inp.prompt && (name === 'ImageGen' || name === 'VideoGen')) {
      return { text: `生成图片：「${safeStr(inp.prompt).slice(0, 40)}」`, sub: '' };
    }
    // 6) 兜底：至少把工具名换成人话动词
    return { text: `${verb}`, sub: '' };
  } catch (e) {
    return { text: '处理中', sub: '' };
  }
}

/* ── 状态栏用：一句话（含阶段前缀）─────────────────────────────────────
 * '✏️ 正在改「AI 聊天」'  ← 阶段 icon + 正在 + 人话动作 */
function plainStatusLine(name, input) {
  try {
    const stage = plainStage(name);
    const act = plainToolAction(name, input);
    const icon = (act && act.icon) || (stage ? stage.icon : '🔧');
    return `${icon} 正在${act.text}`;
  } catch (e) {
    return `🔧 ${'处理中'}…`;
  }
}

/* ── 阶段文案（状态栏前缀，不带动作）──────────────────────────────────── */
function plainStageLine(name) {
  const st = plainStage(name);
  return st ? `${st.icon} ${st.label}` : '';
}

// Node 测试环境导出（浏览器里 window 全局即可）
if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    plainToolVerb, plainStage, plainFileName, plainPath,
    plainCommand, plainToolAction, plainStatusLine, plainStageLine,
  };
}

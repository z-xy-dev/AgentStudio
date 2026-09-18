# 更新日志

本项目所有值得记录的变更都会写在这里。
格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循[语义化版本](https://semver.org/lang/zh-CN/)。

> 说明：界面标题栏显示的 `vYYYYMMDDvNN` 是前端构建戳（用于确认浏览器
> 是否加载到最新前端），与本文件中的发布版本号是两套标识。

## [2026-09-19] 限流静默：出事不吭声，用户干等着急

用户原话：**「我希望的是你出现限流啥情况你和我说啊不然我怎么知道怎么情况啊」**

真实场景：自动代码审查有 2 个文件被 DeepSeek 限流
（`HTTP 429 code=1302 您的账户已达到速率限制`），日志里写得清清楚楚，
**但界面上一个字都没有** —— 用户只看到"怎么没有审查结果"，完全不知道
是等一会儿就好，还是自己哪里做错了。

更早的问题：流式请求遇到 429 时**静默重试 3 次**（等 3s、6s），
这 9 秒里界面纹丝不动，看起来就是卡死；重试耗尽后把服务商的
原始 JSON 错误体直接抛给用户。

### 修复
- **修复：`providers` 层 429 重试前先告知用户**（OpenAI 兼容 + Anthropic 两条路径）。
  每次重试都发一条通知，讲清**第几次重试 / 共几次 / 还要等多久 / 服务商给的原因**：
  ```
  ⏳ 被服务商限流（第 1/3 次重试），等待 3s 后自动重试…
     原因：您的账户已达到速率限制，请您控制请求频率（code=1302）
     这是服务商侧的频率限制，不是本地故障。通常等几十秒到几分钟会自动恢复；
     如果频繁出现，可以调低连续请求的频率（比如减少同一轮的并行工具调用）。
  ```
  重试耗尽后的报错也改为可执行的结论，而不是一坨原始 JSON。
- **修复：从服务商 JSON 错误体里抠出人话**（新增 `_extract_api_message`）。
  以前用户看到的是 `HTTP 429: Rate limited. {"error":{"code":"1302",...}}`，
  现在只留 message 与 code。解析失败也不抛异常 —— 报错路径里再抛错会吞掉真正的
  原因。
- **修复：自动代码审查"部分失败"不再无声**（`loop._auto_code_review`）。
  原逻辑是 `if report_parts: ... elif failed: ...`，`failed` 只在**全部失败**时
  才被提示；4 个文件里 2 个被限流这种**部分失败完全没有提示**。
  现在失败必提示，且：
  - 区分**被限流**与**真失败**，措辞不同（前者"稍后重试即可"，后者"可手动重跑"）；
  - 明说**不是代码有问题**，避免用户误以为审查发现了严重缺陷；
  - 列出是**哪几个文件**没审成，用户能自己决定要不要重跑。
- **修复：`CodeReview` 工具识别 429 并给中文人话**，不再把
  `{"error":{"code":"1302"...}}` 原样展示。
- **修复：通知的多行文本在界面上被压成一行**。`.notice-item` 缺
  `white-space: pre-wrap`，"等多久/第几次"这类分行信息读不出来。
- **新增：限流类提示用暖色区分**（`.notice-item.notice-warn`），
  让"等一会就好"和"要你动手处理"一眼可分；底部状态栏同步显示
  **「⏳ 被限流，重试中（1/3），约 3s」**，而不是继续写着"模型思考中"。

### 回归
- 新增 `tests/_test_rate_limit_notice.py`（**23 项**）：覆盖通知文案内容、
  先通知后等待的顺序、Anthropic 路径同步修复、错误体解析健壮性、
  部分失败必须提示、限流与真失败措辞分离、CSS 换行与暖色样式、
  以及**反向用例**（正常的"审查完成"不能被误标为告警）。
- 端到端实测：起一个"永远返回 429"的本地假服务，确认 providers 真的
  yield 出 2 条 notice + 1 条带建议的报错（而非静默等待）。
- 更新 `tests/_test_free_models.py` 中两条**绑定实现写法**的断言
  （`"time.sleep(_429_RETRY_DELAY * (attempt + 1))" in src`），
  改为描述行为不变量 —— 断言应盯着"有没有退避+有没有告知用户"，
  而不是某一行代码长什么样。

## [2026-09-18] 计划审批：超时被误报成"用户拒绝" + 待审批计划刷新即丢

用户实测踩到：让 AI 分析一个项目的 bug，agent 跑了 26 轮工具调用、诊断结论
完全正确，最后调 `Plan` 提交修复方案 —— 然后界面上显示 **「✓ 回答完成」**，
但气泡里只有 `（已完成处理）`，没有任何分析结果。10 分钟后再看，agent 说
**"计划被拒绝了，但我这边没有收到具体的调整意见"**，开始向用户索要反馈。

而用户**从头到尾没看到过那份计划**。

### 修复
- **修复：`plan_callback` 把「超时」和「用户显式拒绝」压成同一个值**（严重）。
  `server.py` 写的是 `return d is True` —— `d=None`（超时 / 事件没送达）时
  返回 `False`，而 `_plan` 里 `False` 的语义是"用户看过计划后点了拒绝"。于是：
  - agent 收到 `❌ 计划被用户拒绝。请根据用户反馈调整方案后重新提交`；
  - 但**根本不存在任何用户反馈**，agent 只能反过来问用户"你想怎么调整"；
  - 白白烧掉一轮 token，用户还一头雾水。
  - 现在按 `_plan` 已有的**三态契约**返回：`True` 批准 / `False` 显式拒绝 /
    `None` 未能确认（超时或通道无弹窗）。同时接收 `event.wait()` 的返回值，
    真正区分"等到结果"与"等到超时"。
  - 审批等待上限从 **600s 提到 3600s**，并可由
    `agent.plan_approval_timeout` 配置 —— 10 分钟对"离开一会儿再回来"太短。
  - `None` 分支的措辞重写：原来说"当前通道不支持计划审批（例如手机微信）"，
    只覆盖了"没弹窗"这一种成因，会把超时错误归因。现在并列两种成因，并明确
    指令 agent **不要重做计划再提一次**，改为直接提问或先做只读步骤。

- **修复：待审批计划在页面刷新后永久丢失**（体验）。
  `plan_ready` 是随聊天 SSE 一次性下发的事件。用户刷新页面 / 切标签 /
  断线重连后，那个审批弹窗再也回不来 —— 而 agent 正在后端 `plan_callback`
  里阻塞等待，**两边互相干等直到超时**。
  - `PLAN_APPROVAL` 条目现在保留 `plan` 内容、`conv_id`、`created_at`；
  - 新增 **`GET /api/plan/pending`**（支持 `?conversation_id=` 过滤）；
  - 前端在**启动时**、**切回标签页时**、**网络恢复时**各拉一次，把漏掉的
    计划补弹出来；有多份时在底部显示"📋 有 N 份计划正在等待你审批"的常驻提示。

- **修复：气泡显示假的「✓ 回答完成」，把等待审批伪装成已完成**。
  四个独立成因，逐个修掉：
  1. `status === 'done'` 的兜底文案是含糊的 `（已完成处理）`，把"在等审批"
     和"真的没内容"糊成一样。现在按成因分开说，等审批时明确写
     "AI 已提交实施计划，正在等待你审批"。
  2. `renderBubbleStatusBar` 里 `phase === 'done'` 排在
     `running.status === 'running'` **之后** —— 终态到达时 activities 里常留着
     一条卡在 running 的记录（正是 `Plan` 工具），于是永远走不到 done 分支。
     现在四个终态（done/stopped/exhausted/error）统一提到 running 判断之前。
  3. `finishStream` 的"安全网" `_fixAllStuckBubbles()` 会把所有活跃状态**强制**
     刷成目标相位，包括正在等审批的气泡。现在跳过 `awaiting_plan`。
  4. 同一函数里 `state.activeMsg = null` 会丢掉待审批气泡的引用，导致用户点
     批准后无法清理状态。现在待审批时保留引用。
  - 新增 `awaiting_plan` 相位：状态栏显示「📋 等待你审批计划」+ 待审批徽标，
    区别于「回答完成」。

### 回归
- 新增 `tests/_test_plan_approval.py`（**34 项**）：三态语义、`/api/plan/pending`
  接口、端到端批准/拒绝/超时三条真实行为路径（真实调用 `_plan` + 真实回调，
  不是只做源码断言）。
- 更新 `tests/_test_plan_tristate.py` 的措辞断言以匹配新的 `None` 分支文案
  （语义更准了：原来把"超时"也算作"通道不支持"）。
- 前端构建戳 `v20260918v1` → `v20260918v2`（`index.html` 与 `app.bootstrap.js`
  的 `APP_VER` 必须同升，有测试守着）。

## [2026-09-18] 上下文预算死锁与记忆膨胀治理

这一轮修的是**同一个根因的两面**：项目记忆无限膨胀 → 把系统提示词撑大 →
固定开销超过上下文预算 → 压缩闸门每轮空转。三件事一起做才能收口。

### 修复
- **修复：固定开销超过预算时，压缩闸门每轮空转（白烧一次 LLM 摘要调用）**。
  实测某项目 `system prompt + 53 个工具 schema = 63,703 token`，而
  `agent.max_context_tokens = 36000` —— **固定开销本身就超预算**，于是不管用户
  发什么、历史多干净，`enforce_context_budget` 都必然判定超限，白跑一遍
  「老化 → 移除 → LLM 摘要」三级流程（摘要那步会真发一次 API，烧钱又拖慢），
  结果依然是 `overflow`。
  - 新增**死锁短路**：`overhead > budget` 时直接返回新动作名
    `overhead_exceeds_budget`，跳过全部压缩，并发一条写清原因的告警
    （指明该调 `agent.max_context_tokens` 还是该精简记忆/规则文件）。
  - 前端 trace 面板同步识别该动作（`固定开销超预算（已跳过压缩）`）。
  - 回归：`tests/_test_budget.py` 新增 7 项，含"**不再调用 LLM 摘要**"与
    "开销恰好等于预算时不短路"（边界不误伤）等反向用例。
- **修复：项目记忆无限膨胀，把系统提示词撑到 13.5 万字符**。实测某项目
  `.agentstudio/memory.json` 攒了 **135 条 `error_lessons`，其中 116 条其实是
  命令 stdout 和源码片段**被误当"错误经验"存下（例：`Error:: 596: } 597: try {
  598: fs.unlinkSync(...)`）——纯噪音，模型读不懂，却每次请求都重发一遍。
  根因两处，都已堵上：
  - **`loop.py` 的自动捕获只匹配输出内容，不看命令是否真失败**：旧代码是
    `if pat.lower() in out.lower()`，只要输出里**出现** `Error:` / `TypeError`
    字样就整段截 200 字符入库。而"读源码、打印 SQL、列目录"这些**正常**输出
    天然带这些词，于是全被当成错误经验。现在加了硬门槛：**命令必须真的失败**
    （`tool_status == "error"`）、输出长度需在合理区间、且只取尾部 15 行
    （报错在尾部，头部往往是命令本身回显）。
  - **`memory.increment_error_count` 用子串包含判重**：`a in b or b in a` 对
    微调过的同类错误完全失效，同一种错误反复入库。改为按**归一化骨架**比对
    （`_norm_err`：抹掉时间戳、数字、路径、十六进制地址、折叠空白），
    同类错误正确合并计数并更新 `count` / `last_seen`。
  - 新增两条硬上限，防止再次失控：`MAX_ERROR_LESSONS = 60`（超出淘汰最旧的
    自动记录）、`MAX_ERROR_TEXT_CHARS = 2000`（单条上限）。
  - 回归：`tests/_test_memory_growth.py`（13 项，含"真正不同的错误各自成条"
    与"_norm_err 抹掉数字"等反向用例）。
- **修复：`agent.max_context_tokens = 36000` 对当前项目明显过小且不自洽**。
  固定开销 63.7K > 预算 36K，闸门形同虚设。按"参数往大配但要能兜住"的原则
  调整为 **200000**，`history_compress_threshold` 同步从 16000 → 40000。
- **修复：小窗口模型档位会被过大的预算撑爆**。预算配到 200000 后，切到
  `groq-gptoss`（131K 窗口）这类档位时，进度条会显示"才 25%"而请求其实已被
  服务商拒绝 —— 指示条不诚实。新增 `providers.get_model_context_window()`：
  - 给 19 个模型槽位补 `context_window` 字段（来源：官方文档 + 各槽位 note 里
    已实测记录的值）。
  - `GET /api/tokens/count` 与 agent 循环的实际预算都取 `min(预算, 窗口)`，
    让指示条对当前档位永远诚实。
  - 回归：`tests/_test_budget.py` 新增 9 项窗口用例，含"大窗口档不被夹"
    （别拦过头）反向断言。

### 实测效果

以 `interview-assistant` 项目为例（截图里 `63.7K / 36.0K (100%)` 的那个场景）：

| 指标 | 修复前 | 修复后 |
|---|---|---|
| 系统提示词 | 135,249 字符（≈53K token） | 43,000 字符 |
| 固定开销 | **63,703 token** | **32,806 token**（-48%） |
| 预算上限 | 36,000 | 200,000 |
| 空会话占用 | `63.7K / 36.0K = 177%`（显示被夹到 100%） | `32.8K / 200.0K = 16.4%` |
| 每轮压缩行为 | 必然空转，可能白发一次 LLM 摘要 | 正常，不再误触发 |

记忆瘦身明细：`error_lessons` 135 → 11 条、`project_facts` 32 → 14 条
（19 条"第 N 次复核"快照合并为 1 条基线），正文字符 122,355 → 44,488（-63%），
并清掉 8 条 GBK 乱码条目（原文是 emoji/中文，被按 GBK 错读）。
**13 条有独立信息的条目一条未删**，关键事实（沙箱加固、LeetCode 判题、
MicroservicesLearn 样式、技术栈端口等）抽查全部保留。
原记忆目录已完整备份到 `.agentstudio.bak_20260918_222554/`，可随时回退。

### 新增
- **行内快速操作工具栏**：在代码编辑器中选中任意代码，选区上方自动弹出浮动工具栏，
  提供 5 个一键操作：💡 解释 / ⚡ 优化 / 🐛 修复 / 🧪 测试 / ✏️ 改改。
  - 前四个操作直接发送给 AI 执行（自动带上文件路径、语言类型、结构化 prompt）
  - 「改改」将选中代码填入输入框，用户补充修改要求后发送
  - 悬浮显示，超出编辑器边界自动调整位置，点击外部自动收起
- **终端 Debug 一键修复**：命令执行失败时终端顶部自动弹出红色提示条
  「检测到命令执行失败 · 🔧 让 AI 分析并修复」，点击后 AI 自动收集终端错误输出、
  定位原因并生成修复方案（走 diff 暂存区，用户确认后应用）。
  工具栏也常驻「🔧 修复」按钮，随时可手动触发。
- **Diff 逐块接受/拒绝（Hunk 级操作）**：diff 并排视图中，每个 hunk（@@ 行）
  悬浮显示「✓ 接受」「✕ 拒绝」按钮，可逐块审查和应用改动：
  - 接受某块：只标记状态（改动已在磁盘上），不影响其他块
  - 拒绝某块：从文件中回滚该块的改动，其余块保持不变
  - 已接受/已拒绝的 hunk 显示对应状态徽章，被拒绝的 hunk 内容变灰加删除线
  - 全部接受后整个 diff 标记为「已接受」，全部拒绝后标记为「已拒绝」并回滚文件
  - 后端基于原始内容 + 未拒绝 hunks 重新计算，保证结果永远正确
- **模型总台面板（🧩）**：顶栏新增 🧩 按钮打开模型总台，以网格卡片形式纵览全部模型，
  每张卡片显示价格、倍率、能力标签、配置状态、provider 与简要说明。功能包括：
  - 10 个筛选标签：全部 / 免费 / 便宜档 / 旗舰档 / 速度快 / 编码强 / Agent 强 /
    长上下文 / 需代理 / 仅单轮
  - 搜索框：支持模型名、model id、provider、note 全文搜索
  - 数量统计：实时显示当前筛选下的模型数
  - 一键切换：卡片悬浮显示「切换」按钮，当前使用中的模型高亮边框
- **模型选择器 UI 精简 + 悬浮详情**：
  - 下拉列表精简为「模型名 + 配置状态点（●已配置 / ○未配置）」，不再塞倍率和价格
  - 选择器右侧新增**信息条胶囊**，显示倍率 + 1-2 个最关键标签（如「旗舰档 · 仅单轮」）
  - 点击/悬浮信息条弹出**详情卡片**：模型名 + 底层 id + provider、参考价格（大字）+
    倍率说明、推荐场景、彩色能力标签（绿=好/紫=旗舰/蓝=信息/黄=警告/红=危险）、
    完整说明（从 note 读取，支持 **加粗** 渲染）
  - 输入框下方提示改为显示推荐场景：「下一条由 XX 处理 · 适合：YYY」
- **自动模型洞察系统**（`getModelInsights()`）：根据模型名、价格、note 自动推断：
  - 价格档位标签：免费 / 超便宜 / 性价比高 / 高端 / 旗舰档
  - 能力标签：速度快 / 强推理 / 编码强 / Agent 强 / 支持视觉 / 长上下文 / 超长上下文
  - 警告标签：需代理 / 偏慢 / Preview / 仅单轮
  - 推荐场景：日常主力 / 复杂推理 / 快速问答 / 多步骤 Agent / 代码编写调试 /
    长文档分析 / 零成本测试 等（最多 4 个）
- **用量面板悬浮详情**：每一行悬浮时右侧弹出小卡片，显示模型价格 + 能力标签。
- **Hunyuan Hy4-Preview 模型**：新增 `hy-4`（model=`hy4-preview`，
  端点 `https://tokenhub.tencentmaas.com/v1`，腾讯混元 2026-08 发布，
  770B 总参 / 49B 激活 / 1M 上下文 / 最大输出 64K）。
  官方价约 **$0.83 / $2.50** 每百万 token（¥6/¥18，按 7.2 汇率折算）。
  ⚠️ thinking 模型，**多轮第 2 轮必然 HTTP 400**，仅适合单轮任务；首 token 延迟
  较高易 timeout。需代理。
- **config.example.json 全面更新**：预置 19 档模型（api_key 均为空），
  包含最新的 Claude Fable 5.1/5、Grok 4.20、Groq 三档、Hunyuan Hy3/Hy4、
  智谱四档（GLM-5/4.5-Flash/4.7-Flash/4.6V-Flash/4.5-Air）等。

### 修正
- **修复：thinking 档模型的错误提示把用户推向另一个同样不可用的模型**（2026-09-18）。
  用户在**新会话**里发消息，看到「上下文超限」+「主模型失败」并排出现，以为一开口
  就把 36K 用满了。实测排查结论：**不是上下文超限**（该会话估算 ≈29K < 36K），
  真因是用户选的默认模型 `DeepSeek V4.1-Flash`（`id=deepseek`）属**推理(thinking)档**，
  要求把上一轮的 `reasoning_content` 原样回传，当前版本不支持 → **多轮必然失败**。
  更糟的是原错误提示写死推荐「智谱 GLM-4.5-Flash / GLM-4.5-Air，或 **DeepSeek
  V4.1-Flash**」——而 DeepSeek V4.1-Flash 自己就是 thinking 档，等于把用户从坑里
  推向另一个坑。
  - 提示文案改为**不点名任何具体型号**，只讲清原因并给出可操作指引
    （「请在模型选择器里换一个非 thinking 档的模型后重试」）。型号盘点随时在变，
    任何写死的推荐都会过期。
  - **绝不自动替换/降级用户的模型选择**（用户明确要求「用户用啥就用啥」）。
  - 新增 `is_reasoning_blocked()` 别名的实际接线：`GET /api/config` 会给被判定为
    thinking 档的槽位打 `reasoning_blocked: true`（active 档另给顶层
    `active_model_blocked`），前端据此在**下拉列表**加 `⚠️多轮不可用` 后缀、
    在**输入框下方提示条**显示醒目警告并明确写出「仅提示，不会自动切换」。
  - 回归：`tests/_test_reasoning_blocked_ui.py`（21 项，含"没有『因 blocked 而改
    `active_model_id`』的代码"这类反向用例）；`tests/_test_free_models.py` 的失效
    断言重写为"文案不点名任何具体型号"。
- **修复：上下文进度条与预算闸门都漏算"固定开销"，导致新会话显示 0%/偏低**。
  `_context_tokens()` 只统计 messages 的 content + tool_calls，**漏掉了每次请求都要
  重发的 system prompt + 工具 schema**（本项目实测 system ≈5.0K + 24 个工具
  schema ≈4.6K ≈ **9.6K**；个别项目 system prompt 更大，实测某项目达 135K 字符
  ≈53K token）。
  - 新增 `get_session_overhead(project_dir, config, tool_schemas)` 统一口径，
    `enforce_context_budget(..., overhead=)` 与 `GET /api/tokens/count` 共用；
    任何异常退化为 0，预算统计绝不拖垮主流程。
  - `_context_tokens` 拆出 `_messages_tokens`（纯 messages），overhead 默认 0，
    保证既有调用点与测试语义不变。
  - 前端 `handleUsage` 现在真的把真实 `prompt_tokens` 记进 `_ctxRealTokens`
    （此前**该变量从未被赋值**，`if (_ctxRealTokens > tokens)` 恒不成立），并作为
    `real_tokens` 传给后端取大者 —— 服务商返回值天然含 system + tools + 缓存命中，
    是最准的尺子。
  - 实测效果：本项目空会话从「1 token / 0%」变为「9566 token / 26.6%」；
    n=14 轮的会话旧口径看 28779（"安全"）而模型实收 38344（已超预算），
    新口径正确触发压缩。
  - 回归：`tests/_test_budget.py` 新增 8 项固定开销用例。
- **修复：测试文件在无 DOM 环境下崩溃**。`app.plan.js` 新增的全局变量写入直接用了
  `window`，而回归测试会在无 DOM 的 Node 里 eval 该文件 → `ReferenceError`。
  改为 `typeof window !== 'undefined' ? window : globalThis` 的兼容写法。
- **修复：`tests/_test_rate_ui.js` 长期红着（8 项失效断言）**。该测试断言的是
  **已被弃用的旧下拉设计**（「名字 + ●/○ + 免费 + `×倍数 · ¥单价` + `title` 悬停」），
  而现设计已把倍率/价格挪到信息条胶囊与详情卡，下拉只留状态标记。按现设计重写为
  23 项，并保留"**下拉不再内联 ×N / 价格 / title**"的反向用例，防止噪音被加回。
- **修复：balance-checker 技能自带测试的桩签名过期**。`_fake_get()` 未跟进
  production 新增的 `proxies=` 关键字参数 → `TypeError`，把真功能误判成 bug
  （33/7 → 40/0，技能总计 57/0）。
- **修复：详情卡定位导致页面伸缩的 bug**：原详情卡 DOM 在 `.model-switch-wrap` 外面，
  定位上下文错误，弹出时撑动整体布局。现已移入 wrap 内部，`position: absolute` +
  `relative` 正确嵌套，弹出完全脱离文档流；同时给 `#topbar` 加 `overflow: visible`
  防止详情卡被剪裁。
- **README 文档更新**：模型列表从 6 个扩充为 19 个（按档位分类）、配置示例从旧
  `main` 对象格式改为新的 `models` 数组格式、新增模型总台说明、多模型行补充
  模型总台与模型洞察能力、多模态行修正视觉模型名（Qwen-VL → GLM-4.6V-Flash）、
  目录结构补 balance-checker 技能。

### 移除
- **移除 Gemini 两档模型**（`gemini-flash-lite` / `gemini-flash`）：用户决定不接入
  Gemini。背景是**账号层被 Google 打了标记(flag)**——换新项目、新 key 实测仍 403，
  解法只剩绑定结算（会失去免费层配额）或换账号，不值得保留两档点了就报错的模型。
  同步清理：`agent/providers.py` 删掉 `_gemini_block_message()`、两类 Google 拒绝的
  正则与接线（`PERMISSION_DENIED`/`FAILED_PRECONDITION` 是通用 gRPC 状态，留着可能
  误伤其它服务商）；删除 `tests/_test_gemini_block.py`（26 项），清理
  `tests/_test_free_models.py` 中的 5 处 Gemini 段落。模型 **16 → 14 档**。
  诊断判据已留档备查：`GET /models` 200（key 有效）vs `generateContent` 403
  （仅生成被拒）对照即可判定账号/项目 flag。

### 新增
- **模型消耗倍率（下拉 / 徽标 / 命令面板都显示）**：模型选择列表原来只显示名字，
  看不出"这个模型比那个贵几倍"。现在每档后面直接标 `×N · $x/$y`，倍率 = 该档单价 ÷
  基准单价，基准在设置里可选（默认 DeepSeek Flash 记作 ×1.00x）。
  折算方式是**混合信号价**（75% 输入 + 25% 输出）而不是单看输入价 —— 推理模型的输出
  通常贵 3~4 倍，只看输入价会把它算得远比实际便宜。倍率随 `config.json` 里的单价自动
  计算，改价/换模型不用动代码；基准档被删或全部禁用时自动回退到"最便宜的在用模型"。
  设置页每个模型卡片也会显示该倍率（悬停看完整单价与算法说明）。
- **DeepSeek V4-Pro 档位**：新增 `deepseek-pro`（`deepseek-v4-pro`，V4-Pro-0813，
  1M 上下文、不支持图像输入），与 Flash 同一个 key，方便难任务时一键切换。
- **Grok 4.1 Fast 档位**（xAI OpenAI 兼容）：新增 `grok-4-20`（model=
  `grok-4.20-0309-non-reasoning`，端点 `https://api.x.ai/v1`，**2M 上下文**、官方价
  **$1.25 / $2.50** 每百万 token）。选 non-reasoning 档**避开智谱 thinking 档
  "必须回传 reasoning_content → 多轮 400"的同类坑**。需代理 `127.0.0.1:10808`。
  当前余额 $5 充值（用户在 console.x.ai 实充），按 1.5K tokens/对话 估算约可跑
  3 千轮；数据共享($150/月)不可逆且会把 prompt 拿去训练，**暂不开**。
  ⚠️ **模型 id 修正**：原本想用 `grok-4-1-fast`（$0.20/$0.50），但**实测该账号下
  `grok-4-1-fast` 不存在**——xAI 会**静默**把未知 model 路由到 `grok-4.3` 计费（极危险）。
  改用 `grok-4.20-0309-non-reasoning`（xAI 当前 non-reasoning 最新日期戳）。
  xAI model id 随版本变，**定期 `GET /v1/models` 实测**。

- **Claude Fable 5 / 5.1 档位**（Anthropic 旗舰，2026-09）：
  - 替换原 `claude`（claude-sonnet-4-5 已弃用）：改为 `claude-sonnet-5`、加 `proxy` 配置
  - 新增 `claude-fable-5-1`（Anthropic 当前公开版最强档，$10/$50、M 缓存读 $0.25）
  - 新增 `claude-fable-5`（5.1 前身，缓存读仍按原价，不推荐优先选）
  - **修关键 bug**：`agent/providers.py::_stream_anthropic` 调 `requests.post` **漏传 `proxies=`**
    ——即使 `cfg['proxy']` 配了也直接走默认（直连），**Anthropic 拒中国大陆 IP** 立即 403
    "Request not allowed"。本次在 `_chat_anthropic_once` 里读 `cfg.get('proxy')` 并 `_normalize_proxies()`
    取第一项非 None dict 传进去，与 `_stream_openai` 行为一致。实测走 proxy 10808 后 200
  - **判断关键误区**：2026 起 model id 是 `claude-sonnet-5` / `claude-opus-5`（不再是 4-5/4-8），
    Dashboard 显示这4 个模型才是当前可用的
- **Hunyuan Hy3 档位**（TokenHub 腾讯混元）：新增 `hy-3`（model=`hy3`，
  端点 `https://tokenhub.tencentmaas.com/v1`，**国内主站**，OpenAI 兼容）。
  ⚠️ **本档是 thinking 模型**（实测 `reasoning_tokens` 占比 ~80%，与智谱 4.7/4.6V 同坑），
  多轮对话第 2 轮必然 HTTP 400，**仅适合单轮任务**（翻译、摘要、一次性问答）。
  官方价 **$0.14 / $0.58** 每百万 token，TokenHub 注册即领免费体验包，按 1.5K tokens/对话
  估算可跑约 **5 万轮**。hy4-preview 同坑（thinking）+ 慢，已实测 timeout。需代理。
  ★ **关键排错**：之前 `tokenhub-intl.tencentcloudmaas.com`（国际版）一直 401，
  真实可用端点是国内主站 `tokenhub.tencentmaas.com`（不是 intl 也不是 cloud）。
  实测一次「用中文一句话自我介绍」→ reply「我是混元，是由腾讯开发的大模型。」

### 修正
- **DeepSeek 显示名写准**：原 `label` 写的是"DeepSeek V4"，但 `model` 字段是旧别名
  `deepseek-chat`，实测服务端返回的 `model` 是 `deepseek-flash` —— 即实际跑的是
  **V4.1 Flash**，名字容易让人误以为是 V4 通用版。现改名为 `DeepSeek V4.1-Flash`
  并把 `model` 显式写死为 `deepseek-flash`（不再依赖随时可能退役的旧别名）。
- **各模型单价校正 + 统一币种**：原来 `pricing.currency` 混着 CNY 和 USD，算倍率时
  必须猜汇率，把 ¥1.2 和 $1.2 当同一个数比就会得出完全错的结论。现全部统一为
  **USD/百万 token**（仍有 CNY 折算兜底，用户自己加 CNY 模型也不会算错）。
  同时校正了几处与官方价卡不符的单价：Kimi K2.7 Code 原填 ¥1.2/¥4.8（≈$0.17/$0.67）
  比实际 $0.95/$4 **低约 5 倍**（会误导用户以为它比 Flash 还便宜）；
  小米 MiMo-V2.5-Pro 原填 $1/$3 比实际 $0.435/$0.87 高约 2.3 倍。
  校正后倍率：Flash ×1.00 / MiMo ×2.07 / Pro ×3.77 / GLM-5 ×5.90 / Kimi ×6.52 /
  Qwen3-Max ×16.0 / Claude Sonnet ×22.9 / GLM-4.5-Flash 免费。
- **倍率计算单测** `tests/_test_model_rate.js`（23 项）：含跨币种折算的**非空转验证**
  —— 去掉汇率折算后 Kimi 倍率会从 ×6.52 跳到 ×46.97（正好差 7.2 倍，即汇率），
  测试能抓到；免费模型不被当作分母、基准 id 不存在时自动回退等边界均已覆盖。
- **接 DOM 的单测** `tests/_test_rate_ui.js`（16 项）：倍率函数单测全绿也不代表用户能
  看到 —— 上面那个测试是"抠纯函数"跑的，函数对了但没人调它照样白搭。这个测试把**真实
  的 `fillModelSelect`** 塞进 jsdom 实际调用一次，断言写进 `<option>` 里的真实文字，
  验证"倍率真的接到了下拉上"（对应教训：**接了 DOM 没有，必须单独测**）。

### 新增（免费档）
- **新增 7 个免费/低价档，作为"廉价帮手"**：定位是轻量任务（改写、翻译、分类、摘要）
  走免费档，难任务仍切回 DeepSeek / Claude，避免零成本档的限速拖慢主流程。
  - 国内（走已配置的智谱 key，无需新账号，实测已跑通）：
    `glm-4.7-flash`（GLM-4.7-Flash）、`glm-4.6v-flash`（GLM-4.6V-Flash，视觉）、
    `glm-4.5-air`（GLM-4.5-Air，**非免费**，$0.20/$1.10 的廉价低速档）
  - 国际（**待填 key**，均带 `proxy: http://127.0.0.1:10808`）：
    `openai/gpt-oss-120b` 与 `qwen/qwen3.8-27b`（Groq，30 RPM / 1000 RPD / 8K TPM）、
    `gemini-3.5-flash-lite` 与 `gemini-3.5-flash`（Google AI Studio，
    15 RPM / 1000 RPD / 1M 上下文）
  - 免费档单价写 0，倍率列显示 **"免费"**（而不是 `×0.00`），且**不参与基准价计算**
    —— 否则基准会被拉到 0，所有收费档都变成"无穷倍"。
- **免费档配置单测** `tests/_test_free_models.py`（82 项）：除配置完整性外，
  重点覆盖 ⑦**proxy 归属正确**（国际档必须带、国内档必须不带 —— 国内档走代理反而会
  连不上）与 ⑥`glm45-air` **未被误标免费**（曾经的真 bug：批量建模型的工厂函数硬编码
  单价为 0，把 $0.20/$1.10 的档标成了免费）。
  ⑨**国际档单价必须与官方一致**、⑩**label 不得含价格或"免费"字样**。

### 修正（国际档接入实测后，2026-09-16）
- **国际档单价全部修正 + 补一个真正便宜的档**：用户开 VPN 后实测链路，
  同时核对官方文档，发现上一版**把两个收费档误标成了"免费"**：
  | 档位 | 上一版（错） | 官方实际 |
  |---|---|---|
  | Groq `qwen/qwen3.8-27b` | 免费 | **$0.80/$4.00** |
  | Groq `openai/gpt-oss-120b` | 免费 | **$0.15/$0.60** |
  **Groq 根本没有"免费档"**，只有免费额度上限（30 RPM / 1000 RPD / 8K TPM），
  超出照常计费。标成"免费"会让倍率列显示"免费"、用户以为可以随便刷。
  顺带补上 **`openai/gpt-oss-20b`（$0.075/$0.30，1000 tok/s）** —— 它比
  GPT-OSS-120B 便宜一半、速度快一倍，是 Groq 侧真正适合当"廉价帮手"的档
  （倍率 ×0.50，**比 DeepSeek Flash 还便宜**）。
- **Gemini 免费额度写清**：`gemini-3.5-flash` 免费层**只有 20 次/天**，
  `gemini-3.5-flash-lite` 有 **500 次/天**（25 倍）。两者付款价都是 $0.30/$2.50，
  所以"免费层要用就用 Flash-Lite"，已写进 note。
- **label 统一去掉价格与"免费"字样**：`(免费)`、`(免费档)`、`($0.20/$1.10)` 这类后缀
  全清掉 —— "免费额度"和"完全免费"是两回事，写进名字会与倍率列打架。
  目前 label 只保留厂商标识 + 模型名 + 必要的**能力**标注（如 `(视觉)`）。
- **修复：工具定义里的自定义字段导致 Gemini 全部失败**（真 bug，实测挖出）。
  我们的 `TOOLS` 顶层带一个自定义字段 `"category"`（read/write/exec，供
  `workflow.py` 过滤只读工具）。它不是 OpenAI 规范字段，**OpenAI / DeepSeek 会忽略
  未知字段所以一直没暴露**，但 **Gemini 的 OpenAI 兼容层严格校验**，一旦挂上工具就：
  `400 Invalid JSON payload received. Unknown name "category" at 'tools[0]'`
  —— 意味着用户**就算填对了 Gemini 的 key，只要 agent 带工具就必然失败**。
  修法：在 `providers.py` 出网前统一裁剪（新增 `_sanitize_tools()`），
  只保留 `type` / `function`（function 内只留 `name`/`description`/`parameters`/`strict`），
  自定义元数据不外发；`TOOLS` 里的 `category` 原样保留供内部使用。
  ⚠️ 注意 `Memory` 工具有一个**合法的参数名叫 `category`**（记忆类别枚举），
  它必须保留 —— 测试里专门加了这条反向断言，防止"剥过头"。
  新增 `tests/_test_tool_sanitize.py`（23 项，含非空转验证：打回原形精确变红 2 项）。
  端到端复验：修复前 Gemini 报 `Unknown name "category"`，修复后降为
  `Missing or invalid Authorization header`（即纯 key 问题）。

### 实测（填入用户提供的国际档 key，2026-09-16）
- **Groq：key 生效，3 档全部真的在回话** ✅
  用用户提供的 Groq key 走本项目 `providers.chat()` 逐档实测，均正常返回正文
  （`你好，我是谁`），事件流完整（`text`/`usage`/`done` 齐全）：
  `groq-gptoss`（gpt-oss-120b）、`groq-gptoss-20b`（gpt-oss-20b）、
  `groq-qwen`（qwen3.8-27b）。国际档从"待填 key"转为**可用**。
- **Gemini：key 有效，但账号/项目被 Google 打了标记(flag)** ❌
  ⚠️ **本节结论曾出错并已更正**，更正后的完整证据链如下（同一 key、同一 IP）：

  | 请求 | 结果 | 含义 |
  |---|---|---|
  | `GET /v1beta/models?key=<真key>` | **200**，返回完整模型清单 | key 有效、鉴权与项目路由均正常 |
  | `GET /v1beta/models?key=<假key>` | `401 UNAUTHENTICATED` | 对照项，证明上面的 200 是真鉴权 |
  | `POST …:generateContent?key=<真key>`（原生） | `403 project has been denied access` | 仅"生成"被拒 |
  | `POST /v1beta/openai/chat/completions`（兼容） | `403` 同上 | 与原生**完全一致** |
  | `POST …:streamGenerateContent?alt=sse`（流式） | `403` 同上 | 同上 |
  | `GET /v1beta/models`（不带 key） | `403 Method doesn't allow unregistered callers` | 正常文案，说明 IP 未被网络层拦 |
  | `POST gemini-2.5-flash` | `404 no longer available to new users` | 正常退役文案，说明项目未被整体封禁 |

  **四条结论**：① key **有效**（能列出模型）；② **不是** `AQ.` 格式问题；
  ③ **不是** OpenAI 兼容层不兼容（原生与兼容表现一致，网络传闻不成立）；
  ④ **不是**出口 IP 被封（同一 IP 上 `GET /models` 返回 200、
  不带 key 也返回正常的鉴权类 403，且 Google 自家 `gen_204` 返回 204）。
  → 即 Google 官方所述：**账号/项目被 flag，服务在项目层被停用**。
  官方给出的免费层处置顺序：完成账号年龄验证 → 完成手机验证并开启两步验证(2SV)
  → 重试或重建 key → 仍不行则绑定结算账号/预付额度（会失去免费层配额）。
- **【更正】前一轮把根因误判为「出口 IP 是 Cloudflare WARP 被整段拒绝」**。
  该推断已作废：当时只看到 `models list` 的 `400 User location is not supported`
  就下了结论，且**没有交叉验证 `GET /models` 带真 key 会返回 200**。
  教训：**下"环境问题"结论前，必须先找到一个"同一环境下能成功"的对照组**
  （此处即"带真 key 列模型 = 200"），否则会把项目级 flag 误诊成网络/地区问题，
  进而让用户去白折腾代理节点。
- **改进：Google 拒绝时给可照做的中文提示**（`providers.py`）。
  新增 `_LOCATION_UNSUPPORTED_RE` / `_PROJECT_DENIED_RE` 与
  `_gemini_block_message()`，把两类拒绝翻译成中文说明，不再把一坨原始 JSON
  抛给用户。其中 denied 一类按官方答复写明"账号/项目被 flag"及四步处置顺序，
  **不再提"换代理节点"**（那是被证伪的旧结论）。
  **严格只匹配这两类**，401 无效凭据 / 限流 / 模型不存在等一律不碰。
  新增 `tests/_test_gemini_block.py`（26 项，含非空转验证：断开接线精确变红 3 项），
  其中**专门加了一条断言锁死"提示里不得再出现换代理节点"**，防止误诊结论回流。
- **Gemini 两档的 `note` 写入更正后的结论**，并加断言锁死 —— 防止以后有人把这个
  403 误判成"key 填错了"而去反复要新 key，或误判成"IP 被拒"而去白换节点。
- **两档状态**：`gemini-flash-lite` / `gemini-flash` 配置与代码均已就绪
  （key 已填、proxy 已配、工具字段已洗净）；**按官方四步处理账号后即可直接用**。

### 调研（Gemini 接入方式，2026-09-16）
- **`AQ.` 是 Google 新的 Auth Key 格式，不是账号异常**：2026 年 6 月 19 日起
  Gemini API 开始拒绝**未加限制**的旧式 Standard key（`AIza` 开头）；
  2026 年 9 月起 Standard key 整体停用。AI Studio 新建的 key 现在默认就是
  `AQ.`（Auth Key，绑定 GCP service account，权限粒度更细）。
- **网上流传的「`AQ.` key 在 OpenAI 兼容端点会被拒」在我们这里实测不成立**：
  有说法称兼容端点会返回 `400 Multiple authentication credentials received`
  或 `401 invalid_api_key`。我们实测原生端点与兼容端点返回**完全相同的 403**，
  因此该传闻**不能用来解释本次故障**（但**保留**走原生端点的备选方案，
  以备将来兼容层真的出问题时可切换）。
- **`GET /v1beta/models` 是判断「key 有效性」的利器**：它够轻、不耗生成额度，
  且能区分三种状态（200 = key 有效 / 401 = key 无效 / 400 location = IP 被限）。
  以后排查 Gemini 一律**先打这个接口**，再打 generateContent。
- **本项目配置的模型名已核对真实清单**：实测 key 可列出模型，其中
  `gemini-3.5-flash` 与 `gemini-3.5-flash-lite` **确实存在**（配置无误）；
  同时清单里已出现更新的 `gemini-3.6-flash` / `gemini-3.7-flash` /
  `gemini-3.8-flash`，将来可考虑升级档位。
  注意 `gemini-2.5-*` 系列已对新用户退役（返回 `404 no longer available to new users`）。

### 修正（免费档接入时发现）
- **国际档链路已实测打通（填 key 即用）**：用户开 VPN 后，用**假 key** 走本项目
  自己的 `providers.chat()` 打 4 个国际档，全部返回"KEY 无效"这类**业务层**错误，
  而非超时/连不上 —— 证明**代理配置正确、端点正确、填上真 key 就能用**。
  同时验证了国内档仍走直连正常（对照组）。
- **确认 `requests` 的默认 User-Agent 不会被 Cloudflare 挡**：实测发现完全不带
  `User-Agent` 的裸请求会被 Groq 的 Cloudflare 挡成 `403 error code: 1010`，
  但 `requests` 会自动补 `python-requests/x.y.z`，带任何 UA 都返回正常的 401 ——
  所以现有代码**无需改动**（这点必须实测，不能靠猜：`urllib` 裸请求确实 403）。
- **推理(thinking)档多轮必失败 → 加有界防护**：接入 `glm-4.6v-flash` 时端到端实测报
  `HTTP 400: The 'reasoning_content' in the thinking mode must be passed back to the API.`
  根因是 `agent/loop.py` 收到 `thinking` 事件时**只透传给前端、不累积进消息历史**，
  于是这类模型工具调用后第 2 轮必然 400。完整修法（在 loop 里累积 `reasoning_content`
  并原样回传）牵涉历史消息格式、上下文压缩与多 provider 兼容，风险较大，本轮**不做**；
  改为**有界防护**：识别该错误 → 把该模型 id 记进 `_REASONING_BLOCKED` 黑名单 →
  抛**可读中文提示**（告诉用户这是 thinking 档限制、并点名几个可替代的非 thinking 档），
  避免用户看到一串英文报错不知所以。
  识别用正则 `reasoning_content|thinking mode must be passed back`，测试里配了 **9 条
  反向用例**防误判（"访问量过大"、"Invalid API key"、"insufficient balance"、
  "reasoning effort is not supported" 等都**不能**被判成这一类）。
- **确认智谱过载能被现有退避兜住**：免费档最怕限速打爆流程。实测智谱"访问量过大"
  返回 **HTTP 429**（error code 1305），`agent/providers.py` 里既有的 429 指数退避
  （`_429_RETRY_DELAY = 3`、最多 3 次重试）能覆盖，**无需改代码**。测试里加断言锁住
  这段退避逻辑，防止将来被误删。
- **实测发现：两个"免费"档多轮不可用 → 已写进配置说明**（重要，避免踩坑）：
  用两轮对话实测（第 1 轮让模型记住 42、第 2 轮问它），结果是
  | 档位 | 单价 | 多轮 |
  |---|---|---|
  | `glm-4.5-flash` | 免费 | **正常**（当前最适合当常驻免费档） |
  | `glm-4.5-air` | $0.20/$1.10 | **正常**（正确答出 42） |
  | `glm-4.7-flash` | 免费 | **HTTP 400，不可用** |
  | `glm-4.6v-flash` | 免费 | **HTTP 400，不可用** |
  即：**"永久免费"不等于"能用多轮"**。GLM-4.7-Flash 虽是智谱当前最强免费档，
  但它含 thinking 输出，第二轮带上历史就触发 `reasoning_content` 回传要求而 400。
  这直接推翻了上一版配置 note 里"优先用 4.7-Flash、它被限流时退回 4.5-Flash"的
  表述 —— **那句话是错的，已改写**：现在 4.5-Flash 标为"最适合当常驻免费档"，
  4.7-Flash / 4.6V-Flash 明确标注"只适合单轮"。测试第 8 节把这个结论锁住，
  并断言错误提示里**不得**再出现"例如…GLM-4.7-Flash"这种自相矛盾的推荐。

- **无人值守权限模式（`permission_mode="unattended"`）**：面向"晚上挂机跑长任务，
  人不在电脑前"的场景。此前只有 `ask`（写文件/命令前弹窗）和 `auto`（自动放行），
  但两者都受 `confirm_destructive` 约束 —— 删除文件、`rm -rf`、`git reset --hard`
  这类操作在任何模式下都要弹窗，而睡觉时没人点，任务就卡在等授权直到天亮。
  现在 `unattended` 把**一切操作都自动放行**，只在最后留一道安全兜底
  `_is_catastrophic`：硬拦"删整个盘 / 格式化 / 加密覆盖"这类**没有回滚余地**的操作
  （`rm -rf /`、`rm -rf ~`、`rm -rf C:\`、`format C:`、`mkfs`、`diskpart`、`cipher /w`、
  `dd of=/dev/...`、`del /s /q C:\` 等），命中即拒绝并把原因喂给模型让它换更小范围的
  做法。项目内的 `rm -rf node_modules`、`git reset --hard` 等仍照常执行 —— 它们有
  checkpoint / git 兜底，正是挂机时需要的。
  该模式下的**成本上限也不再打断任务**：到 `max_cost_per_run` 只发一条通知说明已超限
  但仍继续（真正的刹车交给余额阈值），因为夜里停了等于白跑一半。
  设置页权限模式新增第三档选项。新增 78 项单测（含 5 项非空转验证：把实现逐一打回
  原形，测试分别精确变红，还原即全绿）。
- **余额实时监控（任务运行中也会刹车）**：此前 `balance_threshold` 只在**发送消息前**
  查一次，任务一旦跑起来就没人管了，可能挂机跑一夜把余额烧穿。现在 agent 循环**每轮**
  复查一次余额（走 `query_balance_cached` 的 20s 缓存 + 额外 30s 节流，不会打爆服务商
  接口），低于阈值即**停下当前任务**并提醒充值；同一个阈值区间内**只提醒一次**，
  充值回到阈值以上后自动解除、下次再跌破会再提醒 —— 解决用户反馈的"一直警告、
  一直截断任务"。查询失败/不支持余额接口时**不误判**（宁可放过，不能因为接口挂了就把
  任务停掉）。
- **手机侧可放开操作权限 + `/项目` 切换工作目录**：此前桥接把 `project_dir` 写死成
  构造时的 `server.default_project_dir`，手机上既改不了目录，破坏性操作也一律被拒
  （微信里没有确认弹窗，出于安全默认全挡）。现在两道口子都由用户显式控制：
  - **`open_destructive`（默认 `false`）**：开启后放行删除文件 / `rm -rf` 等破坏性操作。
    开启时**敏感目录黑名单是最后一道兜底**，命中即拒并记账 —— 覆盖 `%SystemRoot%`、
    `Program Files`、`ProgramData`、自启动目录（`Startup`）、以及 **本程序自身的
    `config.json` / `data` / `.state`**（改坏了服务起不来，且没法从手机侧补救）。
    额外目录可用环境变量 `AGENTSTUDIO_WECHAT_SENSITIVE_DIRS` 追加。
    黑名单刻意**不**整片拉黑 `%LOCALAPPDATA%`：太宽会把用户放在 AppData 下的正常项目
    一起挡住（实测踩到：本机 `tempfile` 就在那下面，导致所有"应放行"用例被误拦）。
  - **`/项目` 指令**：`/项目` 列出可选项目（带序号、标出当前项）；`/项目 2` 按序号切换；
    `/项目 C:\路径` 直接切到某绝对路径。切换结果**写回会话文件**的 `project_dir`，
    因此多轮保持、本机列表里也能看出这条会话属于哪个项目。该指令在**进入 agent 之前**
    被拦下 —— 它是一条控制指令，递给模型只会白烧一轮 token，模型也无权改自己的目录。
    每轮真正干活时用**会话自己的** `project_dir`（`_conv_project_dir`，目录已被删则回退
    到默认目录），而不是构造期的固定值。
  - 设置页新增「是否放开破坏性操作」状态行 + 开关（带二次确认）+ 「手机侧可切换的项目」
    列表（可增删，保存时按目录是否存在过滤）。
  - 安全细节：布尔开关**严格解析**，不用 `bool()` —— `bool("false") == True`，而配置
    文件是手改的、前端也可能序列化出错，朝 True 误判等于悄悄打开删文件权限且不可逆。
    新增 17 项桥接单测 + 9 项接口单测 + 30 项设置页结构/交互断言（jsdom 真点开关，
    断言请求体确实带上了 `open_destructive`）；四个功能路径均做过**非空转验证**
    （把实现打回原形，测试分别变红，还原后全绿）。

### 修复
- **手机侧的计划被误报成"用户拒绝"，害 agent 白转两轮**：`plan_callback` 只有
  `True/False` 两态，表达不了「这条通道压根没有审批弹窗」这个第三种情况。手机微信侧
  没有弹窗，桥接层只能返回 `False`，`tools.py` 就写出「❌ 计划被用户拒绝。请根据用户
  反馈调整方案后重新提交」。agent 信以为真，以为是方案内容不合意，**重做了一版更深度
  的计划再提交、又被秒拒**，两轮 token 全部烧在空转上，最后才转而向用户提问
  （2026-09-16 用户从手机侧实际踩到，截图里连着两条 `[Plan] ❌`）。
  现在 `plan_callback` 支持**三态**：`True`=批准 / `False`=用户主动拒绝 /
  **`None`=通道无审批能力**（`wechat_bridge._safe_plan` 改为返回 `None`）。
  文案与行动指令三者各不相同，`None` 时会明确告诉 agent「这不是用户拒绝，是通道看不到
  计划」并**禁止再重复提交计划**，让它改为直接执行或直接提问。同时该路径会记一条
  `denial` 并触发 `on_plan_submitted` 回调，服务端把它转成一条浏览器通知 —— 否则手机上
  提交过的计划在电脑端完全无痕。新增 5 项 `tools._plan` 三态单测（含"三态文案必须两两
  不同"的防退化断言）+ 3 项桥接单测；三条改动路径均做过非空转验证（各自打回原形后测试
  精确变红，还原即全绿）。
- **手机侧只看到回答、看不到自己的提问**：微信里 AI 的回答常被拆成多条 1800 字上限的
  长消息发出，用户往上翻几屏就分不清这段在答哪一句（2026-09-16 用户反馈"怎么看不到我的
  提问，只有回答"）。现在回复最前面加一行引用 `「用户原话」` + 分隔线，超过 60 字截断
  加省略号。新增 2 项桥接单测锁定「必须回显、且置于正文之前、超长必须截断」。
- **点了会话列表里的对话框却不显示内容**：手机侧（企业微信）会话固定挂在
  `server.default_project_dir` 名下。用户只要在界面上把项目切到别处，这个列表就查不到
  它 —— 表现为「手机上刚聊完，电脑列表里空空如也」或「点了没反应」。现在列表额外查
  `GET /api/conversations?scope=all`（只带 `via=="wechat"` 的会话，不混入其它项目的普通
  对话），按 id 去重后并入并一起排序；点开跨项目会话时会**提示**已切换项目并刷新左侧文件树
  （不再静默改路径让人以为点错）。新增 9 项结构断言 + 6 项真 DOM 断言（jsdom 里真点一次，
  断言消息行真的渲染出来）；已验证该测试能抓住旧逻辑（旧代码 59 通过 / 7 失败，
  列表渲染为 `没有匹配的对话`）。`tests/_test_conv_path_key.py` 同时补了 `scope=all`
  的端到端用例（16 项）。
- **手机侧跑完要手动刷新页面才看到（改为自动推送）**：桥接跑完只落盘、**不通知浏览器**，
  于是本机会话列表不会自己更新，用户必须手动刷页面。现在桥接跑完通过服务端已有的 SSE
  通道（`GET /api/notifications`）推一条 `background_done`，前端 `handleBackgroundDone`
  立刻 `refreshConvList()` 并弹「📱 手机（企业微信）跑完了：…」。推送**在落盘之后**发出，
  避免前端收到通知去拉会话却读到旧内容。跨项目的情况（会话不属于当前选中的项目目录）
  由 `announcePhoneConversation` 按 id 单独取回并询问是否切换查看。
- **会话列表按 `project_dir` 字符串硬比较，路径写法不同就整条漏掉**：`list_conversations`
  原先用 `==` 比较项目目录，而会话文件里的路径可能来自不同来源（分隔符 / 大小写 /
  尾斜杠不一致，如 `C:/a/b` vs `C:\a\b`），一旦不一致该会话就从列表里**静默消失**，
  表现为"聊过的东西不见了"。现按归一键比较（统一分隔符 + 去尾斜杠 + Windows 忽略
  大小写）。新增 `tests/_test_conv_path_key.py`（11 项，并已验证该测试能抓住旧逻辑：
  旧代码返回 0 条、新代码返回 1 条）。
- **微信侧对话在本机看不到（"像另一个进程"）**：桥接跑完的产出原先**没有写回会话
  文件**，导致手机聊完、本机 UI 里会话只有标题、`messages` 全空 —— 用户完全无从
  确认手机那边到底干了什么。现在桥接持有 `save_conv` 落盘钩子，产出**以磁盘最新
  内容为底追加**（不覆盖前台并发轮次），并给会话打 `via: "wechat"` 标记；会话列表
  据此显示 **`手机`** 来源标。新增 4 项单测（落盘 / 追加不覆盖 / 拦截记账 /
  无钩子不抛错）。
- **工具被静默拦下导致模型"编答案"**：`allow_tools` 开启后，删文件等破坏性操作
  （`force=True`）本就会被拒，但拦截**没有任何记录**，agent 拿不到工具结果只能
  凭上下文编一个像模像样的回答。现在被拦下的调用连同原因记入 `denials`，并在
  `/api/wechat/status` 暴露，便于排查"为什么它说没干活"。

### 新增
- **📱 微信助手（用手机远程指挥本机 agent）**：把"消息进出"抽象成
  `MessageBackend` 接口（`agent/wechat_backend.py`），agent 内核 **100% 复用**
  `run_agent`，换通道只改一个配置项。**默认通道为企业微信「智能机器人」官方
  长连接**（`backend: "wecom"`，走 `wss://openws.work.weixin.qq.com` + 官方
  SDK，**零封号风险**、无需公网 IP）；另备 `wxauto`（驱动本机已登录微信，
  实测微信 4.1.12+ 因聊天区改为自绘已失效）与 `gewechat`（iPad 协议，
  **有封号风险**，仅建议备用号）。桥接层 `agent/wechat_bridge.py` +
  `wechat_session.py` 负责去重 / 限流 / 白名单（**白名单为空 = 完全封闭**）/
  长消息切分（≤1800 字节）；`allow_tools` 默认 **关**（只回文字建议、不动手）。
  接入设置页 `static/wechat_setup.html`，完整步骤见
  [WECHAT_SETUP.md](WECHAT_SETUP.md)。
- **🔗 WebFetch 增强（Jina Reader 兜底）**：`_webfetch` 直连抓取失败（JS 壳 /
  空正文 / 网络异常）时自动回退到 `https://r.jina.ai/<url>`（免费、keyless），
  显著提升付费墙 / 反爬 / JS 渲染页的正文提取成功率。新增单测
  `tests/_test_webfetch.py`（7 项，全程 mock 不触网）。
### 移除
- **🖥 删除内置浏览器**：可交互实时浏览面板（侧车 `agent/browser_host.js` +
  后端 `/api/browser/*`）技术尚不成熟、卡顿明显，而联网搜索（WebSearch）+
  WebFetch（含 Jina Reader 兜底）已能平替其"取信息"用途，故整体移除。预览改为
  **一律 iframe 直出**：本地 dev server 优先内嵌，外站探测 `X-Frame-Options` /
  `frame-ancestors` 后内嵌，嵌不进时前端提示用「在浏览器打开」按钮（新标签页
  打开）。相关测试 `_test_browser_view.py` 一并移除。前端构建戳升到 `v20260915v47`。
### 新增
- **⏰ 定时任务模块**：⚡ 任务面板新增"定时任务"区，到点自动干活。两类任务：
  🤖 AI 任务（到点把提示词发给指定模型，结果落成新会话并通知）与
  ⌨ 命令任务（到点本地执行一条命令，输出存档）。计划支持"每隔 N 分钟"
  与"每天 HH:MM"。管理界面：新建/编辑/启停（点徽标）/立即运行/查看最近
  20 条运行历史/删除。底层复用既有 automation 调度器并升级：上次触发时间
  持久化到 `data/automation_state.json`（重启不重复触发），运行历史存
  `data/automation_history.json`。后端纯逻辑拆分 `agent/automation_store.py`
  （校验/到点判断/存储，34 项单测）。
- **🌿 分叉对话内嵌说明**：分叉按钮 tooltip 写清用途；首次点击弹一次说明
  （localStorage 记住）；欢迎页"还没发现"区新增分叉卡片。
- **⚡ 自定义命令进输入框补全**：输入 `/` 的自动补全现在合并工具箱里创建的
  自定义斜杠命令（重名内置优先），新建/编辑/删除后即时刷新。
- **🔀 Git 大预览悬浮窗**：diff/命令输出/常用命令参考不再用全屏遮罩，改为
  无遮罩悬浮窗——可拖标题栏、拉角调大小，边看边输入。常用命令参考改为
  工具栏 📖 按钮打开大面板（22 条命令分四组，点命令直接填入输入框）。

### 新增
- **🔀 Git 工作台（v42）**：右侧面板新增独立「Git」标签页，替换原先藏在文件
  面板里的只读状态视图。功能：分支/上游/领先落后一览；改动列表一键暂存/
  取消暂存、单文件 diff 查看；提交框（Enter 直接提交，未配置身份时自动用
  临时身份）；提交历史；⬆ 推送（首次自动 -u 建立上游跟踪）/⬇ 拉取；
  **自由 git 命令行**——任何 git 命令即输即执行，输出区回显。安全闸门：
  拒绝交互式/图形命令（commit 必须带 -m、add -p、rebase -i、mergetool 等），
  危险操作（--force/--hard/clean/filter-branch/删远端分支）先弹确认。
  非 git 目录给「初始化仓库」按钮。后端 `agent/gitpanel.py`（GIT_TERMINAL_PROMPT=0
  防认证挂死、quotepath=false 中文文件名原样显示）；测试 `tests/_test_git_panel.py`
  43 项（临时真实仓库 + 闸门纯桩测，不含网络操作）。

### 修复
- **工作流「查看」点击无反应**：运行详情弹窗从未被真正打开——`openWfRunById`
  填好了标题与内容但漏调 `openModal`，点「查看」只是后台拿了数据、界面毫无反应。
  补上打开弹窗；`_test_workflow.py` 新增源码级断言（openModal/防连点/快照/轮询
  自停）41→46 项，防止回归。
- **工具面板滚动条（v42）**：右侧工具面板的标签页视图此前 `overflow: hidden`，
  内容超高时「最近运行」/流水线列表直接被截断且无法滚动。改为纵向可滚动，
  MCP / 工作流 / 技能等全部标签页内容超高一律可滚到底。
- **「查看」运行记录更稳**：① 运行记录内嵌步骤结构快照（`workflow_steps`），
  回放少一次 `/api/workflows` 请求，且工作流被删除后历史运行仍可完整渲染；
  ② 「查看」防连点（在途请求期间忽略重复点击）；③ 运行进度轮询连续 3 次
  网络失败自动停止并在标题栏提示"连接已断开"，不再无限重试打死端口；
  ④ 服务未运行时「查看」报错给出可操作提示（刷新页面 / 重跑 start.bat），
  不再只甩一句 Failed to fetch。老运行记录无快照自动走旧回退路径，兼容。

### 新增
- **🆕 陈旧版本自检（v46，治「刷新了没用」）**：页面被浏览器缓存住时，用户
  根本看不出自己跑的是旧代码，只会觉得"改了没生效"。现在前端启动会拿自己的
  版本号去比服务端（新增 `GET /api/version`，从 app.js 读 `APP_VER`，10s
  缓存），不一致就在顶部挂一条黄横幅「检测到新版本 X（当前还是 Y）—— 点这里
  刷新」，点击走带 cache-buster 的 `location.replace`，确保取到新页面；
  服务刚重启首次打不通会 8 秒后重试一次。
- **🎬 内置浏览器改「跟拍模式」（v45，默认不再持续推流）**〔**注：该内置浏览器
  已在后续版本整体移除，见上方「移除」条目；本条仅作历史记录**〕：内置浏览器定位改
  为**主要给 agent 查信息**。此前默认 CDP screencast 连续推流 ~25fps，又卡又
  烧 CPU——但持续推流并不是业界做法：微软官方 Playwright MCP 默认只按需取
  accessibility 快照/截图。现在默认 **ondemand（跟拍）**：每 700ms 探一次，
  页面**有变化才推一帧**；用户手动操作（点击/输入/滚动/导航）后立即补一帧；
  没人看面板时不探（零开销）。想看连续动画/视频时点工具栏 **🎬** 切「实时」
  （恢复 screencast）。实测：静止 5 秒 0 帧、滚动 1 帧、导航 1 帧（原先
  5 秒约 125 帧）；agent 通过 CDP 直接操作也能被跟拍到（共享同一页面）。
  侧车新增 `POST /mode`、`POST /refresh`，`/info` 上报 `stream_mode`；
  后端 `GET|POST /api/browser/mode` + `POST /api/browser/refresh`。
- **⚡ 预览本地优先：iframe 直出（v44，对标 Cursor 的预览体验）**〔**注：其中
  "外站被拒绝时兜底到内置浏览器"已随内置浏览器一并移除，现改为提示用
  「在浏览器打开」按钮新标签页打开；iframe 直出本身仍是现行行为**〕：内置浏览器
  是 CDP 推流（上限 ~25fps），看本地 dev server 明显掉帧。现在预览面板改
  **自动选通道**：本地地址（localhost / 127.* / 内网 / *.local）**零延迟直出
  iframe**（浏览器原生渲染，60fps、文字清晰、能滚能填表，一个网络请求都不多发）；
  外站才去预检响应头，允许被嵌入就照样 iframe，**被拒绝才兜底到内置浏览器**
  并提示原因（2026 年实测约 52% 的外站会拒绝嵌入，所以兜底是常态不是边缘）。
  判定严格按规范：CSP `frame-ancestors` 存在时**忽略** `X-Frame-Options`、
  `Report-Only` 不生效、`ALLOW-FROM` 已被现代浏览器废弃（等价于没设）、
  `SAMEORIGIN`/`'self'` 对我们算拒绝。新增 `GET /api/preview/probe`（60s 缓存、
  本地顺带探端口是否通，服务没起会提示）。反向也做了兜底：在内置浏览器里打开
  本地地址时，工具栏下方出现一条提示，一键切回更快的网页预览。
  判定逻辑 `agent/preview_route.py`（纯函数），测试
  `tests/_test_preview_route.py`（72 项）。
- **📊 用量面板显示联网搜索剩余额度**：📊 用量面板顶部新增一行
  「🔍 联网搜索 <后端> · 剩 N 次」，副行显示「已用 X / Y 次（本月）」
  与控制台链接；剩余 ≤50 次标红、用量 ≥80% 标黄。数据源为新增的
  `GET /api/search/usage`（Tavily 实时查 `/usage`，60s 缓存）；未配置
  付费/有额度的后端（如免 key 的 Bing）自动不显示该行，不打扰。
- **🔍 联网搜索多后端（免 key 开箱可用）**：`_websearch` 重写为多 provider
  适配器——`auto`（有 key 用 Tavily，否则免 key Bing RSS，实测国内可用）、
  可选 `bing` / `duckduckgo` / `tavily` / `brave`，失败自动按链回退。
  此前只有 Tavily 一种、不填 key 就完全搜不了（连"先查最佳实践"铁律都
  落不了地）。设置面板新增"后端"下拉持久化 `search.provider`。
  测试 `tests/_test_websearch_providers.py`。
- **🖥 内置浏览器可交互升级（对标远程浏览器 UI / Playwright MCP）**：
  ① 画面从 MJPEG `<img>` 轮询改为**二进制帧流 + `<canvas>`**，前端
  **直连侧车 8777**（绕开 Flask 中转），latest-frame 策略丢中间帧，
  约 25fps；② 地址栏直接输入文字即搜索（默认 Bing，非 URL 自动兜底），
  回车忽略中文输入法组合态；③ **页面内可直接打字**（隐藏 input 承接
  IME，组合结束/粘贴才转发），底部键入行已删除；④ 拖拽走新 `/drag`
  端点（24 步插值），滑块验证码能拖了；⑤ 移动端/桌面端双 context
  自动切换（390×844 + `isMobile` + 手机 UA），解决百度等站按桌面 UA
  返回 500px 固定宽导致右侧被裁；⑥ 推流分辨率 820→1600×1700、质量
  55→65，画面不再糊；⑦ 重连时强制失效并重新对齐视口，修掉侧车重启后
  前端仍按旧尺寸放大导致的"巨大缩放"。
- **🪄 工作流（v41，对标 Dify/n8n 的本地轻量版）**：工具面板新增「工作流」标签页。
  把多步 agent 任务固化成流水线：步骤 = 提示词模板 + 模型 + 工具权限（全部/只读/
  无）+ 依赖（DAG），无依赖的步骤自动并行（≤4 线程，与主循环并发纪律一致）；
  提示词可引用 `{{input}}`（运行变量）与 `{{步骤ID.output}}`（上游输出）；
  `when` 条件可跳过步骤（如 `{{s1.ok}} == false`）。每步最多轮数复用 SubAgent
  三档（fast 5 / standard 12 / deep 25），失败即停（可按步关闭），每步输入/
  输出落盘 `.agentstudio/workflow_runs/` 可回放。UI：步骤卡片编辑器 + 可拖拽
  节点画布（SVG 连线按运行状态着色）+ 运行进度 2s 轮询 + 手动中止。
  引擎 `agent/workflow.py`；API `/api/workflows*`；测试 `tests/_test_workflow.py`
  （39 项，fake LLM 不打真实接口）。
- **MCP 面板用法说明（用户可见）**：MCP 标签页顶部新增「怎么用 MCP」三步指引
  （怎么填命令/参数 → 怎么看连接状态 → 回对话直接说人话触发），添加弹窗补
  Python 本地服务器的填写示例；「工具列表」拿到空结果时不再弹空白框，改为
  给出常见原因与下一步建议。版本号 v20260915v39 → v40。
- **编辑器 FIM 补全（对标 Cursor Tab 的中段填空）**：编辑器内 Tab 补全从
  "纯续写"升级为 **FIM（fill-in-the-middle）**——光标前文 + 光标后文一并
  发给模型，由模型填中段。光标停在函数中间时质量显著提升（纯续写会把
  后半段代码重复一遍）。DeepSeek 自动走官方 `/beta/completions` 端点
  （base_url 带 `/v1` 会自动剥掉）；其它 provider 可在 config 设
  `tab_complete.fim: "on"` 强制走通用 `/completions`，默认 `"auto"` 仅
  DeepSeek 启用、`"off"` 关闭。FIM 失败（非 200 / 空响应）自动回退原
  chat 续写路径，用户无感。聊天输入框补全（无后文场景）行为不变。
  测试：`tests/_test_fim.py`（19 项，本地假服务商端到端）+
  `tests/_test_fim_editor.js`（10 项，ghost 请求体带 suffix）。
- **api_key 掩码（局域网安全）**：`GET /api/config` 不再明文返回各模型的
  api_key，非空 key 一律以 `$masked$***末4位` 形式下发；设置保存时前端
  原样传回的掩码值会自动还原为磁盘上的真实值，用户完全无感。改 key /
  清空 key / 新增槽位照常生效；models 数组按 `id` 匹配还原（顺序被打乱
  也不会张冠李戴），找不到对应旧值的掩码一律丢弃、绝不落盘。
  此前一旦把 host 改成 `0.0.0.0` 放行局域网，所有 key 等于裸奔。
- **中止标记按轮次（turn）隔离**：修复多标签页打开同一会话时互相干扰——
  旧实现 ABORT 按会话 id 记一个布尔值，B 标签点"停止"会误中止 A 标签
  正在流式输出的回答，B 发新消息复位标记又会弄丢 A 的中止请求。现在
  每轮生成唯一 `turn_id` 随 `conv_created` 下发，前端停止时带回、只停
  自己这轮；不带 turn_id 的旧请求仍会停掉该会话全部活跃轮次（含后台
  任务，兼容旧语义）。后台任务也纳入 turn 登记，转后台 / 余额拦截等
  分支均正确清理，`ACTIVE_TURNS`/`ABORT` 不再泄漏。
- **编辑器内 Tab 补全（ghost text）**：内置代码编辑器现在也支持行内补全
  虚影——停顿 0.8 秒后按光标前文请求补全，灰色斜体显示在光标后，
  **Tab 接受 / Esc 取消 / 继续输入消失**。与聊天输入框共用
  `tab_complete` 开关与接口；只显示第一行、插入所见内容（所见即所得）。
- **兼容 AGENTS.md**：项目根目录的 `AGENTS.md`（Codex/Cursor 等工具的
  通用规则文件）现在会自动进入系统提示词的「项目规则」区，与
  `.agentstudio/rules/*.md` 并存（AGENTS.md 在前）；超 24000 字符自动
  截断保护上下文。
- **上下文占用指示**：输入框下方常驻「上下文 ≈X / Y (Z%)」指示条。
  修了三个老问题：① 估算对中文严重低估（原 chars/4，中文对话低估
  4~8 倍，改为 CJK 感知 0.7 token/字）；② 上限改读 `agent.max_context_tokens`
  （与 agent 循环的预算同源；旧代码读从未存在过的 `models[].max_context`，
  永远显示 200K）；③ 原先只在打字时刷新，现在回合结束、切换/新建会话
  都会刷新，且用最近一次请求的**真实** prompt_tokens（含 system+工具
  schema，比字符估算准）取大者显示。>60% 变黄、>80% 变红。
- **自动代码审查默认开启**：本轮对话中应主人要求打开
  `agent.auto_code_review`（设置面板可随时关）。

### 修复
- **★ SubAgent / 工作流步骤的工具调用从未生效（事件键名读错）**：`providers.chat`
  发出的工具调用事件是 `{"type":"tool_calls","calls":[...]}`（键名 `calls`，与主循环
  一致），但 SubAgent 的 mini 循环和工作流引擎都在读 `ev["tool_calls"]`——永远拿到
  空列表，子 agent 只会"空谈"不干活。同时补上 calls 条目的归一化
  （`{id, function:{name, arguments:JSON串}}` → API 标准形状，arguments 反序列化，
  assistant 消息补 `type:"function"`）。工作流系统提示同步加固：无工具步骤明确
  "输出即交付物、禁止 DSML/调用标记"，调查型步骤禁止无事实支撑的总结。
  首个受害者表现：工作流调查步骤一轮就输出"我将开始阅读…"便草草收场。
- **MCP stdio 编码钉死 UTF-8**：`run_with_log.py` 给服务注入的
  `PYTHONIOENCODING=utf-8` 会被 MCP 子进程继承，而客户端 Popen 默认按
  系统 ANSI（cp936）读管道——含中文的 `tools/list` 响应解码失败后被
  `json.loads` 静默吞掉，10 秒超时返回空工具列表（`initialize` 纯 ASCII
  所以显示"已连接"，极具迷惑性）。现在 stdio 子进程两端显式 UTF-8
  （MCP 规范即 UTF-8），并补一个排空 stderr 的守护线程，防止话痨型
  服务器（如 npx 下载进度）撑满管道缓冲区导致整体卡死。
  测试：`tests/_test_mcp_transport.py` 新增第 8 节真实子进程回归（48 项）。
- **配置读取失败不再静默丢设置**：`config.json` 损坏时（JSON 语法错误/
  被写坏），此前静默回退默认值——用户表现为"设置全没了"且后续保存会把
  原文件彻底覆盖。现在：① 坏文件自动改名隔离为 `config.json.bad-<时间戳>`
  （内容未动，可手工抢救），同秒多次损坏也不会互相覆盖；② 界面顶部弹
  红色横幅明确告知"配置读取失败，正在使用默认配置"，错误详情一并展示
  （BOM 容忍此前已修，本次补上测试防回归）。
- **聊天消息支持 Markdown 表格渲染**：表格带主题一致样式（表头底色、
  细边框、可横向滚动），悬浮右上角出现 **📋 复制按钮**，导出 TSV 格式，
  粘贴进 Excel/WPS 直接分列成表。
- **表格跨块续接**：模型经常在表格中途插入工具调用（表头写一半 → 工具 →
  表格后半），各文本片段此前独立渲染导致表格被劈碎、露出一行行裸管道符。
  现在渲染前会把「没写完的表格」与后续片段开头的「表格续行」拼回一块，
  支持表头+分隔行、孤表头等多种切分位置，代码块内的竖线不误判，
  后续片段若开启的是另一张新表格则不会被误并。
- **自定义余额查询接口**：没有内置余额 API 的模型（OpenAI / Claude /
  Qwen / GLM 等）现在可以在设置 → 模型卡片 →「自定义余额查询（可选）」
  里自己填查询端点：`balance_url`（完整 GET 地址）+ `balance_path`
  （余额在响应 JSON 里的点分路径，数字段表示数组下标，如
  `data.available_balance` 或 `balance_infos.0.total_balance`）+
  `balance_currency`（默认 CNY）。默认 Bearer 认证，填好后余额面板、
  发送前余额检查、balance-checker 技能全部自动生效（单一来源，
  技能脚本无需改动）。
  认证方式可选：`bearer`（默认）/ `raw`（Authorization 直接放 key，
  智谱大陆站风格）/ `none`（不带认证头）；`balance_headers` 可填附加
  请求头 JSON（值里可用 `{{api_key}}` 代指该模型 Key），Claude Admin
  API 的 `x-api-key`、MiMo 控制台的 `Cookie` 等都放这里。
- 右侧面板新增 **📡 端口** 实时视图：展示本机**全部**被监听端口
  （协议 / 端口 / 监听范围 / 进程名 / PID / 命令行），进入面板后每 3 秒
  自动刷新，支持按端口号或进程名筛选，本服务所在的 8999 高亮标出。
- `GET /api/ports`、`POST /api/ports/release`：界面化复用 port-doctor 技能，
  取数与安全逻辑保持单一来源；释放端口仍走两段式闸门（前端确认 +
  `confirm` 标志），系统关键进程与本服务自身进程链硬拒绝。
  （CLI 侧原本就有的 `port_doctor.py watch` 亦可实时刷新。）

### 修复
- `agent/billing.py`：余额接口返回**非 200**（密钥无效/欠费/限流）时，
  不再把错误响应体解析成"余额 0.00"——此前会触发发送前的余额检查
  **误拦正常消息**。现在如实报 `HTTP <状态码>` 失败原因。
- `start.bat` 改为**纯 ASCII + CRLF**：上一版含 UTF-8 中文注释，在中文
  Windows 的 cmd（GBK 代码页）下被逐行错读，结构字符被双字节解码吞掉，
  导致端口检查与启动逻辑整段失效、满屏乱码，且仍无条件打印
  "Server started"。现改为：PATH 候选逐个试 `import flask` 取第一个可用
  解释器；保留 flask 终检，解释器不可用时明确报错，不再打印假消息。

### 优化
- **用量与余额弹窗**：无余额 API 的模型不再是一行灰色"无余额 API"死路，
  改为 **「控制台查余额 ↗」直达按钮**（console_url 新窗口打开）；
  查询失败的行内直接显示失败原因（限流 / 网络等），不再无声空白；
  **会话用量改为按天持久化**（localStorage），刷新页面 / 重开浏览器
  当天的 token 与请求计数不再清零（跨天自动重新起算，过期数据自清理）。

## [1.0.0] - 2026-09-15

首个公开发布版本。

### 新增
- 本地 AI 编程助手：Flask 后端 + 原生 JS 前端，单机运行于 8999 端口。
- 自建 agent 循环：`agent/loop.py`，支持多轮工具调用、并行读取/写入、
  并行子代理、上下文自动压缩与成本上限保护。
- 多模型切换：DeepSeek / Claude（Anthropic 原生 API）/ Qwen / Kimi /
  GLM / MiMo，可在界面一键切换。
- 多模态能力：Qwen-VL 视觉理解、通义万相 Wanx 文生图、Tavily 联网搜索（可选）。
- 内置技能（Agent Skills 标准，按需加载）：
  - `disk-space-doctor` 磁盘空间体检：只读体检 + 可回收空间清理。
  - `port-doctor` 端口占用排查：只读扫描/查询，释放端口需预览 + 显式确认，
    并对系统关键进程与调用方自身进程链硬拒绝。
- 代码索引、检查点、用量统计与计费估算、MCP 客户端接入。

### 工程化
- `.gitignore` 密钥隔离、`config.example.json` 配置模板、
  `requirements.txt` 版本锁定、`_run_all_tests.py` 一键回归。
- **全仓库可移植**：解释器 / node / Chrome 一律运行时发现（支持
  `AGENTSTUDIO_PYTHON` / `AGENTSTUDIO_NODE` / `CHROME_BIN` 覆盖），
  不写死任何机器专属绝对路径；仓库可 clone 到任意目录直接跑。
- `_run_all_tests.py` 找不到 node 时**显式跳过** JS 测试并说明跳过了几个，
  不会把"没跑成"混进"通过"。

### 修复
- `agent/tools.py`：3 处裸 `except:` 改为 `except Exception:`，
  避免吞掉 `KeyboardInterrupt` / `SystemExit`。
- `server.py` 的 `load_config()`：改用 `utf-8-sig` 读取（兼容记事本保存的 BOM）；
  **配置文件解析失败不再静默回退默认值** —— 现在会打印可操作的错误说明，
  并通过 `_config_error` 让界面能提示用户（该标记只在内存中，不会写回磁盘）。
- `start.bat`：不再无条件结束占用 8999 的任何进程，改为先确认它属于本项目
  （`python.exe`）才处理，否则只警告并引导使用 port-doctor 排查。
- 移除 `server.py` / `index.html` / `static/css/app.css` 的 UTF-8 BOM。

### 安全
- `config.json` 已加入 `.gitignore`，真实 API 密钥不会进入版本库。
- 破坏性操作默认走"预览 → 用户确认"两段式闸门。

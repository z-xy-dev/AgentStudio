# 企业级长任务：AgentStudio 性能与省 Token 优化对比分析

> 对比对象：Claude Code（Anthropic）、OpenAI Codex、Trae（字节 SOLO）、WorkBuddy/CodeBuddy（腾讯）
> 评估维度：超长上下文管理、省 Token 手段、长任务性能、可恢复性
> 结论：**AgentStudio 在多个"具体省 Token 技巧"上已做到行业前列，但剩下可优化的空间集中在更难的架构层（缓存前缀稳定性、压缩异步化、可量化 ROI、子 Agent 持久化与模型路由）。边际收益已变小，但仍有高 ROI 的硬骨头。**

---

## 一、先说结论

**还能优化吗？能，但"低垂果实"已经摘完了。**

AgentStudio 当前在省 Token 上已经部署了 6 道互补防线（见下表），其中好几道（工具输出转存 + 可检索回看、双档 churn 熔断、压缩前展开 tool_calls 参数、压缩前归档原文并给可执行检索步骤）是连 Cursor/Claude Code 公开资料里都强调的"正确做法"，且实现细节（如按路径把归档从 `.agentstudio/` 挪到项目根、避免被 ignore 跳过）是经过真实验证打磨过的。

剩下能抠的，不再是"再加一层压缩"，而是：

1. **缓存命中率**——这是 agent 循环每轮重发全文时单项最大的省钱点，Trae 号称 92.8%、WorkBuddy 90%+；AgentStudio 已接好 `cache_control`，但**没有工程化保证缓存前缀稳定**，动态系统提示每个 turn 都在变，缓存反复 miss。
2. **压缩阻塞主循环**——WorkBuddy 是异步后台压缩，AgentStudio 的 `_compress_history` 是**同步阻塞**在工具执行后的同一轮里（`loop.py:3187` → `enforce_context_budget` → 同步 `providers.chat`），长任务 autonomous 跑时会被硬生生卡住一个压缩调用时长。
3. **没有"省了多少"的量化看板**——竞品敢喊"省 50%+ Token"，是因为有 ROI 数据；AgentStudio 有 trace 但没把"压缩/折叠/缓存"省下的 token 汇总成可观测指标。
4. **子 Agent 不可跨重启恢复、没做便宜模型路由**——WorkBuddy 的 Sub-agent 有 `agentId` + `agent-{id}.jsonl` 可断点续跑，且检索类子任务可绑便宜模型；AgentStudio 子 Agent 是一次性派生的。

---

## 二、AgentStudio 已经做到位的（含代码证据）

| 机制 | 文件:行 | 说明 |
|---|---|---|
| 上下文预算 = 窗口 × ratio（含 overhead 计入） | `loop.py:134` `_resolve_context_budget`，`config.json` `context_window_ratio=0.6` | 自适应模型窗口，收紧走比例不写死绝对值 |
| 工具输出"转存而非截断" + 可检索回看 | `tool_archive.py`，`loop.py` 调用处 | 大输出落盘到 `tool_outputs_archive/`，上下文只留头尾 + 路径 + "Grep 定位→Read 精读"指令；重复归档去重、总量 200MB 兜底 |
| 双档 churn 熔断（精确 + 近似） | `loop.py` 精确熔断，`churn_guard.py` | 精确挡"原样重试"（第 3 次），近似挡"参数微变循环"（`offset=1/50/80` 这类，第 5 次提醒、第 8 次截断）。**写操作永不参与**，避免误伤正常编辑 |
| 微压缩折叠连续重复（第 0 级，零 API 成本） | `microcompact.py` | 本地折叠相邻相同工具结果，与 churn 熔断互补：前者清"已积压的历史"，后者压"未来的输出" |
| 压缩前展开 tool_calls 参数 | `compaction.py:335` `build_transcript` | 绝大多数框架压缩时只取 `content[:200]`，丢掉 Write/Edit 的真实代码；本实现展开 `arguments`，长值走代码结构采样 |
| 压缩前归档原文 + 可执行检索步骤 | `compaction.py:420` `archive_transcript`，`loop.py:1657` | 压缩不可逆但有回头路；摘要末尾明确写"Grep 拿行号→Read 精读"，而非只丢个路径 |
| Prompt Caching 已接线且计价正确 | `providers.py:729/735/752`，`harness.py:_cost` | `cache_control: ephemeral`；成本按 命中(`cache_input`)/未命中/输出 分档，含 DeepSeek 峰谷 `peak_multiplier` |
| 子 Agent 独立上下文隔离 | `agentdefs.py` + `loop.py` 子 Agent 报告单独截断 | 高噪声操作用子 Agent 吸收，主上下文只留结论 |
| 决策记忆注入（防反复讨论已定方案） | `memory.py` `build_decisions_prompt` | 长项目最易丢的一块，已自动注入 |
| 编辑前 Checkpoint/回滚 | `checkpoint.py` | 等价于 WorkBuddy 的 `/rewind`/`Esc` 恢复 |
| 每轮运行轨迹可追溯 | `harness.py` `TraceRecorder` | 记录每次模型/工具/预算动作的 token、成本、延迟 |

> 小结：在"**具体压缩技巧**"这一层，AgentStudio 不输甚至局部领先。问题出在"**架构层让这些技巧稳定生效**"上。

---

## 三、竞品对照表

| 维度 | Claude Code | OpenAI Codex | Trae (SOLO) | WorkBuddy/CodeBuddy | **AgentStudio** |
|---|---|---|---|---|---|
| 超长上下文 | autocompact（可调阈值/环境变量），手动 `/compact` 带保留指令 | Agents API 临近上限自动 compact，无需自写摘要器 | "智能提炼对话"，对话流折叠，回溯最多 15 会话 | auto-compaction **异步后台**执行，保留代码变更/决策点 | 同步压缩 + 多级（microcompact/老化/转存/AI 摘要） |
| Prompt 缓存 | 默认开，稳定前缀约 1/10 价；社区称节省 70–90% | **云任务无缓存折扣**（每次 fresh context） | 全局缓存池，**号称命中 92.8%** | 默认开，**号称 90%+** | 已接线，但**前缀不稳定，命中率无保障** |
| 子 Agent 隔离 | fork 才继承历史，独立窗口只回传结论 | `multi_agent` 默认并发 6 | 主-子架构，子独立上下文 | Sub-agent 独立上下文 + **resumable（agentId+jsonl）** | 独立上下文 ✅；**不可跨重启恢复** ❌ |
| 长任务续跑 | `/resume`；SDK 持久化 session | 托管 session，`POST /sessions` 带状态续跑 | 公开资料未明确 | `--continue/--resume` + Checkpoints | 主会话持久化 ✅；子 Agent 续跑 ❌ |
| 模型路由 | 单一模型 | `/profile` 路由 mini/4.1/o4-mini 控成本 | 未强调 | `/model:lite`(检索)/`reasoning`(架构)；子 Agent 可绑便宜模型 | 有推理档，但**未做按子任务的自动便宜模型路由** |
| 量化 ROI | 节省 70–90%（缓存口径） | — | 省 30%+ token（压缩口径） | 省 50%+ token（上下文管理口径） | **无公开/内置 ROI 汇总**（有 trace 但没聚合成指标） |
| 已知短板 | autocompact 在 95% 才触发，此时推理已退化 | 并行子代理 per-token 极烧钱；idle 沙箱持续计费 | 企业级可靠性逊于成熟工具 | idle 时也吃少量 token | 压缩同步阻塞；缓存前缀漂移 |

---

## 四、还能优化的 6 个点（按 ROI 排序）

### ① 缓存前缀稳定性 —— P0，单项最大省钱点
- **现状**：`providers.py` 给 `system` 和 `conv[-2]`、`tools[-1]` 打了 `cache_control`（Anthropic 路径）；DeepSeek（OpenAI 兼容）靠服务端自动前缀缓存。但 `context.py:build_system_prompt` 拼出的系统提示**每轮都在变**：项目树 `project_tree`、技能清单、memory、decisions、rules 都会随任务推进变化 → 前缀字节不一致 → 缓存反复写成（1.25x）而非读（0.1x）。
- **做法**：
  - 把**稳定部分**（角色定义、工具说明、固定工作流、编码准则）放在系统提示最前面，作为缓存锚；把**易变部分**（tree、memory、decisions、rules）挪到末尾或一个独立的、不带 cache 的追加块（`conv[-1]` 之后），或直接放进 user 消息。
  - 对 tree/memory 做"变化阈值"：内容未变则不重算（已有 `load_*` 函数，加一层哈希缓存即可），避免文件一增删就改系统提示。
  - 把"检索/读文件"等高频工具的结果从系统提示剥离（本来也不该在系统提示里）。
- **预估收益**：若命中率从"反复 miss"提到 80%+，长任务稳态下输入成本可降一个数量级（对标竞品 70–90% 节省口径）。这是所有优化里**杠杆最大的**。
- **风险**：低。纯重构提示拼装顺序，不影响逻辑。

### ② 压缩异步化 / 前置触发 —— P0，长任务不卡顿
- **现状**：`loop.py:3187` 每轮工具执行后调 `enforce_context_budget`，超预算时**同步**调 `_compress_history`（一次完整 LLM 调用）。Autonomous 长任务跑到预算线会被硬卡住一个压缩时长。
- **做法**：
  - 把压缩搬到后台线程/进程，主循环先继续用"已压缩的旧摘要占位"或维持现状，压缩完成再换入（对标 WorkBuddy 异步后台）。
  - 或**前置触发**：预算用到 80% 就异步预压缩，等真到 100% 时后台已就绪，零等待。
  - 压缩本身用**便宜模型**（Flash 档）跑，主模型保持强；当前 `_compress_history` 用的是 `helper_cfg`，确认它确实指向便宜档而非主模型。
- **预估收益**：消除长任务 autonomous 跑时的不可见停顿，提升"看起来连续工作"的体验；压缩调用成本降一档。
- **风险**：中。异步换入需处理并发写 messages 的竞态（参考 `ChurnGuard` 已用实例级状态而非全局，压缩也应实例级加锁/版本号）。

### ③ 省 Token 的量化 ROI 看板 —— P1，让优化可证明、可调参
- **现状**：`harness.py` 已有 `TraceRecorder`，记录每次 budget action（压缩/折叠/转存），但**没有把"本次会话因压缩/微压缩/转存/缓存命中 省下多少 token / 多少钱"汇总成指标**，前端 `app.usage.js` 也无此维度。
- **做法**：在 `record_budget_action` 里带上 `saved_tokens`/`saved_cost`（压缩前后 messages 体积差、microcompact 返回 saved、缓存命中 token 数），在 `/api/usage` 暴露"累计节省"与"缓存命中率"两个数字，前端加一个小卡片。
- **预估收益**：让"还能优化吗"从拍脑袋变成看数据；也能验证 ① ② 的成效。
- **风险**：低。纯观测，不改主流程。

### ④ 子 Agent 跨重启可恢复 + 便宜模型路由 —— P1
- **现状**：`agentdefs.py` 无 `resume`/`jsonl`/`persist`，子 Agent 是一次性派生、跑完即弃；没看到"检索类子任务自动绑 Flash"的逻辑。
- **做法**：
  - 给子 Agent 持久化到 `data/agents/{agentId}.jsonl`（任务、上下文指针、结论），server 重启后可用 `SubAgent(resume=agentId)` 续跑；给唯一 `agentId`。
  - 在 `agentdefs.py` 的角色定义里加 `preferred_model`：explore/reviewer 这类高噪声、低推理需求角色默认绑 Flash/便宜档，主 Agent 保留强模型。Orchestrator-Worker 模式。
- **预估收益**：长任务跨重启不丢子任务进度；并行子任务可显著降成本（Codex 并行 6 个子代理在 per-token 下极烧钱，路由便宜模型能抵消）。
- **风险**：中。需改 SubAgent 执行层与持久化，注意并发与清理（参考 harness 的 trace 保留策略，别无限增长）。

### ⑤ 压缩触发点前置 + 多档压缩 —— P1
- **现状**：只有"超预算才压"一条线，没有"接近预算先轻压、超了再重压"的多档。
- **做法**：预算 60% 用 microcompact（免费）→ 80% 异步预压缩（便宜模型）→ 95% 同步兜底。把当前已分散的 microcompact/老化/转存/AI 摘要串成**阶梯式**而非全在撞墙后才触发。
- **预估收益**：平滑 token 曲线，避免"平时不压、一压就大动干戈"。
- **风险**：低-中。需重新调各档阈值，避免频繁压缩反而烧钱。

### ⑥ 多层 memory / rules 注入去重与冷却 —— P2
- **现状**：系统提示同时注入 AGENTS.md、`.agentstudio/rules/*`、memory、decisions、`compaction.md` 提示；`tool_archive.py` 注释里提到旧实现把 135 条 error_lessons（含 116 条误存）撑到 13.5 万字符把系统提示撑爆——说明**记忆注入缺乏总量熔断与相似去重**虽已修 error_lessons，但 memory/decisions 仍可能增长。
- **做法**：给 memory/decisions 注入设总量上限 + 按"最近命中/相关度"裁剪；decisions 已注入，可加"只注入与当前任务相关的决策"而非全量。
- **预估收益**：系统提示瘦身 → 缓存前缀更短更稳 → 同时利好 ①。
- **风险**：低。需防误删关键决策（已在 memory 铁律里强调 decisions 必注入，裁剪要保守）。

---

## 五、不建议做的事（反面）

1. **别再加"压缩层"把信息压没了**。AgentStudio 的压缩已经做得相当保真（展开参数、归档原文、给检索步骤）。继续堆压缩只会牺牲正确性——长任务里"忘了之前改了什么"比"多花点 token"贵得多。
2. **别为了省 Token 牺牲正确性/可解释性**。用户铁律里"出错必须吭声""notice 必须落盘"优先级高于省钱。
3. **别盲目并行子 Agent**。Codex 的教训：per-token 下 6 个并行子代理能把成本放大一个数量级。路由便宜模型 + 按需并行才是正解。
4. **别动 `context_window_ratio` 的绝对值去省**。已废弃 `max_context_tokens` 参与日常计算，收紧走比例；写死绝对值会错配窗口。

---

## 六、落地优先级建议

| 顺序 | 优化点 | 投入 | 收益确定性 | 备注 |
|---|---|---|---|---|
| 1 | 缓存前缀稳定性（①） | 中 | 高 | 杠杆最大，先做 |
| 2 | 压缩异步化/前置（②） | 中 | 高 | 长任务体验直接改善 |
| 3 | ROI 看板（③） | 低 | 高 | 顺便验证 1/2 成效 |
| 4 | 子 Agent 持久化 + 便宜模型路由（④） | 高 | 中-高 | 企业级长任务刚需 |
| 5 | 阶梯式多档压缩（⑤） | 中 | 中 | 平滑曲线 |
| 6 | memory/rules 注入裁剪（⑥） | 低 | 中 | 顺手利好 ① |

**一句话**：AgentStudio 在"省 Token 的具体技巧"上已经接近天花板，**真正的优化空间在"让缓存稳定命中、让压缩不卡主循环、让子任务可恢复且用对模型"这三件架构级的事上**。把这三点做了，长任务性能与成本能再上一个台阶；否则继续在压缩细节上抠，边际收益会越来越小。

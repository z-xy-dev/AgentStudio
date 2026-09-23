# 长任务三瓶颈：业内最佳方案调研与落地路径（2026-09-23）

> 结论：三个瓶颈业内都有成熟打法，全部可本地化落地、不需要服务端。按 ROI 排序：
> ① 会话 handoff 自动化 → ② 压缩后重读最近文件 → ③ Aider 式 repo map。

---

## 瓶颈 1：压缩损耗随任务长度累积

### 业内做法
- **Claude Code（已验证最有效的一条）**：每次压缩完成后，**自动重读会话中被读过/编辑过的最近 5 个文件**（按修改时间排序），并重新注入项目规则。压缩摘要负责"叙事"，文件重读负责"精确事实"——两层互补，把压缩从纯有损变成可控。
- **压缩时机前置**：多家实测共识——填到 95% 才压缩，摘要在"上下文腐烂"最严重时生成，质量最差；**在任务边界/50% 左右主动压缩**，摘要质量显著更高（agentpatterns.ai、NVIDIA 内部规范均如此建议）。
- **可定向压缩**：`/compact <关注点>` 让摘要保留指定内容（如"只留 API 变更和测试失败"），Claude Code 还支持在 CLAUDE.md 写常驻压缩指令。
- **分层记忆**（MiMo Code / OpenCode 在用）：L1 热记忆（最近若干轮全量）→ L2 温记忆（旧轮次摘要）→ L3 冷记忆（决策/事实落盘，启动注入）→ L4 归档（全量日志，只在离线分析用）。

### AgentStudio 现状与差距
已有：compaction.md 项目级必留项（≈常驻压缩指令）、压缩前归档原文、保护阶梯、微压缩前置。
**缺的且值得做**：
1. **压缩后重读最近编辑文件（Top 3~5）**——机制级补偿，Claude Code 实测有效，实现小（落点 `compaction.py` 压缩完成后、`context.py` 注入时）。
2. **任务边界感知压缩**：todo 完成一个节点时主动触发压缩（而非只按 token 阈值），让摘要总在"干净边界"上生成。注意：异步压缩已决策不做，此条与该决策不冲突（仍是同步，只是换触发时机）。

---

## 瓶颈 2：跨会话断点续跑精度

### 业内做法
- **行业共识：没有银弹，最佳实践是"结构化交接文件"**（Document-and-Clear 模式）：会话结束前把「改了什么/做了哪些决策/哪些没解决/下一步」写进 state 文件，下个会话启动注入。Claude Code 的 plan 重注入、auto memory 重注入本质是同一件事的自动化。
- **Session Recap 模式**（agentpatterns.ai）：交接物是结构化的（不是聊天摘要）——决策记录、未决问题、风险、下一步，且 retrieved memory 一律视为**待验证线索**而非事实（与本项目"回调三态"哲学同源）。
- **冷记忆启动注入**：L3 层事实在 session start 注入头部（注意力高位区）；按需懒加载其余。

### AgentStudio 现状与差距
已有：checkpoint、memory/、ADR（decisions.json）、AGENTS.md、compaction_archive——**素材全齐，缺自动化串联**。目前交接靠人肉纪律（"完成节点立即 commit + ADR"）。
**值得做（一个机制解决大半）**：
- **自动 Handoff**：会话结束/中断时，自动生成 `.agentstudio/handoff.md`（四段式：已完成/已决策/未解决/下一步），下个会话启动注入。落点：`loop.py` 收尾分支 + `context.py` 启动注入。这是把现有 checkpoint/ADR/memory 三者"缝起来"的活，不是新系统。

---

## 瓶颈 3：超大库检索边界

### 业内三大路线（已分化，各有实证）
| 路线 | 代表 | 核心 | 实证 |
|---|---|---|---|
| 零索引 agentic search | Claude Code | Glob/Grep/Read 由模型多轮驱动 | Anthropic 自认：早期 RAG+向量库实测被 agentic search 全面胜出；SWE-bench 顶部全是 agentic 架构 |
| 双索引 | Cursor | Merkle 树增量同步 + tree-sitter 分块 + embedding（按块缓存）+ trigram 倒排 | 语义搜索使 agent 准确率 +12.5%；但依赖服务端向量库 |
| Repo map | Aider | **tree-sitter 抽符号 → 引用图 PageRank → 二分适配 token 预算（默认 1k）** | 本地零服务、零 embedding；SWE-bench Lite 26.3% 时为 SOTA |

**关键行业结论**：结构解析（tree-sitter）不可协商；小库 grep 足够；自然语言概念检索才需要 embedding；超大库=混合方案。

### AgentStudio 现状与差距
已有：codeindex.py + embeddings.py（本地 embedding 基础在）+ agentic grep 主路径——**与 Claude Code 路线一致，方向正确**。
**值得做**：
- **Aider 式 repo map**（补"结构感"而非替代 grep）：tree-sitter 抽 def/class 符号 → 文件引用图 PageRank（当前会话文件加权 50x）→ 二分适配 ~1k token 预算 → 注入系统提示尾部（保持缓存前缀稳定）。大库里 agent 不用再"盲搜定向"，先看骨架再 grep。依赖：`py-tree-sitter-languages`（纯 pip，本机可装）。落点：新增 `agent/repomap.py`，结果并入 `context.py` 尾部注入。
- 现有 codeindex/embedding 保留作语义检索补充（自然语言找"功能相似代码"场景），不冲突。

---

## 建议实施顺序
1. **Handoff 自动化**（1~2 天量级）：素材已齐，纯缝合，直接攻跨会话瓶颈。
2. **压缩后重读 Top 文件**（1 天量级）：Claude Code 已验证的机制级补偿。
3. **Repo map**（3~5 天量级）：差异化最大、依赖最重，放最后；先装 tree-sitter 验证符号抽取质量再动手。
4. 每步落地后跑真实大库端到端压测（对齐既有铁律："跨组件链路必须端到端真跑"）。

## 参考来源
- Claude Code 官方文档：context window / auto-compact 机制（code.claude.com/docs/en/context-window）
- Cursor 博客：Secure Codebase Indexing（Merkle 树 + 分块 embedding 缓存）
- Aider：repomap 机制（tree-sitter + PageRank + token budget 二分）
- agentpatterns.ai：Repository Map Pattern / Turn-Level Context Decisions / Session Recap
- claude-wiki.com：Grep Over RAG（Boris Cherny 确认弃用 RAG 的原因）

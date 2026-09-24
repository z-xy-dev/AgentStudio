# 企业级规模探针报告（2026-09-23/24）

> 结论先行：**AgentStudio 抗 2 万文件级项目当前即战力充足；10 万文件级在"预算放大"下也能跑通全链路，
> 但要付出可感知的延迟代价。本次探针另探出并修复 2 个真缺陷。**

## 一、探针方法

新增 `scripts/probe_enterprise_scale.py`：合成"企业风格"仓库（真实感模块/类/函数/中文注释/import 依赖图
+ 30% ignore 噪声目录），五项实测——walk+ignore、冷建+截断台账、搜索延迟、增量重建、repo_map。
合成仓库落 `D:\probe_repos\`（repo_20k / repo_100k，可 `--skip-gen` 复跑）。

## 二、实测数据

### 20k 文件（默认预算 20k/60k/100k）

| 项目 | 结果 |
|---|---|
| walk+ignore | 1.66s / 20001 文件 |
| 冷建 | 28.4s（704 files/s，并行分词生效），60000 docs 撞 chunks 预算 |
| 截断台账 | files_dropped=1，chunks_trunc=True（如实上报，无静默） |
| 搜索延迟 | avg 131ms / max 173ms |
| 增量重建（200 文件变更） | 7.77s |
| repo_map | 2.61s，2067 字符正常输出（修复后） |

### 100k 文件 · 默认预算

| 项目 | 结果 |
|---|---|
| walk+ignore | 8.38s / 100001 文件 |
| 冷建 | 141s，**仅索引 20000/100001（files_dropped=80001）** |
| 截断台账 | walk/chunks/scan 三项 trunc 全 True，如实上报残缺 |
| 搜索延迟 | avg 100ms / max 160ms（与 20k 几乎一致——预算内性能不随规模劣化） |
| 增量重建 | 14.27s |
| repo_map | 9.55s，正常输出 |

### 100k 文件 · 预算放大（120k files / 300k chunks / 250k scan）

| 项目 | 结果 | 对比默认 |
|---|---|---|
| 冷建 | 589.8s（170 files/s），300000 docs（仍撞 chunks 上限，真实需求略超 30 万） | 141s → 590s（一次性成本） |
| 搜索延迟 | avg 655ms / max 837ms | 100ms → 655ms（BM25 打分随语料近线性） |
| 增量重建 | 33.23s | 14.3s → 33.2s |
| repo_map 前置 | 14.21s（加载 389MB pickle），骨架输出正常 | 9.6s → 14.2s |
| 索引体积 | pickle 389MB + meta 6MB | — |

## 三、探出的真缺陷（均已修复 + 回归全绿）

### 1. repo_map 在大仓库上恒返回空（严重，静默失效）

`repomap.build_repo_map` 的时间预算（2s）从函数入口起算，但预算内要先付两笔前置大账：
索引 pickle 加载（60k chunks ≈ 2.7s）+ 全量 walk（2 万文件 ≈ 1.75s）→ 合计 4.44s > 2s，
符号循环第一次迭代就 break → **20k 仓库上骨架恒为空串，且无任何报错**。
而真正干活的 top60 符号抽取实测只要 **12ms**。纯预算错位。

修复（`agent/repomap.py`）：
- 索引已建时用 `_file_mtimes` 清单替代每请求全量 walk（增量维护过，零 walk 成本）；
- 时间预算只管符号循环，前置成本不再挤占额度；
- 输出为空且前置超预算时 print 留痕（静默降级必须可见）。

### 2. `vendor` / `env` 不在默认 ignore 目录规则

`ignore.DEFAULT_DIR_RULES` 缺 `vendor`、`env` → 探针的 1500 个 vendor junk 混进 walk 候选
（files_total 21501，修复后 20001）。真实项目里 go/php 的 vendor、python 的 env 都该忽略。

### 3. 追加一轮优化后探出的正确性缺陷：预算截断造成"记指纹、不建 chunk"盲区（严重）

优化增量路径时插桩实测发现：撞 chunks 上限后 `_make_doc` 静默拒绝建 chunk，**但指纹照记**
——100k 仓库（30 万 chunks 上限）实测 73543/100001 文件（73%）有指纹、无 chunk，
检索对它们是睁眼瞎，且纯指纹比对**永远发现不了**（增量时"指纹新鲜"直接跳过）。

修复（`agent/codeindex.py`，回归 `tests/_test_ledger_heal.py` 10 项）：
- meta 边车记 `chunked_files`（实际有 chunk 的文件数）+ `chunks_truncated`；
- **意外残缺**（无截断记录却账实不符）→ build 转全量自愈；
- **预算内已知截断** → 台账吭声、视为最大努力放行（否则预算不够的项目每次 build
  都白付一次全量重建，死循环浪费）；
- `_remove_file_docs` 兜底全扫自愈：map 与 docs 不同步时一次 O(N) 重建整个
  path 倒排（实测残缺索引上 200 文件 × 30 万 docs 全扫 = 10.5s → 自愈后毫秒级），
  并加 `_chunkless_files` 负缓存防重复全扫。

## 四、性能优化（2026-09-24，插桩驱动）

| 项目 | 优化前 | 优化后 | 手段 |
|---|---|---|---|
| 搜索（300k chunks） | avg 655ms | **avg 116ms（-82%）** | ① 打分改按词遍历倒排（idf 每词一次、消灭 miss 空查，旧实现 18 万候选 × 4 词 = 72 万次函数调用）；② boost+排序局部化（全量排序 → heapq top-1000）；③ 查询扩展缓存 + 词表前缀桶 |
| 增量重建（200 文件） | 33.2s | **~23s（-30%）** | PageRank 暖启动（上次 rank 向量起步，16.6s → 0.23s，1 轮收敛；rank 随 pickle 持久化跨进程有效）。剩余大头是指纹采集 ~8s（每次 build 的物理成本）与 load/save ~10s（389MB pickle I/O 地板） |
| repo_map 前置 | 每请求全量 walk | 零 walk（复用索引清单） | 见缺陷 1 |

新旧 search 结果等价性：git HEAD 旧实现 vs 新实现，5 组查询 top-10 **完全一致**。

## 五、结论与建议

1. **2 万文件级（绝大多数企业单体项目）**：当前默认预算刚好覆盖，全链路数据健康，
   即战力充足。
2. **10 万文件级 monorepo**：
   - 默认预算只覆盖 20% 的文件——**检索是"在 1/5 的世界里找答案"**，台账虽不骗人，
     但模型拿到的证据天然残缺；
   - 放大预算可全覆盖，代价：冷建 ~10 分钟（一次性）、单次搜索 0.12s（优化后）、
     增量重建 ~23s/200 文件、pickle 389MB；
   - 建议：`AGENTSTUDIO_INDEX_MAX_FILES=120000` 环境变量作为"大项目开关"写进 README/文档，
     不建议默认放大。
3. **chunks 预算不足时的语义已明确**：台账吭声 + 最大努力放行，不会死循环全量重建；
   意外残缺（bug 造成）才会触发自愈。
4. **大项目环境变量开关**：详见 [环境变量参考手册](env-vars-reference.md)，
   `AGENTSTUDIO_INDEX_MAX_FILES` 等变量按需放大，不建议默认放大。

## 六、回归

- `tests/_test_ledger_heal.py`（新增）10/10：健康账实、意外残缺自愈、预算截断不死循环、remove 兜底自愈
- `_test_repomap.py` 19/19、codeindex scale/incr/capacity 21+18+39 全绿
- 本轮涉及：`agent/codeindex.py`、`agent/repomap.py`、`agent/ignore.py`、
  `scripts/probe_enterprise_scale.py`

## 七、语义检索落地（2026-09-24 追加）

此前 `stats()` 里虽有 `BM25 + Vector(RRF) + PageRank` 的字样，但语义检索
实际从未生效。本轮端到端打通并实测：

| 项 | 结果 |
|---|---|
| 后端 | 智谱 embedding-3（helper 槽位自动探测），2048 维 |
| 覆盖 | AgentStudio 仓库 2123/2123 chunks 全量覆盖，~73s，≈0.75 元 |
| 中文查询 | **从"全空"到可用**（修复：无 token 查询走纯语义路径） |
| 质量 | 6 个概念式查询 top1 全部语义命中，纯 BM25 同类查询全空 |
| 延迟 | 1.2s → ~400ms（Session keep-alive）+ 查询向量 LRU（命中 ~107ms） |
| 覆盖策略 | `embedding_max_chunks` = 向量库目标容量（默认 2 万），按 PageRank 重要度从全库未编码 chunk 补齐，每次 build 收敛；fresh 路径 `_backfill_vectors` 兜底；已满覆盖零 API 成本 |

语义检索开关：`agent.semantic_search`（默认开）；无可用后端自动降级纯 BM25。


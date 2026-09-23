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

## 四、结论与建议

1. **2 万文件级（绝大多数企业单体项目）**：当前默认预算刚好覆盖，全链路数据健康，
   即战力充足。
2. **10 万文件级 monorepo**：
   - 默认预算只覆盖 20% 的文件——**检索是"在 1/5 的世界里找答案"**，台账虽不骗人，
     但模型拿到的证据天然残缺；
   - 放大预算可全覆盖，代价：冷建 ~10 分钟（一次性）、单次搜索 0.65s（多轮 agent 会累积）、
     增量重建 33s/200 文件、pickle 389MB；
   - 建议：`AGENTSTUDIO_INDEX_MAX_FILES=120000` 环境变量作为"大项目开关"写进 README/文档，
     不建议默认放大。
3. **下一步最值钱的优化**（本次数据指向）：
   - 搜索延迟的 655ms 主要花在 BM25 全语料打分，值得做 **query 项倒排剪枝/块状 WAND**；
   - 增量重建 33s 里疑似含 PageRank 全图重算，可做**局部重排**；
   - chunks 预算 30 万仍不够 100k 文件全量切块，说明切块粒度可按文件优先级自适应。

## 五、回归

- `_test_repomap.py` 19/19 通过
- `_test_codeindex_scale.py` 21/21、`_test_codeindex_incr.py` 18/18、`_test_codeindex_capacity.py` 39/39
- 修复涉及 `agent/repomap.py`、`agent/ignore.py`；探针脚本 `scripts/probe_enterprise_scale.py`

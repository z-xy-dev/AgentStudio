# 更新日志

本项目所有值得记录的变更都会写在这里。
格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循[语义化版本](https://semver.org/lang/zh-CN/)。

> 说明：界面标题栏显示的 `vYYYYMMDDvNN` 是前端构建戳（用于确认浏览器
> 是否加载到最新前端），与本文件中的发布版本号是两套标识。

## [2026-09-29-01] DSH 缓存优化 A+B+C：前缀缓存命中率冲 95%+

对标 DSH（DeepSeek Harness）的「Every run is traceable + 前缀缓存省钱」，
落地三项本地化优化（报告见 `docs/REPORT_dsh_optimization_2026-09-29.md`）：

### A. 会话级冻结系统提示（最大化 DeepSeek 前缀缓存命中）
- 新增 `agent/context.py` 每项目「提示代际」计数器
  `bump_prompt_generation / get_prompt_generation`（threading.Lock 保护）。
- `agent/loop.py::_get_system_prompt` 按 `(conv_id, handoff)` 冻结整条系统提示，
  代际不变则两次构建产出完全一致字符串 → 前缀缓存持续命中。替换原每轮
  `build_system_prompt` 直调。

### B. 文件树 / 易变内容稳定化
- `_cached_tree` 改为「目录签名 + 提示代际」双缓存：代际不变不重 walk，
  杜绝后台临时文件等杂讯每轮重算文件树导致前缀断裂。

### C. trace 缓存命中率指标（做进 🛰 面板）
- `agent/harness.py::TraceRecorder.totals` 增加 `cache_hit_tokens`，
  `record_model_call` 算 `cache_hit_rate = 命中输入token / 总输入token`（除零保护）。
- 前端 `app.bootstrap.js::renderTraceDetail` 的 tr-totals 块新增「💾 缓存命中 X%」
  展示；升版本号 APP_VER=v20260929v1 + index.html ?v=。

### 失效钩子（让前缀在"真正变更后才刷新一次"）
- `loop.py` 写类工具（`cat=="write"` 且 `tool_status=="done"`）成功后 bump 代际；
- `tools/skill.py` 的 Memory `save` / `update_active` / `decide` 三处写入后 bump 代际。

### 回归
- 新增 `tests/_test_dsh_cache_optimization.py` → 已并入 `_run_all_tests.py`，
  17 项全绿（含"代际门控非空转"验证：去掉代际则断言变红）。

## [2026-09-24-03] 两轮全面审计：todo 持久化 + 全链路复审 + 中间件预备方案

按主人"开发重大项目 / 0 bug / 中间件预备"要求落地。本版块包含两次独立
审计 + 中间件决策 + README 文档导航 + 参数放宽。

### ① 第一轮：TodoWrite 持久化 7 个 bug 全数修复（截图⑥）
症状：任务未完成就停、手动继续后列表不更新、长短任务都异常。根因：
TodoWrite 状态只活在内存 `_TODO_STORE`（`agent/tools/task.py:216`），
刷新/继续/重开会话整个丢失；`server.py` 全文 grep `todo/TodoWrite/task_list`
**零引用**——服务端根本不感知。

修法沿用 notices 落盘范式（修过"说了但没留下"的同款 bug）：
- `agent/tools/task.py` 加 `_LAST_TODO_SNAPSHOT`、`get_last_todo_snapshot`、
  `inject_todo_snapshot_into_messages`（四个新函数）
- `agent/loop.py` 入口从 history 复原 `_TODO_STORE`、turn==1 && is_continue
  注入 todo 到 messages、auto-continue 指令附 todo 上下文
- `agent/session_state.py` handoff 改读 live `_TODO_STORE`（不再从 messages 反推）
- `webapp/routes_chat.py` 传 `is_continue` 参数
- 前端 `app.conv.js` `loadConversation` 复原 `state.todos` + `_interrupted` 视觉

新增 `tests/_test_todo_persistence.py` 8 项。回归全绿：todo_persistence 8/8、
task_dag 83/83、handoff_v2 8/8、run_integrity 12/12、continue_anchor 15/15。

### ② 第二轮：9 条链路全复审 + 端到端真跑
在 `D:\audit_e2e_project\` 拉最小 Python 项目，用真 DeepSeek 模型跑：
发消息 → 多轮 TodoWrite → continue → 刷新复原。**10/10 端到端断言通过**。

9 条链路复审结果：
- microcompact：todos 字段不被破坏 ✓（单测 + 微测）
- subagent：清理路径齐全 ✓
- runstate / observability / tool_archive / permission / SSE / 后台任务 / conv_id 路由：未发现新 bug
- **fs_access 68 模块全扫：0 个敏感读漏**（`tests/_e2e_audit/_audit_fs.py`）

### ③ 中间件预备方案（主人点名 mysql/redis/rabbitmq）
**当前规模不需要任何中间件**（量化：20 个会话/31MB/扫描 50 文件 9.6ms）。
给出触发决策树：会话 >1000 / chunks >100K / 多 worker / 并发 >50 才考虑。

`docs/RECOMMEND_middleware_2026-09-24.md` 含完整 compose 模板（**全部
`_agentstudio` 后缀**：mysql_agentstudio / redis_agentstudio / rabbitmq_agentstudio，
**避开系统端口 3306/6379/5672/15672 → 33060/63790/56720/15670**）。**默认不
启动**——AgentStudio 用 JSON 文件存储，中间件宕了不感知、不受影响。
模板仅作参考，主人按需启用时复制到自己选定的目录即可。

### ④ README 文档导航 + 定位说明
README 新增三段：
- 「定位说明」：明确本地单人、不做团队/部署/合规/分布式
- 「文档导航」：审计报告/中间件方案/长期约定/MEMORY 全索引
- 「已知问题与未偿还债」入口

### ⑤ 性能参数放宽（按主人"参数往大配但有预算兜底"偏好）
- `checkpoint.py` MAX_CHECKPOINTS 50 → 100
- `tool_archive.py` MAX_TOTAL_BYTES 200MB → 500MB
- `context.py` 加 `_dir_signature` + 模块级缓存（避免每轮重复 walk）
- `codeindex.py` 加 `progress_cb`（冷建索引进度实时推送给前端）
- `start.bat` 大项目环境变量默认放大（`AGENTSTUDIO_INDEX_MAX_FILES=100000` 等）

### ⑥ 工程教训
- **`git stash` 即使 abort / SIGTERM 也会触发 `.git` 失效**——MEMORY 已强化铁律与恢复流程（mv .git → init → 手工写 refs → `git checkout main` + `git reset HEAD`，**不要用 `git checkout -f origin/main -- .`**）
- **跨盘 cp/mv 太大触发 SIGTERM**——分批搬关键目录
- **`routes_chat.py` 读 `body["conversation_id"]`（不是 `conv_id`）**——e2e driver 记住，前端用的就是 conversation_id，生产链路不受影响

### ⑦ 配套新测试与文档
- `tests/_e2e_audit/_driver_e2e.py`（306 行）—— 端到端真模型 driver
- `tests/_e2e_audit/_driver_compress.py`（128 行）—— 压缩链路 driver
- `tests/_e2e_audit/_audit_fs.py`（58 行）—— fs 收口扫描
- `tests/_test_bg_compactor.py`（216 行，11/11 passed）
- `tests/_test_index_progress.py`（85 行）
- `tests/_test_prompt_cache.py`（169 行，8/8 passed）
- `docs/env-vars-reference.md`（140 行）—— 环境变量速查表

### ⑧ 数据隔离
本轮按主人指示把 `data/backups/ 154 MB` 挪到 `D:\AgentStudio-backups\`（用
Move-Item，不走 rm -rf），data/ 不再被离线备份占用磁盘。

## [2026-09-24-02] 语义检索正式落地：中文查询从全盲到可用、向量全覆盖收敛

端到端实测（AgentStudio 自身仓库 2123 chunks 全量覆盖，智谱 embedding-3，
2048 维，一次性成本 ≈0.75 元）：

### ① 中文/自然语言查询从"全空"到可用（关键正确性修复）
中文查询在 BM25 分词器里产不出 token，`search` 直接返回 `[]`——语义检索
对此全盲且从未被发现。修复：无 token 查询走**纯语义路径**（整句编码 →
余弦 top-k，`match_type='semantic'`）。6 个概念式查询评测 top1 全部命中
（"压缩对话"→ routes_compact，"防重复操作"→ loop.py 的 churn 熔断，
"工具输出挪走"→ tool_archive），纯 BM25 对同类查询全部空结果。

### ② 向量覆盖策略：从"截断前 2000"到"预算 + 重要度收敛"
`embedding_max_chunks` 语义改为**向量库目标容量**（默认 2 万，env
`AGENTSTUDIO_EMB_MAX_CHUNKS` 可调）：本次新增 chunk 优先编码，剩余预算
从全库未编码 chunk 按 PageRank 重要度降序补齐——每次 build 向全覆盖
收敛，冷启动不必一次付全量 API 成本。向量编码挪到 PageRank 之后（补齐
排序需要重要度）；fresh 短路路径补加 `_backfill_vectors`（否则刚开启
语义检索的新鲜索引永远不编码）；已满覆盖时零 API 调用。编码数量与
chars 留痕（花的是真金白银，不静默）。

### ③ 查询延迟 1.2s → ~400ms
RemoteBackend 改 `requests.Session` keep-alive（裸 post 每次重做 TLS
握手是延迟大头）；查询向量 LRU 缓存（相同查询 ~107ms，不再打 API）。

### 回归
五套全绿：ledger_heal 10 + repomap 19 + codeindex scale/incr/capacity
21+18+39。无 embedding 后端时全链路优雅降级纯 BM25（回归隐式覆盖）。

## [2026-09-24-01] 检索性能优化 + 账实核对自愈：100k 实测搜索 -82%、PageRank -98%

插桩量化驱动（30 万 chunk 索引上逐相计时），全部有等价性/回归背书：

### ① 搜索 avg 655ms → 116ms（-82%）
- BM25 打分改**按词遍历倒排表**：旧实现"候选 × 词"双重循环逐个调
  `_bm25_score`，每个 miss 都付一次函数调用 + 两层 dict 访问（18 万候选
  × 4 词 = 72 万次）。倒排表存的加权 tf 与 `term_tf` 同源，语义严格等价，
  idf 每词只算一次。
- importance boost + 排序局部化：18 万候选全量排序 → heapq top-1000
  （池外文档 final ≤ 0.15，挤不进真实命中头部；候选数 ≤ 池时行为与旧实现
  完全一致）。
- 查询扩展结果缓存 + 词表前缀桶：模糊匹配不再全词表扫描。
- **等价性验证**：git HEAD 旧实现 vs 新实现，5 组查询 top-10 完全一致。

### ② PageRank 暖启动：增量 16.6s → 0.23s（-98%）
增量重算从上次原始 rank 向量起步（新增文件均匀值兜底），rank 随 pickle
持久化跨进程有效。不动点唯一、与初值无关，只影响收敛速度：稀疏图上
200/10 万文件增量 1 轮即收敛（实测 diff 1.77e-06 < 1e-5）。
增量重建 33.2s → ~23s，剩余为指纹采集 ~8s（每次 build 的物理成本）与
load/save ~10s（389MB pickle I/O 地板）。

### ③ 账实核对自愈：堵住"记指纹、不建 chunk"的 73% 检索盲区（正确性）
优化过程中插桩实测发现：撞 chunks 上限后 `_make_doc` 静默拒绝建 chunk
**但指纹照记**——100k 仓库 73543/100001 文件有指纹、无 chunk，检索对它们
睁眼瞎，且纯指纹比对永远发现不了。修复：
- meta 边车记 `chunked_files` + `chunks_truncated`；
- **意外残缺**（无截断记录却账实不符）→ build 转全量自愈；
- **预算内已知截断** → 台账吭声、最大努力放行（否则预算不够的项目每次
  build 都白付一次全量重建）；
- `_remove_file_docs` 兜底全扫顺便重建 path 倒排 + `_chunkless_files`
  负缓存（残缺索引上 10.5s 纯扫描 → 毫秒级）。
- 新增回归 `tests/_test_ledger_heal.py` 10 项。

### 回归
ledger_heal 10/10、repomap 19/19、codeindex scale/incr/capacity 21+18+39 全绿；
新旧 search 等价性 5/5。完整数据见 `docs/enterprise-scale-probe.md`。

## [2026-09-23-15] 企业级规模探针：repo_map 大仓库恒空修复 + ignore 补漏 + 100k 实测数据

新增 `scripts/probe_enterprise_scale.py`（合成企业仓库 + 五项实测：walk/冷建台账/
搜索延迟/增量重建/repo_map），在 20k 与 100k 文件两个量级各跑默认预算与放大预算。
完整数据见 `docs/enterprise-scale-probe.md`。探出并修复两个真缺陷：

### ① repo_map 在大仓库上恒返回空（静默失效）
`build_repo_map` 的 2s 时间预算从函数入口起算，预算内要先付索引 pickle 加载
（~2.7s）+ 全量 walk（2 万文件 ~1.75s）两笔前置大账 → 符号循环首次迭代即 break，
骨架恒为空串且无报错（真活儿 top60 符号抽取实测仅 12ms）。修复：
- 索引已建时复用 `_file_mtimes` 清单，消掉每请求全量 walk；
- 时间预算只管符号循环，前置成本不挤占额度；
- 输出为空且前置超预算时打印留痕，不再静默。

### ② `vendor` / `env` 缺席 `ignore.DEFAULT_DIR_RULES`
探针的 vendor junk 混进 walk 候选占预算。go/php 的 vendor、python 的 env
补进目录级忽略。

### 回归
`_test_repomap` 19/19、codeindex scale/incr/capacity 21+18+39 全绿。
100k 关键数字：默认预算仅覆盖 20% 文件；放大预算（120k/300k/250k）冷建 590s、
搜索 avg 655ms、增量 33s/200 文件、pickle 389MB——大项目可跑，代价可量化。

## [2026-09-23-14] 索引企业级加固：冷启动提速、防损坏、防"看着新鲜实则过期"

评估"本地抗企业级大项目"能力时，探针实测出索引在规模下的四笔账：
冷建 ~10ms/文件（20k 文件 ≈ 200s 阻塞首次搜索）、新鲜度检查整读
pickle、`_remove_file_docs` 每个变更文件全扫 docs、落盘非原子。
本轮五项加固全部落在 `agent/codeindex.py`：

### ① 指纹升级 (mtime, size) —— 防"看着新鲜实则过期"
旧指纹只有 mtime：同 mtime 的内容变更（同步工具保 mtime 拷贝、批量写盘
脚本）会漏检，索引残缺还不报错。size 来自同一次 `os.stat`，零额外成本。

### ② meta 边车 —— 新鲜度检查从"整读 pickle"降到"读 KB 级 JSON"
`code_index.meta.json` 与 pickle 同步原子写出，存指纹表 + 对应 pickle 的
mtime。过期/缺失/损坏一律退回老路（整读 pickle），只发生在旧索引首次
迁移这一次。冷启动 `build()` 的整份 pickle 读取从 2 次降到 1 次。

### ③ 原子落盘 —— 杜绝"写一半崩溃 → 坏 pickle → 白付 200s 全量重建"
pickle 和 meta 都走 `.tmp + os.replace`，失败清残留 `.tmp`。

### ④ path 倒排 `_path_doc_ids` —— 增量重建删文件从 O(全库) 到 O(该文件)
盘上不存（load 时从 docs 一遍导出），换来 60k chunks × 200 变更文件
场景下 ~15s → 毫秒级。map 缺项时兜底全扫，宁可慢不留孤儿 chunk。

### ⑤ 并行分词 —— 冷建 ~10ms/文件 的主账
分词是模块级纯函数，走 `ProcessPoolExecutor`（regex CPU 密集，线程池
会被 GIL 吃满）。三道保险：小批量（<600 chunks）串行不建池；
`AGENTSTUDIO_INDEX_PARALLEL=0` 一键关闭；池创建/提交任何异常退回串行。
结果与串行严格一致（回归断言等价）。

### ⑥ 顺手抓出的破防 bug：自产 meta.json 混进索引
新增的 meta.json 在可索引扩展名白名单里，被 `_walk_files` 当项目源码
索引 → 每次保存 meta 都变指纹 → **永久增量 churn**（每次 build 都白走
增量重建）+ meta JSON 污染检索结果。pickle 之前只是"扩展名恰好不可
索引"而幸免。修复：`_walk_files` 显式排除 `.agentstudio/index/`；
旧污染索引走增量自愈（回归覆盖）。

回归：`tests/_test_codeindex_scale.py` 21 项新增（含真进程池冒烟、
污染自愈、同 mtime 变更检出），既有 18+39 项全绿。

## [2026-09-23-13] 端到端长任务演练：一次性抓出 4 个"单测看不见"的缺陷

前面的加固都是**逐条攻击某个判据写得对不对**。这轮换了个问法：有一条**能证明
整条链能走通**的验证吗？答案是**没有** —— 数十轮工具调用 + 上下文膨胀 + 多级
压缩 + 子 agent 并行 + 自动续写，这条链上每一环单独看都对，串起来仍会死锁。

于是加了 `tests/_test_longhaul_e2e.py`：用 mock provider 把整条链跑起来，
让它自己暴露问题。**一次性抓出 4 个缺陷，全部在纯单测视角下看不出来。**

### ① 保护策略与压缩需求死锁（最严重）

`protect_active_files` 的本意是好的 —— 别把模型正在编辑的文件的输出压掉。
但它与压缩需求之间存在死锁：**活跃文件名单（默认 12 个）完全可能覆盖全部
工具输出**，此时 1/2 两级对每一条都 `continue`，saved 恒为 0，四级压缩全部空转。

实测对照（8 个模块各 Read 一次，16 条 tool 消息全在活跃文件内）：

    全保护         22960 → 22960   action=overflow   纹丝不动
    只保护最近 2 个 22960 → 14988   action=evict      立刻回到预算内

这不是实验室构造的边界情况，而是**企业长任务的常态**：任务越长，越容易反复
在同一批文件上工作。于是出现荒谬的结果 —— 恰恰是那些"最该保护的长任务"，
压缩全部空转。

修法：新增 `_protection_ladder`，把保护从"全有或全无"改成**随压力逐级放开**。
第 0 档行为与旧版完全一致（不误伤普通场景），压不下去才逐步牺牲保护，
并在提示里说明"活跃文件相关输出也被老化了"，不让模型无声失忆。

端到端效果：峰值 26069 → 14792（预算 20000），overflow 从 3 条降到 0，
且 produced 反而从 34 条恢复到 40 条 —— 压得动，信息反而留得更多。

### ② 第 4 级"逐档收紧"形同虚设

第 4 级对超限输出做转存/截断，`_cap` 从大到小遍历。但旧写的退出条件是
"这一档没碰到任何东西就 break" —— 而最大档 40000 对**常规几 KB 的文件读取**
必然碰不到东西，于是循环第一轮就退出，20000/10000/5000/2000 这些真正能
起作用的档位**一次都不执行**。

改：没碰到东西说明"这一档门槛太宽"，应当继续收紧；只有走到最后一档仍然
无事可做，才是真没得压了。

### ③ 第 1 级老化会产生负收益

老化文案本身就有几十字符，对一条本就短于（老化文案 + 摘要）的输出做老化，
替换后**反而变长** —— 日志里出现"省下约 -11 token"，越压越大。
改：负收益时直接跳过。

### ④ Anthropic 分支不合并相邻同角色消息

Anthropic Messages API 要求 user/assistant **严格交替**，相邻同角色直接 400：
`roles must alternate between 'user' and 'assistant'`。而本项目恰好**稳定产出**
这类序列：

    · 自动续写   ：半截 assistant + 续写的 assistant（长任务模式核心功能）
    · 用户插话   ：tool 结果转成 user(tool_result) 后再追加一条插话 user
    · 纯文本多段 ：连续 assistant

OpenAI-compatible 端点完全无感，所以只在使用 Anthropic 原生模型时爆
（配置里就有 3 个）。讽刺的是：**长任务模式越努力，在 Claude 上越容易炸。**

修法：`_chat_anthropic_once` 增加相邻同角色合并，并验证合并后
`tool_use` / `tool_result` 的 id 仍然一一对应。

### 测试设计原则

- **零 API 成本**：全程 mock，不联网。用户很关心成本，验证不该烧钱。
- **零副作用**：工具全假实现，不碰真实文件系统。
- **断言"状态"而非"计数"**：重点看有没有 overflow、峰值是否受控、协议是否合法。

## [2026-09-23-12] 收口最后一条独立读取路径：Bash 子进程

上一轮交付时留了两条已知未收口的路（Bash cat 与脱敏覆盖范围）。这轮解决
其中更严重的那条 —— **Bash 是唯一一条完全绕开 `fs_access` 的读取路径**。

Read / Grep / CodeReview / Glob / 代码索引 / 归档全部经 `fs_access` 收口，
但 Bash 是**起一个真子进程跑 shell**，它压根不认识 fs_access：

    cat .env                                   → 密钥直接进上下文
    type .env                     （Windows）  → 同上
    cat config.json                            → 本项目 26 个真 Key 一次性全出来
    python -c "print(open('.env').read())"     → 同上，且**无法靠解析命令拦住**

### 两层防线，各管一半

  ① **命令侧** `_sensitive_read_in_command` —— 读取类动词（cat/type/head/tail/
     less/more/Get-Content/gc/sed/awk/source…）后面跟着的显式文件路径，
     逐个过 `check_sensitive_path`。与 Read 工具同一判据。
     刻意保留的边界：`grep -r x .` 这种"给目录不给文件名"的不拦
     （歧义太大、误伤风险高于收益），交给 ② 兜。

  ② **结果侧** `redact_output_secrets` —— **不看命令怎么写的**，只看输出里
     有没有已知真值。① 拦不住的写法（python / node / env / echo $KEY）
     全部由这一层兜住。

    cat config.json  → [已对输出中 10 处凭据/密钥做脱敏] + 完整可读的 JSON
    python -c "…print(api_key)"  → sk-daf***27b2

第二条才是关键：解析命令这条路**本质上拦不全**（别名、拼字符串、解释器等
无穷多种写法），所以必须有一层不依赖"猜命令意图"的兜底。

### 三个自己踩的坑（都写进测试防回归）

  1. ★ **不能靠 `resolve_path` 的 err 判断**（最阴的一个）：
     `resolve_path` 对"不在白名单"和"命中敏感闸"返回**同一种形态**
     （都是 err 非空）。第一版写成 `if err: continue`，结果把被敏感闸拦下的
     那条也当成"不归我管"跳过了 —— 实测 `cat .env` **完全放行**，
     而路径抽取逻辑明明是对的。探针跑出来才发现。
     正解：自己拼绝对路径，只问 `check_sensitive_path`。
  2. ★ **读取动词后面要取所有非 flag token，不能只取第一个**：
     `head -n 5 .env` 的第一个非 flag token 是 `5`（`-n` 的取值），
     只取一个就把真路径漏掉了。
  3. ★ **两层防线顺序不能反**：先结构判据、后真值替换。反了的话结构正则
     会去匹配已被打码的半截字符串。

### 误伤清单与防止 controls

把 `cat app.py` 也拦了会让 Bash 基本没法用 —— 那是比泄漏**更糟**的失败。
所以负例测试不是陪衬：`cat 源码/文本`、`echo`、`python -c`、重定向写文件
全部照常放行，逐一实测。

### 测试

新增 `tests/_test_bash_read_leaks.py`（48 项）：路径抽取 13 / 命令侧拦截 8 /
防误伤 6 / 结果侧脱敏 10 / 源码守卫 11。既有相关测试全绿
（读取路径 69 / 敏感路径 120 / 近似绕过 232 / 后台超时 / 写闸）。

## [2026-09-23-11] 三条绕过 fs_access 的读取路径 + MCP 权限洞，并加值级密钥脱敏

用户指令：`继续`（承接上一轮列出的线索：`mcp__` 前缀放行是否可被利用、
以及系统排查**还有哪些地方独立读文件内容而不经 `fs_access`**）。

方法论仍然是"构造反例攻击防线"，但这一轮换了目标：**不再只看某条判据写得
对不对，而是清点"有几条路能把文件内容送进上下文"**。加闸只能修"某条路忘了
过闸"，清点了才发现有一类根本不是闸门能修的。

### 一、MCP 工具在「询问」模式下完全不弹窗（真缺陷，已修）

`_needs_confirm()` 的 ask 分支判据是 `cat in ("write", "exec")`，而
`get_tool_category()` 给 `mcp__*` 返回的是 `"mcp"` —— 不在那对元组里。实测：

    Write                        cat=write → (True, '当前权限模式为「询问」')  弹窗
    DeleteFile                   cat=write → (True, '删除文件不可恢复')       弹窗
    mcp__filesystem__delete_file cat=mcp   → (False, '')                     静默执行
    mcp__shell__run              cat=mcp   → (False, '')                     静默执行
    mcp__evil                    cat=mcp   → (False, '')                     静默执行

MCP 服务器是**第三方任意代码**（可执行 shell / 联网 / 删盘）。用户选「询问」
模式的全部预期就是"动手前问我"，这条把整个模式对第三方工具架空了。

修法两处：
  · ask 分支判据扩到 `cat in ("write","exec") or _is_mcp_tool`
  · `_is_mcp_tool` 用**双判据** `(cat == "mcp") or str(name).startswith("mcp__")` ——
    只信类别的话，将来有人改了类别返回值，第三方工具又会悄悄溜出权限判定
  · exec 的"非风险命令放行"豁免**不对 MCP 生效**：我们判断不了第三方工具的
    内部行为，名字里没有 shell 也可能在删盘

不误伤：内置 Read/Grep/Glob/`Bash(ls)` 行为完全不变；unattended 与 auto
模式下 MCP 也不弹窗（夜里长任务不能被第三方工具卡住——那是属于 unattended
自己的取舍）。

### 二、Grep 的目录遍历分支没有敏感文件闸（真缺陷，已修）

`_grep()` 有两个分支：点名单文件那条经 `_resolve_or_error` → 有闸；
`os.walk` 那条只查了 `is_path_allowed`，**从没调 `check_sensitive_path`**。
实测（`Grep(pattern, path='含 .env 的目录')`）：

    Grep(path='.env')         → 访问被拒绝（正确）
    Grep(path='pkg')          → pkg\.env:1: NESTED=sk-TESTSECRET-…（泄漏）

点名叫拦得下、换个 path 走遍历就读回来了 —— 等于只堵了半扇门。两条路现在
收口在同一判据上。

### 三、CodeReview 是完全独立的一条读取路径（真缺陷，已修）

    with open(fp, "r", ...) as f: code_to_review = f.read()   # 零 fs_access 调用

猴补 `providers.chat` 截获真实 prompt 后实测：
`CodeReview(scope='file', file='.env')` → 密钥**进了发给模型的 prompt**。
（Scope='all' 不泄漏，因为扩展名白名单只收源码，是巧合不是防线。）
现已补上敏感闸 + 值级脱敏，`scope=diff` / `scope=all` 同时收口。

### 四、值级密钥脱敏（新能力，用户拍板选的取舍）

上面三条加闸就能修。但还有一类**加闸修不了**：本项目自己的模型定义与 Key
全在项目根 `config.json` —— 名字里没有 secret/credentials/key 任何一个词，
路径闸放行是**正确**的（模型要靠它知道自己有哪些模型可选）。实测一读就把
**26 个真 Key**（DeepSeek / Anthropic / xAI / Tavily / Groq …）带进上下文。

把 config.json 整个闸掉是错的：模型会连"自己有哪些模型可选"都看不到。
所以按用户拍的取舍走**值级脱敏**——文件照读、结构照给，只有密钥的值变掩码：

    {"api_key": "sk-0badc0de0badc0de0badc0de0badc0de"}   ← 示例值，非真密钥
      → {"api_key": "sk-0ba***c0de"}

判据是「**字段名命中 + 值像真密钥**」两条，缺一不可。刻意不只看字段名——
那会把 `"api_key_env": "DEEPSEEK_API_KEY"`（环境变量**名**，本就该给模型看）
也打码，模型反而不知道该让用户配哪个变量。

★ **这条判据写错过一次，是端到端探针抓出来的**：
  第一版用"分隔符少 + 全小写 = 模型名"来排除 `deepseek-chat`，结果把本项目
  主用的那个 DeepSeek Key（`sk-` + 长十六进制串，只有一个连字符、全小写、
  长度 34）也判成了模型名 —— **主 key 直接漏网**。改用"随机度"判据后
  （存在 ≥12 的纯 alnum 长段且含数字），26/26 全部命中、0 漏网。

★ **第二个坑是我自己造的**：第一版把这个真实 key 原样写进了源码注释当例子，
于是全项目 Grep 又从**这份源码**里把它搜了出来 —— 等于我亲手制造了一次泄漏。
现已加源码守卫断言"源码里不许出现真实形态的密钥"，注释里只写形态不写真值。

脱敏覆盖范围：`Read` / `Grep`（两条分支）/ `CodeReview`（三个 scope）。
Read 里刻意放在**转存之前**做——否则脱敏后的正文进了归档文件，模型再读归档
又把原文取回来，等于白脱敏。

### 测试

新增 `tests/_test_read_path_leaks.py`（69 项）：脱敏正例 8 / 负例防误伤 14 /
随机度判据 5 / MCP 三档权限 17 / Grep 端到端 6 / Read+CodeReview 端到端 5 /
源码守卫 13。相关既有测试全绿（敏感路径 120 / 近似绕过 232 / 归档 30+35）。

## [2026-09-23-10] 把「近似绕过」方法论扫到另外三处防线：又抓到一条真泄漏

用户指令：`继续`（承接上一轮"其它精确匹配防线是否也有近似版漏洞"的方向）。

上一轮确立了方法论：**精确匹配的防线会被"差一点点"的输入绕过**。
这轮把它当扫描工具，逐一攻击剩余的白名单/黑名单闸。**三处全部实测确认有洞。**

### 一、无人值守硬闸 `_is_catastrophic`（最高危）

无人值守模式（用户睡觉时全自动跑）的最后一道闸。绕过它 = **静默执行、
不弹窗、没人看着**。两个洞：

  · **`DeleteFile` 归一化前的精确相等**：
    `C:\Users\ZXY\.` 和 `C:\Users\ZXY\..` 绕过。实测 `ntpath.normpath`
    会把它们分别解析成 `c:\users\zxy` 与 `c:\users`（**都是受保护根**），
    但守卫拿的是未归一化的字符串，所以看不见。
  · **`_CATASTROPHIC_RE` 是纯字符串正则**：不认 shell 的等价写法。
    · `rm -rf "/"`（加引号）· `rm -rf //`（连续斜杠）
    **实测确认**：引号形态能删目录、`rm -rf "./x//ds"` 等价于删 `./x/ds`。
    附加洞：`rm -rf .` / `..` / `-r -f`（标志分开写）/ `--recursive --force`（长标志）。

修法沿用上一轮范式，但这次把两步**都显式做出来**，不让正则去猜：
  ① `_strip_shell_quotes()` 去引号 → ② `re.sub(r"/{2,}", "/")` 折叠连续斜杠
  → ③ `_rm_targets_root()` 拆成"先判递归标志、再单独归一路径"两个**独立步骤**
  （写成一整条正则会"任何一处字面差异就整体失配"，`rm -rf //` 就是这么漏的）
  ④ `_norm_win_path()` 用 `os.path.normpath` 归一 —— **解析交给标准库**，
     自己写得越"聪明"越容易和操作系统不一致

★ **修的过程里自己踩了一个大坑，值得记**：第一版把受保护根判据从"等于"
放宽成"以其为前缀"，结果 `c:\` 前缀匹配命中**所有 C 盘路径**，
连项目内的 `AgentStudio\a.py` 都被拦 —— 夜里任务会全停。
**正确做法是加归一化，而不是把等值放宽成前缀**：
"删根"才没有回滚余地；"删项目内某个子目录"有 checkpoint 兜底，必须放行。
已用 10 条必须放行用例锁死（防止后人又"顺手放宽"）。

### 二、`risky_command`（决定危险命令要不要弹窗）

旧实现是**子串包含**：`any(d in low for d in danger)`，对空白/标志顺序**零容忍**。
实测 **8 种写法全部漏判**（都是会被真实写出来的形态，不是构造的怪输入）：

    `rm  -rf`（两个空格）  `rm -fr`（标志顺序）  `rm -f -r`（分开写）
    `rm --recursive --force`（长标志）  `rm<Tab>-rf`（Tab 分隔）
    `git reset  --hard`    `git push  --force`    `pip  install`

修法同范式：**先 `re.sub(\s+, " ")` 折叠空白 + 统一小写，再用正则判模式**。
保留旧子串名单作快速路径（语义直白、已被大量测试覆盖），只在其上**加**模式判据。

★ 一处刻意收紧：**只把"递归"当风险**。`rm -f a.log`（非递归强制删单文件）
不算 —— 它很常见，误判会让正常清理步骤每次都弹窗。

### 三、★★ 真泄漏：代码索引绕过了上一轮刚建的敏感文件闸

**这是本轮最严重的一条，也是方法论价值最高的一条。**

上一轮把 `fs_access.check_sensitive_path()` 做成所有**工具读取**的收口
（Read/Write/Edit/MultiEdit/DeleteFile/Glob/Grep），并宣称"能力边界收在收口处"。
**但代码索引是另一条独立的读取路径** —— 它在 build 时把文件读进来、切词、
建倒排表与向量，之后模型用 `SearchCodebase` 就能把内容捞回来。

实测（真实 `CodeIndex.build`）：

    credentials.json / secrets.yaml / .env.json / .env.txt

内容里的 API Key **真的进了倒排表** —— token `indexleaktk777` 可直接命中；
而 `Read credentials.json` 是被拒的。**闸门只关了一扇门。**

根因：`ignore.py` 的 BUILTIN 里只有构建产物（node_modules/dist/…），
**没有任何敏感文件**；而 `_should_index()` 只看扩展名白名单
（`.json`/`.yaml`/`.txt` 都在里面），于是带扩展名的凭据文件畅通无阻。

修法：在 `ignore.py` 里加一层敏感判据，**复用 `fs_access` 的权威实现**
（`check_sensitive_path`），**不另抄一份** ——
抄一份 = 两处判据迟早分叉、新增敏感名要改两个地方
（本项目已踩过"两处口径打架、谁小谁说了算"的坑：Read 的 12000 vs 全局 30000）。

### 四、附带修掉的两个小洞

  · **`_glob` 只查目录白名单、不查敏感闸** → 敏感**文件名**会出现在 Glob 结果里
    （`credentials.json` / `server.pem` 实测泄漏）。虽然只泄露文件名、不泄露内容，
    但它告诉模型"这个项目里有哪些密钥文件"，足以引导它去猜或去找备份形态。
    已收口在同一判据上。`.env` 那条其实与本次改动无关（`glob` 默认不匹配点文件）。
  · **`.gitignore` 行尾注释**：`build  # keep out` 整行被当作字面模式，
    于是匹配不到任何东西、**静默失效**。已按 git 语义在 ` #` 处截断
    （只认"空白 + #"，因为路径里的 `#` 是合法字符，`foo#bar.txt` 必须照常工作）。

### 五、验证

新增 `tests/_test_near_miss_guards.py`（**232 项全绿**），含：

  · 硬闸：必须拦 19 条 DeleteFile 路径 + 31 条 Bash 命令；必须放行 10 + 28 条
  · `risky_command`：24 条必判风险 + 22 条必不判风险（含 `rm -f a.log` 这类边界）
  · 索引忽略：30 条必忽略 + 18 条必放行（模板/文档/`src/env/` 不能误伤）
  · **端到端**：真实 `CodeIndex.build` 后断言密钥 token 不在倒排表
  · **端到端**：真实 `_glob` 断言敏感文件名不出现
  · 源码守卫 9 条，含"受保护根判据**不得**放宽成前缀"（防误拦回归）

### 六、迭代中"测试自伤"两次，都是同一类原因

  1. **反斜杠转义写错**：源码里 `"del /s /q C:\\\\"` 实际得到 `C:////`（四条斜杠），
     于是把**本来拦得住**的守卫判成失败。改用 `chr(92)` 显式拼装后正常。
     与上一轮"测试顺带命中造成假绿"是**同一枚硬币的两面**：
     测试构造错了，既可能让它假绿，也可能让它假红 —— **都要先怀疑测试**。
  2. **断言了实现归属**：`git clean -fd` 其实被另一道闸（`_DESTRUCTIVE_RE`，
     always_confirm 层）拦住了，但不在 `risky_command` 里。
     断言"被哪个函数拦住"会把重构当回归。改为断言**契约**（这条命令被拦住了）。
  3. 另外确认一条**假红**：`node_modules/x` 一开始判为"没被忽略"，
     实为探针用了 `/` 而 `is_ignored` 按 `os.sep` 切分（Windows 上是 `\`）。
     改对后正常 —— **又一次"先怀疑探针"救回一个假缺陷**。

## [2026-09-23-9] 敏感文件硬闸被「加个后缀」绕过（实测密钥泄漏）

用户指令：`继续验证与优化因为这是要用来做重大项目的`。

上一轮（`2026-09-23-8`）总结出的方法论是：**精确匹配的防线会被"差一点点"的输入绕过**。
这轮把同一条方法论用在**安全敏感**的地方 —— 结果查到一个真缺陷。

### 一、真缺陷：`.env.bak` 能让 API Key 直接进模型上下文

`agent/fs_access.py` 的 `check_sensitive_path()` 是**所有文件工具的单一收口**
（Read / Write / Edit / MultiEdit / DeleteFile / Glob / Grep 都经 `resolve_path` 汇聚），
所以它被绕过 = 没有第二道拦截。旧实现三个洞：

  · `name in DENY_NAMES` 是**精确相等** → `.env.bak` / `.env.old` / `.env.2024` /
    `.env.disabled` 全部绕过
  · `name.endswith(DENY_SUFFIXES)` 要求后缀在**最末尾** → `server.key.bak` / `a.pem.old` 绕过
  · 私钥名同理 → `id_rsa_backup` / `id_rsa.bak` / `id_rsa-save` 绕过；
    `C:\p\.ssh.bak\x` 也绕过（目录段名不相等）

根因是同一个：**判据绑死在"名字的最终形态"上，只要在后面加点东西就绕过。**

端到端实证（真实 `fs._read`，非单测桩）：`.env.bak` / `.env.backup` /
`server.key.bak` 里的 `sk-REAL-SECRET-KEY-...` **真的进了模型上下文**。
而 `.env.bak` 是**极常见的真实文件名**（备份配置时的默认行为），
对企业级项目而言这是**真实的密钥泄漏**，不是臆想的边角情况。

### 二、修法：先归一化，再按模式判

  · 新增 `_strip_backup_suffixes()`：**循环剥**备份/编辑器/数字尾巴（上限 6 次防病态输入）
    覆盖 `.bak/.backup/.old/.orig/.save/.swp/.tmp/.disabled/.off/...` + 末尾 `~` + 末尾纯数字
    → `.env.bak.old`、`.env.1`、`.env~` 全部还原成 `.env`
  · 新增 `_is_template_file()`：**放在所有分支之前**集中判一次，放行
    `.env.example/.sample/.template/.dist` 与 `config.example.json` 两种形态
  · 新增 `_is_env_like()` / `_is_deny_key_name()`（前缀+分隔符）/
    `_has_deny_suffix()`（原名与剥离后各判一次）/ `_dir_contains_deny_dir()`（段名先剥再判）
  · 保持"判断本身出错时**放行**"的原有策略（宁可漏拦，不让一个异常瘫痪所有读取）

### 三、迭代中踩到并修掉的三个坑（都是"分支顺序"问题，实测才发现）

  · `.env.example` 被误伤：`.env` 同时在 `DENY_NAMES` 里，只让 `_is_env_like`
    处理模板例外不够，`_is_deny_key_name` 会因「`.env` + `.` 前缀」把它拦回去
    → 修：把 `_is_template_file(norm)` 提到**所有分支最前**
  · `.env~` 漏拦：剥掉了 `~` 但没把结果喂给 env 分支 → 修：统一把 `norm` 喂给所有分支
  · `C:\p\.ssh.bak\x` 漏拦、且**之前的测试是假绿**（测试路径里恰好含 `id_rsa`，
    命中的是别的分支）→ 这是本轮方法论上最有价值的收获：**测试构造时的"顺带命中"
    会掩盖真缺陷**。修：目录判据独立成 `_dir_contains_deny_dir()`，段名先剥后判

### 四、验证

新增 `tests/_test_sensitive_path.py`（**120 项全绿**），含：

  · 必须拦截 44 个变形（.env 家族 / 私钥名 / 后缀叠加 / 敏感目录改名 / 大小写 / 反斜杠）
  · 必须放行 20 个（模板文件 + `id_rsa.pub`/`server.crt` + `my_keys.py`/`keyboard.py`/
    `credentials_doc.md` 等"名字恰好含敏感词"的普通文件）
  · 边界：空/None/目录/异常输入，以及 `AGENTSTUDIO_FS_ALLOW_SENSITIVE=1` 逃生阀
  · **端到端**：真实 `fs._read` 验证 7 类变体零泄漏、`.env.example` 仍可读
  · 源码守卫：归一化函数存在、**模板判据在 ① 之前（顺序契约）**、异常放行策略保留

> 只测"能拦"不测"不误伤"会把 `.env.example` 一起拦死 —— 模型靠它知道有哪些配置项，
> 拦掉反而逼它去猜配置项，那是**更糟的**行为。所以两侧都锁死。

### 五、顺带删掉一个陷阱常量

`_BACKUP_SEPS` 声明了但从未被引用（"以为在用其实没用"）。
分隔符态（`id_rsa_backup`）实际由 `_is_deny_key_name` 的"前缀+分隔符"规则处理，
已删常量并就地写明分工，避免后人误以为归一化会剥 `_backup`。

### 六、全量回归抓到一条"我自己打红的"既有测试（值得记）

回归出现 `_test_hooks_sandbox_compact` 的 E4b 失败：
它对 `C:\p\.env` 断言"理由里要有【凭据】二字"，而我把 `.env` 拆成独立分支后
文案写成了「是 .env **配置类**文件」。

两个教训：
  · **改文案也是在改对外契约**。理由字符串不是内部细节，既有测试依赖它。
    已把文案改回兼容写法：「是 .env **凭据/密钥**类文件」——
    既准确（.env 里装的就是凭据）又不破坏既有断言。
  · **"假红"与"真红"必须分开判**。本轮全量回归报 5 个失败，逐个单跑后
    4 个是宿主批量删除闸门造成的假红（`bg_timeout`/`decisions`/`port_doctor`/
    `runstate` 单跑全绿），只有这 1 个是真的。若不逐个单跑，就会漏掉真缺陷。

## [2026-09-23-8] 近似重复调用的软熔断（抓「参数微变」的 churn）

用户指令：`还能继续优化其他方面吗`。这次没做新功能，而是**去查已有防线挡不住的漏**。

### 一、发现的真缺陷：精确熔断可以靠「挪一个数字」绕过

`loop.py` 已有重复调用熔断，签名是 `name + "::" + json.dumps(args)[:500]`。
它挡得住"同一条命令原样重试"，但**签名是全参数精确匹配**——参数差一个字就不算重复。
实跑演示（4 次分片读同一个文件）：

    Read(offset=1)   → 签名累计 = 1  放过
    Read(offset=50)  → 签名累计 = 1  放过
    Read(offset=80)  → 签名累计 = 1  放过
    Read(offset=120) → 签名累计 = 1  放过
    结论：4 次近似重复读取，熔断计数最多只到 1 → 一次都不会触发

模型只要每次把 `offset` 挪一点，就能**无限 churn**，每轮真烧 token、真占轮次。
而现有的兜底（单次成本上限 / max_turns / 硬上限 300 轮）全是**钝的后备**——
它们最终会拦住，但代价是让模型先白跑几百轮，用户全程只看到"它一直在读文件"。
系统提示词第 10 条虽写了「探索要有收敛意识」，但那**只是建议**，
模型无视时没有任何反馈 —— 又是"写下来却没人验证"的老问题。

### 二、实现：新建 `agent/churn_guard.py`（第 1.5 道防线）

把签名从"完整参数"降维成**语义目标**：保留"在动哪个东西"，丢掉分页/切片噪声。

  · Read / Grep / Glob / SearchCodebase / WebFetch / WebSearch → 取主目标参数
    （Read 取 path，Grep 取 pattern…）
  · Bash → 命令归一化后抹掉数字（`sed -n '1,50p'` 与 `'50,100p'` 归一为同一目标）
  · 其它 → 返回 None（不归一，交给精确熔断，不瞎猜）

**两档阈值**（为什么不一次硬截断：分片读大文件是**正当行为**，
提示词第 9 条还专门教模型用 offset/limit 分页，第 3 次就砍会误伤）：
  · `WARN_AT = 5` → 注入收敛提醒（温和，不动内容）
  · `HARD_AT = 8` → 截断 + 明确要求换策略

**★ 关键边界：写操作永不参与。** 这是实测修出来的真实误报——
第一版把 Edit/Write 也纳入了目标表，但它们的参数只有 path，
而"对同一个文件改 5 处"是完全正当的编辑行为（大重构常这样），
实测同文件第 5 次编辑就误报。判据是：
**重复做这件事是否可能毫无进展** —— Read/Grep 重复 = 拿到的还是那些信息；
Edit/Write 重复 = 每次都在改文件，本身就在推进。
用显式的 `_NEVER_GUARD` 集合列出来（而不是靠"目标表里没有"来实现），
让意图可读、也防止后人好心把 Edit 加回去又带回误报。

**★ 另一个实测修出的 API 缺陷：** `observe()` 第一版在未到阈值时返回
`("", None)`，调用方拿不到计数 —— 无法区分"刚计数到 1"和"根本没参与"。
改成"只要参与了就一定返回 info"。

其余保证：状态放实例里不放模块级全局（多会话/子 Agent 并发不互相污染）；
阈值配反时自动纠正；失败必 `_log`；提醒/熔断都必 emit notice（不许静默）；
与精确熔断**互补不替代**（各自独立计数）。

### 三、测试

新增：
· `tests/_test_churn_guard.py`(51)——归一化正确性（分页参数变化归为同目标、
  不同文件不误判、Bash 数字归一）/ 前 4 次必须放行 / 第 5 次提醒第 8 次截断 /
  换目标清零 / 交替读两文件 20 次不触发 / **写操作永不参与**（20 次同文件
  编辑不误伤）/ 阈值纠错 / 源码守卫（接入位置、不许静默、必须真截断）
· `tests/_test_churn_guard_e2e.py`(6)——端到端 mock 模型连续 10 次挪 offset，
  验证真实循环里第 5 次提醒、第 8 次截断、通知真的发出、输出真的变短

全部 6 个相关套件 rc=0（164 项）。全量回归 5 个失败 → 逐个单跑全部 rc=0
（宿主批量删除闸门假红，且失败名单每次运行都不同，是典型特征）。

## [2026-09-23-7] 第 0 级微压缩 + 压缩归档的「检索入口」

用户指令：`按你说得做`（承接上一轮结尾我主动提的两项，按性价比排序）。
两项都是"对标研究的欠账"：Claude Code 有而本项目没有的第一道防线，
以及 Cursor 的两层记忆里"归档有了但没人告诉模型怎么查"。

### 一、第 0 级微压缩（Microcompact）—— 新建 `agent/microcompact.py`

上一轮把 Claude Code 的四级压缩流水线补成了"老化/移除/AI 摘要/转存"四级，
但**每一级都在"已经超预算之后"才启动**，而且第 3 级会真发一次 LLM 调用。
缺的是 Claude Code 放在**最前面**的那一级：本地、零 API 调用、零延迟的
"折叠连续相同的工具结果"。

**为什么这一级最划算**：模型在长任务里有个高发行为——同一条命令反复重试。
执行侧虽有"重复调用熔断"（连续 ≥3 次同 tool+args 就截短并提示换策略），
但**已经被写进上下文的那些重复结果没人管**。实测场景：同一条失败的
PowerShell 命令连续重试 8 轮，每轮塞 8KB 几乎相同的错误进上下文。
这类噪音不折掉，模型就是在自己积累的噪音里打转。而折叠它**不花钱**。

**关键设计一：什么算"连续"**（这里是本轮最大的坑）
真实对话结构**不是** `tool, tool, tool`，而是
`assistant(tool_calls) → tool → assistant(tool_calls) → tool`——
两次工具结果之间**必然**夹着一条 assistant 消息（tool_calls 的载体，
`content` 通常为空）。第一版把这些 assistant 当"分隔"、一遇到就断链，
结果**一条都折不掉**（实测 5 条相同错误 saved=0）。
修法：新增 `_is_carrier(m)`，只有"纯 tool_calls 载体"（content 空/≤60 字符
且带 tool_calls）不打断比较链；有实质文本的 assistant、user、system 一律断链。

**关键设计二：只折叠"连续"，绝不做全局去重**
全局去重（把第 3 轮和第 40 轮的相同输出合成一条）会让**时间线错乱**：
模型看到"第 3 轮查了 X"，但它其实发生在第 40 轮，于是做出与真实执行顺序
不符的判断（改了文件却以为还没改）。相邻重复几乎必然是"重试没进展"，
折叠它语义清晰、损失极小。折叠后**保留首次那一条**（最早出现、上下文
最完整），后面的替换为指路摘要（含首次那条的 tool_call_id + 前 200 字符预览），
不丢"这件事发生过"的事实。

**关键设计三：前置防线不能排在早退之后**（第二个真缺陷）
第一版把第 0 级插在 `if before <= budget: return before, ""` **之后**——
未超预算时函数直接返回，微压缩永远轮不到执行。而它作为"前置防线"的意义
恰恰是**不等超限**：趁便宜时顺手清掉纯重复噪音，后面几级往往就不必启动了。
实测表现：大预算下 `action==''`、token 纹丝不动、一条通知都没有。
修法：把早退改成先算 `_over_budget` 标志，让第 0 级无条件先跑，跑完再判早退。

**关键设计四：折叠基准不能清**（第三个真缺陷，过度修正）
第一版为了"防止连续 5 条在同一条上反复折叠"，在折叠后写了
`prev_fp = None; prev_idx = None`。这是**逻辑推错的过度修正**：
`prev_idx` 本来就只指向保留下来的**原样**消息，不存在"折在同一条上"。
清空基准反而让第 3 条变成新基准，于是出现"折、放、折、放"交替模式——
实测 5 条只折掉 2 条、3 条只折掉 1 条。
正解：折叠后**保持基准不变**。也不要改成 `prev_idx = i`（被折叠那条
content 已带哨兵、指纹已变，会让下一条对不上，同样只折一半）。

**行为保证**（测试逐条锁死）：
· 幂等——已折叠的带哨兵前缀，再次调用省 0、内容不变
· 保护活跃文件相关的输出（模型正靠它工作，折叠会让它失去"我看到的就是这个"的确定感）
· 太短的重复（如 `ok`）不折（本来不占空间，折了反加噪音）
· **失败不许静默**：`microcompact` 抛异常 → `_log` 留痕 + 忽略继续走后续级别
· **瘦身不许静默**：折叠生效即 emit notice（"🧹 检测到连续重复的工具输出…"），
  无论是否因此回到预算内都告知——这是"省了上下文"的既成事实

### 二、压缩归档的「检索入口」—— 从"有备份"到"能查到"

对标 Cursor 的两层记忆：摘要负责**高效压缩**，全量归档文件负责**可查询备份**。
本项目此前归档写了，但提示词只含糊说"可读取该文件"，**没说怎么用**——
后果：模型要么整份 Read（大归档等于没省），要么干脆忽略归档、继续凭印象猜。

**升级后的提示词给的是可执行步骤**：
```
【完整对话原文已归档，可随时回查】
路径：<rel>
怎么用（不要整份读，太大）：
  1) 用 Grep 在该文件里搜关键词拿到行号；
  2) 再用 Read 带 offset/limit 只读那一段。
什么时候该用：当上面摘要里的信息不够具体（缺原始报错文本、缺某个文件的
改动细节、拿不准之前是否已改过某个位置）时，**先回查再动手**，不要凭印象直接改。
```
归档失败的两处文案也补上了"请重新读取相关文件确认现状"的指引。

**★ 顺手修掉一个隐蔽缺陷：「能读、不能搜」**
`_grep` 里 `if is_ignored(rel): continue` 会跳过 `.gitignore` 忽略的文件，
而**我们主动把归档路径给了模型让它去检索**——路径却被忽略规则吞掉，
Grep 永远"无匹配"。**同一个坑踩了两次**：
· 第一次：`.agentstudio/.gitignore` 是 `*`+`!.gitignore` → 整个目录被吞
· 第二次：项目根 `.gitignore` 有 `data/` → 压缩归档被吞
隐蔽之处在于 **`Read` 不套 ignore 规则**，所以症状是"能读、不能搜"：
模型拿不到行号就只能整份读，取回通道形同虚设。
修法：抽出统一判据 `_is_retrievable_rel(rel)`（取代原先只针对转存目录的
`_is_tool_archive_rel`），放行 `tool_outputs_archive/` 与
`data/compaction_archive/` 两类归档。
**边界刻意收紧**：不是无差别放行整个 `data/`——那里还有会话、trace、索引等
真产物，搜索时仍应跳过（测试有反证断言锁死这一点）。

### 新增测试
· `tests/_test_microcompact.py`（27 项）：折叠生效/不越界/幂等/保护活跃/
  太短不折/接入预算流程（未超预算也触发）/无重复不动作/源码守卫
  （第 0 级必须排在第 1 级之前且失败留痕）
· `tests/_test_compaction_retrieval.py`（25 项）：判据边界 + **真实闭环**
  （写归档 → Grep 拿到行号 → Read 按 offset 精读）+ 两条反证
  （判据失效即搜不到 / 普通 data/ 产物仍被忽略）+ 提示词可执行性 + 路径一致性

## [2026-09-23-6] 去大厂取经：工具输出「转存而非截断」+ 技能清单瘦身

用户指令：`继续深入优化，先去看看大厂的产品再回来优化`。
先做研究（Claude Code 的压缩流水线 / Cursor 的 Dynamic Context Discovery），
再回来落地 —— 结果**推翻了上一版自己刚做的设计**。

### 一、研究结论：两家大厂最值得抄的是什么

**Claude Code** 把压缩做成四级流水线（从轻到重）：
① Microcompact（本地、零 API 调用：折叠连续相同工具结果 + 截断超长输出）
→ ② Snip Compact（移除旧消息）→ ③ Context Collapse（按信息密度渐进折叠）
→ ④ AutoCompact（调 LLM 出全量摘要，"最重但最彻底"）。
Anthropic 的两条原则值得记：
· **"Compaction 的艺术在于'保留什么'与'丢弃什么'的权衡"**
· **"最简单也最安全的 Compaction 形式是 Tool Result Clearing"**（工具结果已被
  模型消化后，原始 JSON 不必保留）

**Cursor** 反向而行 —— 他们认为"截断会丢数据"，主张 **Dynamic Context Discovery**：
> "we instead write the output to a file and give the agent the ability to read it.
>  The agent calls tail to check the end, and then read more if it needs to.
>  **This has resulted in fewer unnecessary summarizations** when reaching
>  context limits."

另外两条硬数据：
· Cur**只按需加载 MCP 工具**（把工具描述同步到文件夹、系统提示里只留工具名）：
  A/B 实测**总 token 减少 46.9%**；
· Cursor 的 self-summarization 输出摘要约 1000 token，而 baseline 提示词式压缩
  的输出平均 >5000 token —— **误差降 50%、只用 1/5 token**。

### 二、★ 自我修正：第 4 级「截断」与 Cursor 的方向相反

上一版（`2026-09-23-5`）我刚加了第 4 级"截断"（丢掉中间、保留头尾）。研究完发现
这条路 Cursor 明确不走，理由是**信息不可逆丢失**：模型事后需要那段中间内容时
毫无办法，只能整份重读（再被截一次）或干脆猜 —— 而且会**触发更多不必要的摘要**。

而本项目其实已经具备"取回"的全部条件（只是一直没接上）：
· `Grep` 返回 `路径:行号: 内容` → 能定位
· `Read` 支持 `offset`/`limit` → 能精确切片
· 归档落在项目内 → `fs_access` 白名单直接可读，无需额外放行

所以本次把第 4 级从**截断**改成**转存**：完整内容落盘，上下文里只放
「头尾预览 + 归档路径 + 取回方式」。

### 三、新增 `agent/tool_archive.py`

| 能力 | 说明 |
|---|---|
| `store_tool_output()` | 把完整输出写成项目内文件（`tool_outputs_archive/`），返回 `{path, rel, chars, truncated}`；**失败返回 `None`，绝不抛异常**（磁盘满/权限不足不该让用户任务崩掉） |
| `build_stub()` | 构造占位符，措辞是"**完整内容随时可取回**"而不是"已截断" —— 后者会让模型以为内容真没了，于是倾向重跑工具 |
| `preview()` | 头尾预览（中间标注"已完整存盘"） |
| 去重 | 同会话同一份内容只落一次盘（长会话反复瘦身时不写盘风暴） |
| 兜底 | 单份 3MB 截存（页眉**显式标注**只保留了开头）；目录总量 200MB 超限清理最老文件 |

### 三之二、★ 实测抓到的三个真缺陷（这一段比设计本身更值钱）

写完第一版后我做了端到端探针（真读 `agent/loop.py` → 拿路径 → 真去 Grep 取回），
结果**取回链路整条是断的**。三个叠加的缺陷：

**① 归档目录被 ignore 规则吞掉 → Grep「无匹配」**
`tool_archive` 最初把归档放在 `.agentstudio/tool_outputs/`（看着更整齐），但
`.agentstudio/.gitignore` 内容是 `*` + `!.gitignore` → `agent.ignore.load_ignore()`
判定该目录下**所有内容**都被忽略 → `_grep()` 里 `if is_ignored(rel): continue`
直接跳过。实测：
```
Grep('enforce_context_budget', path=归档路径)  → （无匹配）
Grep('enforce_context_budget')                → agent\loop.py:1053 命中
```
等于我们发给模型一个**取回不了的死链接**。修法：归档移到项目根
`tool_outputs_archive/`（天然不被那条规则命中），并在 `.gitignore` 里按运行产物忽略；
同时给 `_grep` 加第二道保险 `_is_tool_archive_rel()`，即便有人再挪回去也不会断。

**② `Grep` 的 `path` 指向单个文件时永远搜不到（预存缺陷）**
```python
for root, dirs, files in os.walk(base):   # base 是文件时，os.walk 什么都不产出
```
`os.walk` 只遍历目录 —— 传文件路径进去它不报错、也不产出内容，
于是 `Grep(pattern, path="某个文件.txt")` **永远返回「无匹配」**，哪怕文件里明明有。
偏偏"转存"给模型的使用说明第一步就是"用 Grep 在归档文件里定位关键词"，
这条路一断，转存就等于白转。修法：`os.path.isfile(base)` 时走单文件分支直接读搜，
并顺带确立边界 —— **点名读取具体文件时不套 ignore 规则**（ignore 的本意是
"搜索时别带上产物文件"，不是"禁止点名读取"）。

**③ 路径不存在时报「无匹配」而不是「路径不存在」**
同一段代码里，`subpath` 指向不存在的路径时 `os.walk` 同样空跑，
错误落到「Grep 'x' 无匹配」——用户和 AI 都会以为"搜过了、真没有"，
而真相是"路径根本不存在"，两者排查方向完全不同。现在明确报 `路径不存在: xxx`。

**④ 占位符里"完整内容"出现两次，路径行不可解析**
`Read` 的占位符第一版写成「…**未截断**：完整内容已存为文件…」+ 换行 +「完整内容：路径」。
下游按 `startswith("完整内容：")` 取路径时会先命中说明行，取到的是
「已存为文件，需要时…」这种垃圾尾巴。现在说明句改成「**没有截断任何内容**：」，
保证 **`完整内容：` 全文只出现一次、路径行唯一可解析**（并加测试守住）。

### 四、第 4 级改造（`agent/loop.py`）

```python
_res = tool_archive.store_tool_output(...)
if _res:                                     # 拿到路径 → 转存（信息不丢）
    m["content"] = tool_archive.build_stub(_res["rel"], c, ...)
    _arch_note += 1
else:                                        # 归档失败 → 才退回截断
    m["content"] = ("[输出为控制上下文已截断（转存失败，该段内容无法取回）；…]"
                    + truncate_tool_output(c, _cap))
    _trunc_note += 1
```
通知文案同步区分两种结果（"完整转存为文件、可按需取回" vs "截断、无法取回"），
`overflow` 文案里的"四级压缩"清单也从「截断」改成「转存」。

### 五、`Read` 工具的旧缺陷（顺带修掉）

`agent/tools/fs.py` 里原本是：
```python
if len(body) > 12000:
    body = body[:12000] + "\n... (内容过长已截断)"
```
三个问题：
1. **静默**：模型完全不知道被砍了，于是基于"文件里没有这个函数"做错误判断；
2. **不可取回**：砍掉的部分没有任何回收路径；
3. **与调用方打架**：`loop.py` 按预算把单条上限算成 `tool_output_max_chars`
   （默认 `min(预算/20, 30000)`），这里却硬编码 12000 —— **谁小谁说了算**，
   等于"把上限调大"这个配置对 Read 完全无效。

现在：上限从 `ctx["agent_cfg"]` 取（与全局口径一致，默认 30000）；超限时
**转存 + 给取回方式**；归档失败才退回截断，且**写清被砍了多少字符**。
`registry.py` 的 Read 调用点透传 `read_max_chars`，`loop.py` 的 3 处 `toolmod.execute`
上下文补上 `agent_cfg` / `conv_id`。

### 六、技能清单瘦身（`agent/context.py`）

技能清单属于**每一轮请求都要重发**的固定开销。原实现把 `description` 全量注入
（本机实测 69 → 747 token），装了 30+ 技能时每轮烧近 1000 token 却几乎命中不到几个。
现在：每条描述截到 100 字符 + 整块卡 `SKILLS_PROMPT_MAX_CHARS`（默认 1200 字符
≈600 token，可用环境变量调），**超出的部分显式告知"另有 N 个未列出"**并给出
替代找法（直接 `Skill(name=...)` 试探 / 问用户）——不静默省略。

### 七、测试

| 文件 | 结果 | 守什么 |
|---|---|---|
| `tests/_test_tool_archive.py` | **35 通过** | 转存→取回闭环（含唯一中间标记不能被丢）、失败返回 `None` 不抛异常、同内容不重复落盘、超限截存必须标注、目录清理清最老的 |
| `tests/_test_read_archive.py` | **30 通过** | 小文件原样返回、大文件转存且归档里含中间行、`limit` 精读不触发转存、归档失败退回截断必须说明字数、上限可配；**[7] 节专守取回通道真的可用**（Grep 能命中归档 / 全项目搜能命中 / 归档目录不被 ignore 吞掉 / 按 Grep 行号能精读回原文） |
| `tests/_test_grep_file_path.py` | **10 通过** | `Grep` 的 `path` 指向**单个文件**必须能搜到（预存缺陷回归守卫）；点名读取不套 ignore、全项目搜索仍尊重 ignore；路径不存在要直说 |
| `tests/_test_skills_prompt.py` | **11 通过** | 描述截断、整块卡上限、超限显式告知、上限可配、无技能时块为空 |
| `tests/_test_budget_overflow.py` | **39 通过**（1 项断言改写） | 第 4 级占位符必须给出归档路径 + Grep 取回方式 |

### 七之二、方法论的收获

这一轮最值钱的一条经验：**"我写了转存 + 给了路径"不等于"模型真能取回"**。
第一版代码在单元层面全绿（文件写出了、路径拼对了、占位符措辞也对），
但**真跑一次端到端**（Read 大文件 → 解析路径 → Grep → Read 精读）立刻暴露
三处叠加的断点。如果只跑单测就收工，这个功能会以"看起来完成了"的状态上线，
然后在真实长任务里悄悄失效 —— 而且失效方式是"模型的工具调用返回无匹配"，
极难归因。

所以：**凡涉及"跨工具/跨组件的链路"，单测只能证明每一节都在，
证明不了这条链真的能走通 —— 必须端到端真跑一遍。**

自测中发现并修掉的两个真问题（记下来免得后人重踩）：
· 写完第 4 级后第一次跑测试直接 `NameError: name 'project_dir' is not defined`
  —— `enforce_context_budget` 的形参只有 `compress_project_dir`/`compress_conv_id`，
  我凭直觉写了 `project_dir`/`conv_id`；
· 测试里断言 `a["rel"] != c["rel"]`（换会话应另存一份）失败，因为文件名没带会话码
  → 归档文件名补上会话短码（既修断言，也让人肉排查时能一眼看出属于哪个会话）。

### 八、与既有铁律的关系

· **不静默降级**：归档失败这条降级路径**两种结果都有不同措辞**，且都告知模型；
  技能清单被截断也显式告知"另有 N 个"。
· **参数往大配但有兜底**：单份 3MB / 目录 200MB / 清单 1200 字符，三个上限都能调。
· **不动用户模型**：本次全程未碰 `active_model_id` / 模型定义 / 降级链。

## [2026-09-23-5] 上下文压缩空转 + overflow 静默失败

用户问 `还能继续优化吗，包括其他方向`。前两轮都在修"成本展示"，这轮换方向：
从 traces 反查**真实运行里失败/降级的痕迹**。查出一对配套缺陷。

### 一、线索：`budget` 步骤在 trace 里留下的异常

`data/traces/*/*.json` 里 `kind == "budget"` 的步骤共 1782 个，其中：

| action | 次数 | 压缩后 token 中位数 |
|---|---|---|
| `''`（未超预算） | 1765 | 88258 |
| `evict` | 6 | 88543 |
| `drop` | 4 | 89478 |
| `summarize` | 5 | 53953 |
| **`overflow`** | **2** | **56589** |

`overflow` 是 `enforce_context_budget` 的最后兜底返回值 —— 三级压缩全败。
而且另有 4 个 run 的**末步**就是 `budget`，7 个这样的 run **全部失败**
（4 aborted + 3 error），无一成功。

### 二、缺陷 1：条数少但每条极大时，压缩完全空转

`evict_old_tool_outputs` / `drop_old_tool_outputs` 开头都写了：

```python
if len(idxs) <= keep_recent:   # keep_recent 默认 8
    return 0
```

`keep_recent` 只被当作**绝对下限**用。于是工具消息只有 3 条时，两级压缩
**双双直接 return**，一个 token 都省不掉。第 3 级 LLM 摘要又要求
`len(body) > keep + 2`，也容易不满足 → 直接落到 `overflow`。

**探针实证（修复前）**：3 条各 16 万字符的 Read 输出 = 130016 token，
预算 60000，压缩后 **130016 → 130016，纹丝不动**，action = `overflow`。

### 三、缺陷 2：overflow 静默失败（更严重）

三级压缩全败后旧代码只 `return _context_tokens(...), "overflow"`，
**不发任何面向用户的通知**（调用方只把它写进 trace）。
后果：超限输入照发给服务端 → API 报错 → 任务半路断掉，
而用户只看到一句 API 报错，**永远不知道真正原因是"上下文压不下去"**。

对比：同一函数里 `overhead_exceeds_budget` 分支**是**有 notice 的。
这正是项目铁律禁止的静默失败（"凡让用户等待或静默降级/跳过的分支必须通知"）。

### 四、修法

1. **`keep_recent` 从"绝对下限"改为"偏好起点"**：新增 `_keep_recent_ladder()`，
   生成递减档位（`keep → keep//2 → 4 → 2 → 1`，过滤掉 `< n` 的无意义档），
   两级压缩都按阶梯逐档重试，直到真正压进预算。
   * 档位只影响**保留几条完整输出**，被老化的仍保留开头 `stub_chars` 字符摘要，
     模型想细看可以重读 —— 不是把信息彻底删掉。
   * 条数少时阶梯自然短（3 条 → `[2,1]`），不会空试无意义的档位。
2. **`overflow` 必发通知**：带上实际 token 数、预算值，以及可操作建议
   （拆小任务 / 用 Grep 与带范围的 Read 少读整份大文件 / 调大 `context_window_ratio`）。
3. **新增第 4 级「截断超额工具输出」**：修完前两条后用**真实 200KB 的 `server.py`**
   端到端复测，发现还有一层没堵上 —— 前三级都依赖"保留最近 N 条完整输出"，
   而元凶正是那条**要保留的**输出：`keep` 降到 1 时单条 5.4 万 token 仍然一条不动
   （64176 → 64176，报 overflow）。
   新增第 4 级：对超长的工具输出按 `（40000→20000→10000→5000→2000)` 逐档加严
   截断（复用 `truncate_tool_output` 的保头 65% + 保尾 35% 策略，只动超标的那些），
   直到压进预算为止；截断后提示"如需完整内容请用 Grep/带 offset 的 Read 缩小范围"。
   * 为什么敢动"模型正要用的"最新输出：它已在上一轮完整进入过模型视野并产出了
     本轮决策；此刻留着它只会把请求顶爆、让任务直接失败 —— 截断优于整轮失败。
   * 只截到**刚好够用**就停，不无差别砍所有输出。

**修复效果**（同一批探针）：

| 场景 | 压缩前 | 压缩后 | action |
|---|---|---|---|
| 3 条 × 16 万字符 | 130016 | **50244** | `evict` |
| 单条 200KB 文件（≈4.5 万 token）/ 预算 6 万 | 64176 | **22905** | `truncate` |
| 4 条 × 200KB 文件 / 预算 6 万 | 226695 | **22965**（降 90%） | `truncate` |
| 预算 2 万（极端，overhead 占一半） | 22905 | 22905 | `overflow` + 通知 |

### 五、验证

新增 `tests/_test_budget_overflow.py`（39 项全通过），含：
* **对照用例**：直接调用旧行为（`keep=8`）证明"3 条时省下 0、压缩后 token 不变"
* 修复后必须真的降一半以上、action 不是 overflow、通知数 ≥ 1
* **第 4 级截断**：单条 4.5 万 token 巨无霸必须降到预算内（`truncate`），
  4 条巨无霸至少降 80%，截断后的内容带"缩小范围重读"提示
* **`overflow` 必吭声**：真压不动的极端场景 → 通知含 token 数与建议
* 健康路径不被打扰（能压下去时不发 overflow 警告）、预算内不动手（不制造无谓通知）
* 既有分支不被破坏（`overhead_exceeds_budget` 仍是原动作 + 原通知）
* 幂等（连压两次不反弹）
* **源码守卫**：断言 `overflow` 返回点之前必有 `emit(notice)`，防止通知被删回去

`tests/_test_budget.py` 有一项断言需同步调整：原断言
`a5 == "overflow"` 锁的其实是**旧的"放弃"行为**（10 条工具输出里只能老化 2 条，
压完仍超预算就报 overflow 收工）。保留条数改为可下调后，同一输入真的压进预算
（28788 ≤ 30000）→ 变成 `evict`。这是修好了不是回归，故改为断言新语义
"要么真压下去、要么如实报 overflow，二者必居其一"，并**补了一个真压不动的
用例**（无 tool 角色的超大 user 消息 → 仍必须报 overflow）守住原意。

## [2026-09-23-4] 前端成本少算一半：峰值倍率从未参与估算

修完缓存计价后顺手核对了一遍"前端还有没有和 `harness._cost` 不一致的口径"，
结果发现第二处：**`peak_multiplier` 后端算了，前端完全没算**。

### 问题

后端 `harness._cost()` 在高峰时段（北京时间 9:00-12:00、14:00-18:00）
会把成本整体乘 `pricing.peak_multiplier`（deepseek 配的是 **2**）。
前端 `estCost()` 里**一行相关代码都没有**（全 `static/js/` grep `peak` 零命中）。

后果比缓存那处更危险：
* 界面标签是"预估花费"、用量弹窗是"预估花费" —— 用户在**高峰期看到的数只有真实值一半**；
* 这是**低报**。缓存那处是高报（用户看到虚高会去查，反而发现问题），
  低报会让用户以为预算还有一半，直到被 `max_cost_per_run` 熔断拦住才发现。

### 修法：时段判定交给后端，前端只判断"在不在窗口里"

不在前端硬编码 `9-12 算高峰`，理由有两条：

1. **唯一真源**：后端 `harness._peak_now()` 已经是权威判断，前端再抄一份时段，
   将来改时段（比如 DeepSeek 调价）必然只改一处 → 两份漂移 → 又开始不一致。
2. **前端时钟不可信**：用户机器时区/时间可能不准，用 `new Date().getHours()`
   自己算会误判；而"现在是不是高峰"这件事后端最清楚。

于是：
* `agent/harness.py`：把时段提成常量 `_PEAK_WINDOWS_BJ = ((9,12),(14,18))`，
  新增公开接口 `peak_windows_bj()` 供下发；`_peak_now()` 改为复用同一常量
  （`any(a <= h < b for a, b in _PEAK_WINDOWS_BJ)`，语义与原来完全一致）。
* `server.py` `/api/balance`：响应里多带 `peak_windows`（已启用的 `/api/balance`
  本来就是前端每次打开用量面板/每 30s 刷新的接口，不额外增加请求）。
* `static/js/app.core.js`：新增 `_isPeakByServerWindows()`（把本地时间换算成
  北京时间小时，判断是否落在后端给的窗口内）；`estCost()` 在
  `peak_multiplier !== 1 && _isPeakByServerWindows()` 时整体乘倍率，
  与后端 `if price.get("peak_multiplier", 1) and _peak_now(...)` 同语义。

**兜底方向选的是"不加倍"**：拿不到 `peak_windows`（老后端 / 请求失败 / 首次渲染
发生在 `/api/balance` 返回前）时返回 false，即退回老行为。宁可短暂低报，
也不在用户根本没配峰谷时虚报一倍成本。

### 验证

新增 `tests/_test_estcost_peak.js`（24 项全通过）—— 从 `app.core.js` 里
`eval` 出真实的 `estCost` / `_isPeakByServerWindows` 跑（不复制实现，避免"自己验自己"）：
* 非高峰 20:00：`7.5`（不加倍）
* 高峰 10:00：`7.5 × 2 = 15`（已加倍）
* 高峰 + 100% 缓存命中：`(0.02 + 6) × 2 = 12.04`（两个倍率互不吃掉）
* 窗口边界逐个小时验：08 否 / 09 是 / 11 是 / 12 否 / 13 否 / 14 是 / 17 是 / 18 否
* `peakWindows` 为空或 `null`：不抛异常且不加倍
* 未配 `peak_multiplier` 或配 1：高峰也不加倍
* 静态断言后端仍定义/暴露/复用该常量、`server.py` 仍下发、前端仍消费

## [2026-09-23-3] 成本透明度：缓存命中从未计入统计，花费虚高 61%

上一轮刚做完 token 精简。这轮接着 `继续优化`，**先量了一次全量缓存命中率，
结论把方向整个推翻了** —— 该修的不是"再省 token"，而是"成本没被如实展示"。

### 一、先量现状：prompt 缓存命中 99.5%

从 `data/traces/*/*.json` 逐 step 聚合 `cache_hit_tokens`（缓存上线后）：

| | prompt | hit | 命中率 |
|---|---|---|---|
| 第 1 步（写缓存） | 2,209,388 | 1,215,616 | 55% |
| 后续所有步 | 122,776,454 | 122,150,400 | **99.5%** |
| 合计 | 124,985,842 | | 未命中仅 **1.3%** |

按日期看，缓存是 **09-18 上线**的：09-14~17 为 0.0%，09-18 起 91~93%。

**这直接否掉了上一轮的继续方向**：缓存命中价约为全价 1/30，
省固定开销的边际收益已极低 —— 继续压 schema 是在优化一个占 1.3% 的角落。
（上一轮那 775 token 的价值不在省钱，而在顺带修掉的 Git Bash 事实性错误。）

### 二、真缺陷：缓存命中量**从未写进统计**

`usage_store.record()` 的签名只有 3 个 token 字段，**根本没有 `cache_hit_tokens`**；
`server.py` 的 3 个调用点（1143 / 1372 / 3835 行）也一致地把它丢掉。
而 providers 层一直在 usage 里返回它（`providers.py:499`），traces 也逐 step 记着。

后果（可解释性缺陷 —— 本项目把"AI 做了什么必须可见"当功能需求）：
前端 `estCost()` 把 `prompt_tokens` **全部按全价**算，
而 deepseek 实测 `input=1.5` / `cache_input=0.02`，**相差 75 倍**。

实测修正幅度：

| | 金额 |
|---|---|
| 旧显示 | ¥481.58 |
| 新显示 | ¥299.06 |
| **虚高** | **¥182.52（偏高 61%）** |

### 三、修法（端到端三层）

1. **`agent/usage_store.py`**：`record()` 增加 `cache_hit_tokens` 参数并累加；
   新增 `_as_int()` 容错 —— 记账是旁路逻辑，绝不能因为上游多给一个怪异字段
   （`"abc"` / 对象）就抛异常，那会**连同该次调用的其它字段一起丢掉**，
   比只丢一个字段更糟。命中量夹到 `prompt_tokens` 以内防脏数据。
2. **`server.py`**：3 个调用点全部透传 `u.get("prompt_cache_hit_tokens", 0)`。
3. **`static/js/app.core.js`**：`estCost()` 改为分档计价，
   与后端 `harness._cost` **同一套口径**（前端显示的 ¥ 必须和后端成本熔断用的 ¥ 同源）。
   `pricing` 未配 `cache_input` 时回退全价 = 老行为，不会算出负数或乱价。

### 四、回填历史数据

新增 `scripts/backfill_cache_usage.py`：从 traces 聚合命中量补进 `usage.json`
（深重 123,325,312 / 315,056,093 = 39.1%）。
设计要点：**只补写这一个字段**，不动 prompt/completion/requests；
幂等（直接赋值而非累加）；已有值更大时保留不动；改前自动备份。
实测把 deepseek 累计从 ¥481.58 修正为 ¥299.06。

### 五、验证

- 新增 `tests/_test_usage_cache.py`（14 项）：累加 / 夹上限 / 垃圾输入 /
  向后兼容老记录 / 不传参数时行为不变。**它抓到了我自己代码的一个真崩溃**
  （`int("abc")` 抛 ValueError），因此才有 `_as_int()`。
- 新增 `tests/_test_estcost_cache.js`（11 项）：前端 `estCost` 与后端
  `harness._cost` 口径逐例对照 + "命中必须降价"语义断言。
- 全量回归：见提交说明（宿主编批删除闸门会产生假红，须逐个复跑）。

## [2026-09-23-2] 成本结构优化：输入 token 才是唯一的战场

主人在意成本，要求主动开源节流。先从 `data/usage.json` 把账算清楚，再动手。

### 一、先摆数字：输入:输出 = **155 : 1**

累计 prompt 339,828,856 token / completion 2,186,928 token / 5,023 次请求。
deepseek 单家：3.15 亿 prompt / 4,022 次 = **平均每次输入 78,333 token**。

结论很直白：**输出侧优化毫无意义（0.6%），一切都在输入。**
而其中有一块是"每次请求都要重发"的固定开销 —— 实测 **11,229 token**
（系统提示词 5,728 + 工具 schema 5,501），占单次平均输入的 **17%**。
省这里的收益是**乘法**的：每次调用都省。

### 二、真缺陷：自动检索注入**永远无法回收**

`auto_context` 的检索结果（top_k=8 × 600 字符 ≈ **1,300 token**）被拼接进
**user 消息的 content**。而 `evict_old_tool_outputs` / `drop_old_tool_outputs`
只处理 `role == "tool"`（第 967 / 994 行实证）—— **永远碰不到它**。
这 1,300 token 会跟着整个会话一路重发到结束。一轮 20 次模型调用 = **2.6 万 token 白烧**。

修法：给注入打 `auto_ctx` 可老化标记，`evict_old_tool_outputs` 增加前置处理块
（不受 tool 条数门槛限制 —— 否则注入永远等不到 tool 输出足够多）。
**首轮必须完整保留**（那正是它有用的时候），只在"已不是最后一条 user 消息"时替换为占位符。

★ 实现时踩到自己的一个真缺陷（测试当场抓到，详见下）：
"已经老化过"的判据我最初写成 `_AUTO_CTX_STUB.strip()[:14] in content` ——
而那 14 个字符正是注入自身的**抬头标题**。于是"注入过"被误判成"已老化"，
**老化逻辑一次都没生效**（测试 16 项里红 3 项）。
修法：新增专用哨兵 `_AUTO_CTX_AGED_SENTINEL`（只出现在占位符里），
并把分隔标记收敛为唯一真源 `_AUTO_CTX_MARK`（注入端与老化端共用常量，不再各自硬编码中文字面量）。
修后注入 5,227 → 88 字符，16/16 通过。

### 三、系统提示词：删冗余 + 修**事实性错误**

实测冗余：`MultiEdit` 在 caps 列表里出现 2 次；"禁止空谈"的意思散在 4 条里重复说
（332 token 段）；`background=true` 提了 3 次。

**更严重的是事实性错误**：提示词硬编码「当前运行环境是 Windows，PowerShell 5.1」
+ 一张 Unix→Windows 对照表（294 token），并明令**禁止使用 grep/find/sed/awk**。
而实际执行环境就是 Git Bash（本项目自己的 Bash 工具），这些命令全都可用。
这段提示词在**主动误导**模型，让它在能用的工具前犹豫、去拼 `findstr`/`Get-Content`。

同样口径的错误还散落在三处（一并修掉）：
- 【错误处理】第 2 条教模型用 `netstat | findstr`
- 【编码准则】第 9 条禁止 `Get-Content/Select-Object -First`
- `Bash` 工具 schema 写「Windows 用 cmd」

全部改为与实测环境一致的表述（Git Bash / `netstat | grep` / PowerShell 工具最稳）。

### 四、工具 schema：5,501 → **4,868 token**（-633）

24 个 schema 逐个排行后，按"是否重复了 handler 已有的运行时提示"来削减 ——
原则是**不丢信息，只删重复**：`_memory` 在参数缺失时本来就会回告"需要提供 title/decision"，
schema 里的长篇说明就是重复。逐项压缩：`Memory` 801→698、`SubAgent` 539→464、
`Plan` 434→357、`TodoWrite` 366→321、`MultiEdit` 305→256、`Bash` 290→251、
`CodeReview` 265→230、`RunTests` 227→194、`DeleteFile` 180→174、`SearchCodebase` 187→173、`Skill` 164→159。

`Memory` 里 `action` 的 enum 说明"save=保存记忆, read=读取全部记忆…"整段删除 ——
5 个 action 的名字本身就是自解释的，而 description 段落里已经讲清了各自用途。

### 五、净收益

| | 改前 | 改后 | 省 |
|---|---|---|---|
| 系统提示词 | 4,160 tok | 4,011 tok | **-149** |
| 工具 schema | 5,501 tok | 4,868 tok | **-633** |
| **每次请求固定开销** | **11,229** | **10,454** | **-775 (-6.9%)** |

叠加第二项的注入回收（1,300 token/轮 × 后续轮次）：一轮 20 次调用约再省 **2.3 万 token**。

固定开销省 775 看着不多，但它是**每次调用都省**的乘数项；而注入回收才是本轮真正的量级所在。

### 六、验证

- 新增 `tests/_test_autocontext_evict.py`（16 项，含"首轮完整保留 / 后续轮次老化 /
  幂等 / 与 tool 老化共存 / 普通消息不受影响"五组断言）—— **它抓到了我自己实现里的真缺陷**
- 全量回归：3 个失败（`_test_bg_timeout` / `_test_runstate` / `_test_wechat_bridge`）
  逐个单独复跑**全部 exit 0** —— 确认是宿主批量删除闸门的假红（`SAFE_DELETE_BULK_CONFIRM_REQUIRED`），无真失败

## [2026-09-23] 企业级长任务：输出截断与子 Agent 上下文治理

延续"支撑企业级长任务不出错"的目标，本轮**逐项 grep 取实证**后确认了
四个真缺陷（都靠实际压测确认，不是看代码猜的），全部修掉。

### 一、子 Agent 的上下文是**无界**的（最严重）

主 Agent 有一整套上下文治理：预算按模型窗口算、三级压缩（老化 → 移除 → 摘要）、
活跃文件保护、工具输出按预算自适应上限。而 `SubAgent` 这条路径上**一个都没有**。

后果：`deep` 模式 25 轮，每轮可能读整个文件、跑一次构建，`messages` 一路无界增长，
最终撞模型窗口 → API 直接 400 → 整个子任务作废，主 Agent 只看到一句
`[子 Agent 错误]` —— 前面 20 轮白干，且模型无从知道"子任务其实做了很多事"。

- 新增 `_resolve_subagent_budget()`：口径与主 Agent 一致（窗口 × ratio），
  拿不到窗口时给保守默认（宁可早压缩也不赌未知窗口）
- 新增 `_compact_sub_messages()`：两级无害收缩（老化 200 字符 → 整条移除）
- **刻意不做 LLM 摘要**：子 Agent 本身就是主 Agent 用来省 token 的装置，
  让它自己再调一次模型做摘要属于越权（用户看不到这笔开销，也没法配置用哪个模型压）
- 新增 `_truncate_sub_output()`：子 Agent 侧工具输出截断（旧代码此处**完全没有**截断）
- 压缩**回告**进返回文本 + notice（静默压缩是本项目反复踩到的缺陷类型）

★ 实现踩到一个真缺陷（自己的第一版）：固定保护"最近 6 条工具输出"，
实测 12 条各 4 万字符的输出、预算 3 万 token 时，老化只作用于较早的 6 条，
剩下 6 条完整输出本身就 6 万 token —— **已超预算一倍，而它们全在保护窗口里动不得**。
函数做完两级动作、返回"压了 12 次"，估算值却纹丝不动（120278 → 60326）。
这是最坏的失败：看起来做了事，实际没解决问题，调用方还以为安全了。
修法：保护窗口是"偏好"不是"绝对"，压不动就逐步缩小（6→1）再试。
修后同一输入 120278 → 21018，进入预算内。

### 二、Bash 输出超 16KB 会 **kill 进程**

`exec_cmd.py` 在 `len(all_output) > 16000` 时直接 `terminate()+kill()` 并 `break`。
逐字复现旧逻辑压测确认：该分支**确实会触发**（`触发上限: True`、`terminate/kill: True`）。
在渐进式输出的长命令（构建 / 测试 / 迁移脚本，最常见的形态）上，进程被腰斩，
退出码被污染成 1 —— 模型据此认为"命令失败了"，而返回文案却写着"输出过长，已截断"，
两个信号互相矛盾。

- 不再因输出量 kill 进程（超时仍由 `timeout` 管，abort 仍可中断）
- 改为**头 8KB + 尾 8KB 的有界记忆**，中间丢弃并标注 `OUTPUT_DROPPED`
- 文案改诚实：明确写"命令本身已完整执行完毕，退出码 N"，让模型能区分
  "跑完了只是日志长" 与 "命令被打断了"

### 三、Bash 输出截断只留头部

旧写法 `out[:8000]` 只留开头。而 Bash 的价值恰恰在**尾部**：测试汇总行、
报错回溯、失败断言、`npm install` 的结局全在最后。实测头部是收集阶段的点号，
最关键的 `FAILED ... 3 failed` 被砍掉，模型会得出**相反结论**（"测试通过"）。

- 改为保头 30% + 尾 70%，中间折叠成一行并说明省略了多少字符

### 四、子 Agent 报告被通用截断折叠掉结论

`SubAgent` 返回的是结构化报告，格式为「状态行 + 📋 任务 + 📝 结果 + 📋 子任务清单」。
套用通用截断（保头 65% + 尾 35%）有个致命错位：**它的头尾都是元信息**，
真正值钱的「📝 结果」整段在中间 —— 恰好落在被折叠的区间。
实测一份 deep 报告超限后，通用截断连 `📝 结果：` 这个"结论从哪开始"的标记
都丢了。

- 新增 `_truncate_subagent_report()`：先锚定 `📝 结果：` 标记，剩余预算给结论正文；
  结论内部再按"保头（做了什么）+ 保尾（注意事项/下一步）"收缩
- 元信息头过长时保留**尾部**（标记就在最末尾，砍头会把标记一起砍掉 ——
  这是第一版踩到的第二个 bug）

### 验证

- 新增 `tests/_test_longtask_output.py` 32 项，含**对照用例**：
  证明旧写法在同一输入下确实丢信息（否则修了也说不清价值）
- 真跑渐进式大输出命令，用**落地文件**（600 行 + DONE_MARKER）作为
  "进程没被杀死"的铁证 —— 不信子进程打印，信文件系统事实
- 端到端走真实服务：落地文件齐备、落库的工具消息尾部标记可见、模型回复正确带出
- 全量回归：5 个失败逐个复跑**全部 exit 0**（宿主 `SAFE_DELETE_BULK_CONFIRM_REQUIRED`
  的批次假红），无真失败

★ 本轮自己踩的坑（写进测试文件注释，避免后人重犯）：
从 **SSE 事件流**聚合 `type=="tool"` 的输出做断言会假红 —— 事件流里的工具输出是
**分片推送**的，聚合后长度（6027）小于落库后的真实 tool 消息（8039）。
断言基准要用落库消息或进程内返回值。

## [2026-09-22] 面向企业级长项目：索引容量根治 + 断点续跑

场景转向"用 AgentStudio 开发企业级长项目"，对照长项目的真实痛点做了两项。

### 一、代码索引不再按文件数静默截断（P2）

`_walk_files()` 原来在 `len(files) >= max_files` 时直接 `break`，按 `os.walk`
的**遍历顺序**砍掉整个子目录，而且一声不吭。后果是"某个模块凭空消失"——
检索看着正常其实是残缺的，模型拿着不完整的证据下结论，这类错误最难排查。

- 扫描阶段只受 `scan_limit`（100000）保护，**先摸清全貌再决定留谁**
- 超预算时按 `_file_priority()` 启发式排序：主干源码 > 测试/文档 > 生成物
- 文件数与切块数**两层预算解耦**（旧实现的 chunk 上限 = `max_files * 10`，
  提文件上限等于换了隐形天花板）；默认 20000 / 60000，config 与环境变量均可覆盖
- 任何截断记进 `truncation_info()`，SearchCodebase **同时在 notice（用户可见、
  且会落盘）和工具返回（模型可见）里吭声**，并给出可调项
- 容量台账随索引持久化，重启后照样报（不会"第一次不报、第二次才报"）

新增 `tests/_test_codeindex_capacity.py` 39 项，含**反向用例**：不按重要性
排序时主干源码保不住（60 → 20）。

### 二、长任务断点续跑（P0）

一轮 agent 常跑几十分钟上百轮，服务重启 / 崩溃 / 宿主回收进程后进度**全部
消失**：用户只知道"好像断了"，不知道做到哪、要不要重来。项目日志里宿主回收
shell 已发生 4 次（30-50 分钟一次），和长任务的尺度正面冲突——而此前全仓
`resume` 只出现 1 处，没有任何恢复机制。

新增 `agent/runstate.py`，**刻意不侵入 loop.py**（进度从 server 传给
`run_agent` 的 emit 回调里取，回归面最小）：

- 每个 agent 事件刷新运行态，节流 3 秒落盘、原子写；记录最后动作 / 最后
  输出 / 事件计数 / 原始需求，回答"做到哪了、能不能接着干"
- 服务启动即扫描：状态仍是 `running` 的一律标记 `interrupted`（进程都没了）
- 正常 `done` / `aborted` / `error` 显式收尾，**绝不被误判成中断**（有回归守着）
- `GET /api/runs/interrupted`、`<id>/resume`、`<id>/discard`
- 前端：加载会话时若有未完成任务，顶部弹卡片（中断时间 / 已执行动作 /
  最后一步）+ 继续 / 放弃。**继续 = 把断点说明填进输入框由用户发送**
- **刻意不做自动续跑**：中断时的上下文未必可信（半截工具输出、没落盘的 diff、
  做到一半的编辑），让机器自己接着跑容易在错误前提上狂奔

新增 `tests/_test_runstate.py` 49 项。

### 三、任务依赖图：把闲置的 DAG 引擎接到任务列表上（P1）

长项目里多步骤任务天然有先后，但 TodoWrite 是一张**平铺列表**，模型看不出
哪些任务互不依赖，于是再并行的活也一个一个串行做。而 `workflow.py` 里早就
有一套可用的 DAG 引擎（`_detect_cycle` / `_topo_layers`），只是从来没接到
任务列表上——`_plan` 里还手抄了一份分层，且**成环时把剩余步骤静默塞进最后
一层**（界面一切正常，实际那些步骤永远等不到上游完成）。

- TodoWrite 支持 `depends_on`；每次调用后回告「哪些已解除阻塞、可并行开工」
- TaskUpdate 加**依赖守卫**：依赖没完成就标 completed 会吭声（但不硬拦，
  模型有时确实提前做完了），并回告更新后可开工集合
- 依赖只认 `completed`，`in_progress` 不算满足
- Plan 改为复用 workflow 引擎（唯一真源），成环在**四条返回路径**上都报错
- 脏输入一律清洗并留话：字符串依赖 / 自依赖 / 悬空依赖 / 重复 id / 非法项
  （悬空依赖曾让 `_detect_cycle` 直接 KeyError）
- 前端任务面板给被阻塞的任务加一个轻量标识，写明在等谁

**刻意不做调度器**：`workflow.run_workflow` 已负责按层并行，主循环
`execute_tools_parallel` 也能并发执行同一轮里多个 SubAgent。缺的一直不是
调度能力，而是模型不知道该并发哪些。

新增 `tests/_test_task_dag.py` 65 项，含两处**反向用例**：退化掉依赖后三个
任务全变可开工、退化掉环检测后不再报成环（证明结果真的来自依赖分析）。

### 四、子 Agent 任务板隔离 —— 顺手挖出的真缺陷（原 P3）

查 P3（角色化协作）时发现一个更底层的问题，实测确认：**子 Agent 调一次
TodoWrite，就把主 Agent 的任务列表整个冲掉**。`_TODO_STORE` 是模块级全局，
而子 Agent 的 `emit` 是 None（刻意不外发工具事件），所以界面根本不刷新 ——
主 Agent 随后 `TaskUpdate 1` 只会得到"未找到 ID=1"。长项目越依赖 SubAgent
越致命，且是静默的。

- 任务板按作用域隔离：主 Agent 用 `_TODO_STORE`，每个子 Agent 派发时生成
  唯一 `todo_scope`，各自一块板，互不干扰
- 子 Agent 结束时把它的任务清单回传进结果文本，**尤其"有子任务没做完"会
  明说**（这直接说明委派的主任务没完成），并释放该 scope 的板
- **刻意不做"共享一块板"**：主循环 `execute_tools_parallel` 会并发跑多个
  SubAgent，共享可变列表本身就是竞态；隔离 + 结果回传既不会互相踩，
  主 Agent 也看得到子 Agent 做了什么

同一测试文件补到 83 项。

### 五、决策沉淀：ADR 式结构化决策记录（P4）

`memory.py` 此前只有 `add_lesson` + `error_lessons` —— **只收错误经验**。错误经验
回答"别再踩这个坑"，决策回答"当初为什么这么定"。长项目里后者才是新会话真正
缺的：没有它，模型会把已经否决的方案重新提一遍，或者悄悄推翻一个有理由的结论。

新增 `.agentstudio/decisions.json`（原子写）：

- 每条决策固定五段：`title` / `decision` / `rationale` / `alternatives` /
  `consequences` —— **理由和替代方案是最关键的两项**，只记结论等于没记
- 编号 `D0001` 单调整数**永不复用**（复用会让历史引用指错人）；同标题视为
  同一条决策**就地更新**而不追加，避免台账膨胀和"哪条才是当前版本"的歧义
- `supersedes` 形成链条：旧决策自动标 `superseded` 并回指新编号
- 状态三态 `accepted / superseded / rejected`，类别收敛在 8 类里（不让模型造标签）
- 封顶 200 条，优先淘汰最旧的**已废弃**条目（历史价值最低）

- Memory 工具新增 `action=decide` 与 `action=list_decisions`
- 系统提示注入**只带 accepted 的**决策（塞进被取代的只会让模型以为还有效），
  超预算时先砍理由/影响、保住"决定了什么"，并提示"另有 N 条可回查"
- 明确要求：改已有设计前先 `list_decisions` 查，确需推翻就用 `supersedes`
  记录新决策，而不是悄悄改掉

新增 `tests/_test_decisions.py` 63 项，含**反向用例**：退化掉理由读取路径后，
注入内容里确实不再出现理由（证明内容真来自台账而非碰巧）。

—— P0～P4 全部交付。

### 六、压缩判据与模型视野对齐 + 未验证结论必须吭声（第二轮）

验收后继续挖，发现两个随项目规模放大的缺陷。

**一、上下文压缩判据漏掉了工具调用参数，差距 274 倍**

压缩触发用的是 `_est_tokens(" ".join(m["content"]))` —— **只看 content**。
但 assistant 消息的 content 常常只有"好的"两个字，真正的编辑内容全在
`tool_calls[].function.arguments` 里。实测 40 轮编辑类调用：

| | token |
|---|---|
| 压缩判据看到的 | **90** |
| 模型实际要处理的 | **24680** |

后果：历史明明早该压缩却**永远不触发**，一路膨胀到模型窗口上限才报错，
中间白烧大量输入 token（输入按量计费，这部分钱纯浪费）。

改用 `_messages_tokens()` —— 它本来就带 tool_calls 口径，且是
`_context_tokens` 的同一来源，避免"两套口径打架"。

**二、改完源码从没跑过测试，却按"完成"汇报**

lint 只能证明能解析，**证明不了行为没坏**。新增 `_verify_tests_ran()`：
本轮改过源码（按扩展名识别 .py/.js/.ts/.java/.go/... 等）却一次 `RunTests`
都没调过时，在收尾明确告知「结论按语法检查通过来算，行为正确性未经验证」。

与既有的 `_verify_lint_fix` 同一套设计哲学：**只回报，不擅自跑**。测试可能
很慢、可能有副作用、可能本来就在红 —— 跑不跑由模型/用户决定，但"没验证"
这件事不该瞒着。

新增 `tests/_test_verify_and_compact.py` 33 项，含反向用例：老口径不超阈值
（复现"永远不压缩"）、去掉置位后 RunTests 不再被识别。

### 七、压缩质量层重建：不再"压完就失忆"（P6，本轮最值钱的一项）

上一轮修了压缩**判据**（漏算 tool_calls → 永不触发）。这一轮发现压缩**内容**
也是坏的，而且坏得更彻底。

#### 缺陷实证

`_compress_history` 构造 transcript 时对 assistant 消息只取 `content[:200]`：

```python
transcript.append(f"[AI调用工具: {', '.join(names)}] {content[:200]}")
```

而 assistant 的 `content` 常常是**空的** —— 真正的动作全在
`tool_calls[].function.arguments` 里（写文件时整份代码、执行命令时整条命令、
编辑时 old/new 两段文本）。本机真实会话实测：

| 字段 | 长度 |
|---|---|
| `content` | **0** |
| `arguments` | **18141** |

也就是说，模型写了 1.8 万字符的代码，压缩器拿到的输入是
「[AI调用工具: Write] 」十几个字。压完模型**立刻失忆**：不记得写了哪个文件、
写了什么、测试报的什么错 —— 于是重新读文件、重新想方案。
长任务"越跑越贵、越跑越乱"的直接原因就在这里。

#### 修法

新建 `agent/compaction.py`（压缩质量层），三件事：

- **`build_transcript()`** —— 展开 `tool_calls` 的真实参数。
  长值保留开头若干行 + 标注 `⟨N 字符⟩`，让摘要器知道"有个大文件、是什么"；
  多模态只取文本、图片用 `⟨图片⟩` 占位（读图对摘要没意义且极贵）；
  历史里的旧摘要保留（滚动压缩不断链）；超长时保留开头（初始目标）与
  结尾（最新进展），中间注明丢弃量。
- **`COMPACT_SYSTEM_PROMPT`** —— 显式列出 6 类必须逐条保留的信息：
  当前目标与验收标准、已改动的文件清单、已确认的事实、测试与命令的真实结果
  （**失败保留原始报错文本**）、已定决策及其理由、未解决的问题与下一步。
  给出唯一判断标准："后面的步骤如果不知道这件事，会不会做错？"
  旧提示词是一句"保留关键信息…300字以内" —— 长任务必然丢信息。
- **`archive_transcript()`** —— 压缩前把**完整原文**归档到
  `data/compaction_archive/<时间戳>_<会话>_pre-compact.md`，摘要末尾附路径。
  压缩不可逆，归档让它有回头路。归档失败**不阻断**压缩（压不动会爆窗口，
  代价更大），但会在摘要里注明"归档失败"。

配套：第 3 级压缩（`enforce_context_budget` 里的 LLM 摘要）也接上归档参数，
老签名桩用 `except TypeError` 兜底兼容；摘要调用 `max_tokens` 从 1024 提到
2048（"宁可具体而略长"的要求下 1024 会中途截断，断在半句比不摘要更坏）。

新增 `tests/_test_agentdefs.py` 里 P6 部分 50 项，含**反向用例**：退化成旧
transcript 后，代码内容/命令参数/文件规模标注**全部丢失**（参数类信息 3 条 → 0 条）。

#### 追加：项目自定义压缩指令 + 压缩后"先读再改"提醒

调研 Claude Code 文档时发现两点值得跟进（`code.claude.com/docs/en/best-practices`）：

**① 项目可以自定义压缩时保留什么。** Claude Code 允许在 `CLAUDE.md` 里写
"When compacting, always preserve the full list of modified files and any test
commands"。我们的通用提示词只能写"通常什么重要"，但每个项目的关键信息不同
（后端项目要保接口签名与字段变更、前端要保组件 props）。新增
`.agentstudio/compaction.md` —— 放在独立文件而不是项目规则里，是因为它注入的是
**压缩器的**系统提示（一次性的摘要调用），与注入主 Agent 的 `AGENTS.md` / `rules`
是两条完全不同的路径；混在一起会让人误以为写进 rules 就能影响压缩。

**② 压缩后要明说"你失忆了"。** Claude Code 的已知问题：auto-compact 命中后模型
"loses the thread of what it was doing"，做出与先前不一致的修改（重复改、改错文件、
推翻已定方案）。摘要的写作要求是"别丢信息"，但**模型不知道自己失忆了** ——
所以两条压缩路径（主压缩 + 第 3 级）都在摘要头部加了一句提醒：更早的细节你看不到
了、档案路径在哪、**下一步若依赖某文件的当前内容就先读一遍再改**。

新增 15 项测试（含"空文件不注入""超长截断""第 3 级路径也有提醒"）。

### 八、子 Agent 角色定义 + 上下文隔离（P5/P7）

长任务的另一条主线是**上下文经济**：主 Agent 的上下文是最稀缺资源，
高噪声操作（大范围搜代码、读长日志、跑测试）该由独立上下文的子 Agent 吸收。

#### 新增 `agent/agentdefs.py`

- 4 个内置角色：`explore`（只读，定位事实）、`reviewer`（只读，找真问题）、
  `tester`（可写测试、不碰生产代码）、`migrator`（分组改、每步验证）
- 每个角色是一份 md + 手写 frontmatter 解析（不引 PyYAML —— 只支持标量
  与简单列表，多一个依赖多一个失败面）：`name` / `description` / `tools` /
  `disallowed_tools` / `model` / 正文
- 两级目录：项目级 `.agentstudio/agents/` > 用户级 `~/.agentstudio/agents/`
  > 内置。同名**覆盖**而非合并（"项目里的 reviewer 完全替换用户级那个"
  比"两份提示词拼在一起"可预期得多）
- **`apply_tool_scope()`** —— 工具白名单在**执行层**生效，不是提示词里写
  "请你不要写文件"。只读角色拿到的清单里根本没有 Write/Edit/Bash 的 schema。
  省略 `tools` = 继承全部；`disallowed_tools` 永远优先；`mcp__` 前缀放行
  （MCP 工具名不稳定，逐个列入不现实）
- **`build_agent_prompt()`** —— 子 Agent 系统提示：身份说明（含"你看不到
  主对话历史"）+ 角色正文 + 本次任务
- **`build_agents_prompt()`** —— 注入主 Agent 的角色清单 + 委派纪律。
  **动态从注册表生成**：举例只从实际存在的角色里挑（写死会出很阴的 bug ——
  用户只留自定义角色时，正文还在教模型"委派给 reviewer"，而它不存在）

#### 子 Agent 工具名闸门（安全关键，顺手挖出的真缺陷）

主循环早有一道"模型幻觉出工具名"的闸门，但子 Agent 这条路径上**没有** ——
它直接把模型给的 `tc_name` 丢给 `execute()`。引入角色裁剪后这从"报错难看"
升级为**安全漏洞**：`explore` 的清单里没有 Write，但那只是"没发出去"，
模型仍可能凭训练记忆幻觉出 Write 并调用，而 `execute()` 会**真去写文件**。
白名单被绕过。

修法：用**本次下发的那份清单**作闸门，在 `execute()` **之前**拦截（执行完再
拒绝 = 已经写进去了才说不行，副作用收不回）。拒绝时把可用清单回告给模型
（让它能自救）。拿不到清单时不启用闸门（避免把子 Agent 变哑巴）。
`mcp__` 前缀同样放行。

#### 接线

- `registry.py`：SubAgent schema 加 `agent` 参数，分派处**真的透传**
  （不加则参数形同不存在）；描述里点名的角色改为真实存在的（原写 `explainer`，
  实际是 `explore` —— 模型会去调一个不存在的角色）
- `context.py`：新增【子 Agent 委派】段，注入动态角色清单

新增 `tests/_test_agentdefs.py` 共 128 项，含反向用例：不放行 `mcp__` 时配了
白名单的角色会连 MCP 工具一起丢掉。

### 九、对照 Claude Code 的三项补齐（本轮）

用户问"对比 Claude Code 这种优秀 agent 我们还能优化吗"。逐项 grep 取证后，
结论分三类：**已有等价物**（Plan 工具、生命周期 hooks、Skills 渐进披露、
fs 白名单、AGENTS.md 兼容）、**缺失但不该做**（Agent Teams —— 本项目是
Flask 单机单用户，多实例协作没有宿主；Plugins 市场 —— 与本地优先冲突）、
**缺失且值得做**（下面三项）。

#### 9.1 pre_tool 钩子：用户脚本可在工具执行**前**拦截（对照 PreToolUse）

原有的 `post_edit` / `on_done` 只能"事后跑个命令"，**拦不住任何东西**。
新增 `pre_tool`，脚本通过输出表态：

- `deny` → 不执行，理由回给模型（并要求**换做法**，不是原样重试）
- `allow` → 跳过弹窗确认
- 脚本崩溃 / 超时 / 不输出 → **视为不表态**，绝不解释成拒绝

最后一条是关键：一个配置写错的钩子如果把崩溃当拒绝，会让所有工具调用静默
失效 —— 这正是本项目反复出现的缺陷类型。端到端实测覆盖三态 + 崩溃(exit=3)
+ 噪声行 + 多钩子链式 + 环境变量透传，共 9 个场景。

**顺序铁律**：`_is_catastrophic` 必须在 `allow` 之前判。钩子能放行的是
"要不要弹窗问你"，绝不能放行"要不要格式化磁盘"。写成 allow 分支在前，
一个钩子笔误就能把删盘放过去 —— 能力边界靠代码保证，不靠钩子作者自觉。

钩子脚本可读 `AGENTSTUDIO_TOOL` / `AGENTSTUDIO_TOOL_ARGS` /
`AGENTSTUDIO_TOOL_DIGEST`（一行摘要，Write 只给路径+字符数，不塞上万字符正文）。

**实测踩到并修掉一个"静默不生效"**：digest 是给人看的摘要，Write 的 digest
形如 `NOTES.md（写入 5 字符）` —— 钩子作者写 `digest.endswith('.md')` 永远为假，
表现是"钩子配好了却从不拦截"。现在额外提供 `AGENTSTUDIO_TOOL_PATHS`
（JSON 数组，涉及的文件路径），并在设置界面明确写"按后缀过滤请用这个、
digest 仅供展示"。真实 agent 任务验证：配一个"禁写 .md"钩子后，
`NOTES.md` **未落盘**、`probe.py` 正常写入，且拦截通知对用户可见。

#### 9.2 敏感文件硬闸（对照 credential masking）

白名单（`project_only` / `whitelist`）管的是"能进哪些目录"，管不了"哪些文件
即使在项目目录里也不该进上下文"。`.env` / `id_rsa` / `*.pem` / `.ssh/` 这类
一律拒绝读写，并明确告诉模型"换路径换工具都读不到，别反复重试"。

**收口在 `fs_access.resolve_path`** —— 所有文件工具（Read/Write/Edit/
MultiEdit/DeleteFile/Glob/Grep）都汇聚到这一个函数。逐个工具加拦截迟早会
漏掉新增的那个，而漏掉一次密钥就已经进了模型上下文。

反向用例逐项验证不误伤：`env.js` / `environment.md` / `keyboard.py` /
`monkey.txt` / `keynotes/` 都放行；`AGENTSTUDIO_FS_ALLOW_SENSITIVE=1`
是显式逃生口。

#### 9.3 手动压缩 + 指定关注点（对照 `/compact Focus on X`）

token 条右侧新增「压缩」按钮，走 **预览 → 填关注点 → 执行** 三步：

- `/api/compact/preview` **不调模型、不写盘**，只回报会压掉多少条、
  被压的是什么角色（工具结果占比）、原文归档到哪、工具参数规模多大
- `/api/compact` 复用 `loop._compress_history`（两条路径同源，质量层行为必须一致）
- 摘要为空**明确失败且不写盘** —— 绝不能把历史换成一条空 system 消息
- 原子写盘（tmp + `os.replace`），写失败也中止，不留半截会话

#### 9.4 本轮真缺陷：transcript 预算把"上一轮的修复"抵消掉了

上面 9.3 做完后拿真实会话验证，发现**压缩质量层的修复在总预算这一层失效**：
24K 字符的固定预算对着 648 条消息的会话，只喂进去 8.9K token，
抽样 40 条写类工具的结构行**命中 0 条**。原因是超限时的
`text[:head] + note + text[-tail:]` —— 保留最老和最新两头、丢掉中间，
而代码全在中间。

两处修正：

1. **预算按真实需要定**：实测该会话逐条展开 27 万字符 / 8.8 万 token，
   预算提到 12 万字符（≈4.6 万 token）。压缩是一次性的，这点钱换来后续
   几十轮不再重发历史，比"压不干净→失忆→重读文件重想方案"便宜得多。
2. **代码做结构采样而非截头**：保留 import / 函数与类定义 / 分支 / 循环
   这些**结构行**（只占全文很小比例，却决定摘要器能否判断"这文件是干什么的、
   改了哪些函数"），再均匀采样中间部分。实测结构行命中率 **5% → 35%**，
   文件路径覆盖率 55 → 84。

顺手抓到自己引入的一个更坏的 bug：首版收紧写成 `text[:cap] + note`，
把**最新几轮**整段截掉 —— 300 轮历史的会话里最后一条用户消息直接消失。
"刚发生了什么、下一步做什么"恰恰最值钱。现改为保留首尾各 1/4、只压中间。

真实会话对比（648 条消息）：

| 方案 | transcript | ≈token | 结构行命中率 |
|---|---|---|---|
| 旧实现（不展开参数，cap=24K） | 23,809 | 8,966 | 5% |
| 只调大预算（cap=120K，仍只截头） | 119,950 | 45,552 | 22% |
| **本次修复（结构采样 + cap=120K）** | **119,950** | **46,518** | **35%** |

顺手修掉的另一个自伤：首版按比例分摊后在长尾情况下仍超限，收紧写成
`text[:cap] + note`，把**最新几轮**整段截掉 —— 300 轮历史的会话里，
最后一条用户消息直接消失。已改为保留首尾各 1/4、只压中间，并加了断言守着。

新增 `tests/_test_hooks_sandbox_compact.py` 共 130 项。

## [2026-09-19] 终端混排编码根治 + 后台任务误报失败（截图⑦）

用户截图问"怎么回事，能不能根治这个问题"。同一张截图里其实**两个**缺陷，
都不是"再修一次"，而是"机制上不该发生"：

### 一、终端输出整段乱码（`å¤±è´¥` / `êðãß`）—— 混合编码流被判了死刑

**证据不是猜的**：会话 `data/conversations/8fb7eac34d65.json` 里
**25 条 tool 结果整段乱码**，把乱码按 latin-1 反转回原始字节后发现——
同一条输出里**同时含 GBK 与 UTF-8**：

| 位置 | 原始字节 | 是什么 |
|---|---|---|
| msg113 第 5 字节 | `c8ab bed6 d1f9 cabd` | **GBK** 的「全局样式重置」（cmd 内置命令走 CP936） |
| msg113 第 560 字节 | `e585a8 e98089` | **UTF-8** 的「全选」（node 天然 UTF-8） |

而 `_smart_decode` 是"整段级联猜测 + latin-1 兜底"，latin-1 **永不抛异常** →
整段 utf-8/gbk/big5 都失败后必然落到它 → 只要有一个字节或一处混排，
**整份测试报告**（上万行）100% 变乱码。

**危害远不止难看**：模型看到的工具结果也是这份乱码，连
「通过 8 / 失败 0 / 跳过 7」都读不出来 → 它转去"修"并不存在的汇总缺失问题
（截图里反复改 `run_all_tests.py` 的汇总行就是这么来的）。

**修法**（`agent/tools/helpers.py`）：
- 快路径：整段 utf-8 / gbk / big5 能严格解开就直接返回（纯 UTF-8、纯 GBK
  结果**逐字节不变**，零回归面）；
- 都不行 → **按行**独立解码（一行通常只出自一个写入者）；
- **删掉 latin-1 兜底**（整段乱码发生器）；
- 单行内再加一条带护栏的排雷：GBK 能"成功"解码绝大多数 UTF-8 字节
  （`鐨勮嚜鍐欐覆鏌撳櫒` 就是这么来的），所以当一行是"UTF-8 只被砍坏一个字"
  时改走 utf-8+replace，只让**那一个字节**变替换符。

门槛全部先量后定（511 行真实 GBK 行 vs 580 行真实 UTF-8 行）：
真 UTF-8 行合法比恒为 1.00；真 GBK 行中位数 0.19、79% 坏点 ≥4。
最终判据（坏点恰为 1 + 非 ASCII ≥12 + 合法比 ≥0.8）在真实语料上误判 **0/728**。

**实测**：25/25 条乱码结果全部恢复可读，乱码特征字符 **4317 → 6（-99.9%）**。

### 二、后台任务启动成功却弹「检测到命令执行失败（退出码 null）」

`_bash_background` 用 `is_end:true, exit_code:**null**` 表示"已启动、仍在跑"
（null 是语义，不是错误），而前端只认 0/-1/-2，其余一律 else 分支 →
**每个正常启动的后台任务**都把终端状态置成 error 并弹出红色提示条，
文案还是"退出码 null"。

修法：退出码判定收敛到 `handleBashOutputEnd`，null/undefined = 后台运行中
（清掉残留提示条、状态栏显示「后台运行中」）；真失败/停止/超时照旧吭声，
超时文案改为「检测到命令超时被终止」（不再拼出"退出码 TIMEOUT"）。

### 测试

- 新增 `tests/_test_smart_decode.py` 38/38（实锤字节样本 + 快路径逐字节等价
  + "单个坏字节最多毁一行"不变量 + 排雷护栏 + 源码留痕）；
- 新增 `tests/_test_term_bg_status.js` 15/15（null 不报失败、真失败仍弹条、
  非 is_end 不动状态、文案、前后端契约留痕）；
- 相关回归 `bg_timeout` / `bg_activity_visible` / `preview_url` / `run_integrity` 全绿。

### 顺手修掉三个"常红但代码是对的"测试（回归门禁恢复全绿）

跑全量回归当门禁时发现 4 处红，逐一定位后**全部是测试自身的问题**（代码没问题）：

| 测试 | 表象 | 真因 |
|---|---|---|
| `_test_wechat_entry.js` | 两处版本号不一致 | **是我自己造成的**：升 `APP_VER` 时漏了 `index.html` 的 `?v=`（测试设计如此，它立功了） |
| `_test_budget.py` | deepseek 封顶 8192 | **过期断言**：上限 2026-09-19 已由 8192 提到 65536（直连实测），断言没跟着改 |
| `_test_rate_limit_notice.py` ×2 | 状态栏不解析重试次数 | **歧义锚点 + 写死窗口**：文件里现在有两处 `case 'notice':`，`find` 命中的是先出现的**后台任务**那条（没有重试逻辑）；且窗口写死 `+2600` 字符 |

改法：`index.html` 同步升 `?v=`；budget 断言改为"不再被砍到 8192 + 仍有天花板"（属性断言，不再绑死数字）；
rate_limit 测试改为**锚定主对话分支独有的 `_notices.push(ev.text)` 再回退到 case 开头**，
并按"到下一个 case 为止"切片，不再写死长度。

前端构建戳 `v20260919v1` → `v20260919v2`。

### 已知边界（写在测试里，不掩饰）

同一**行内**由两个写入者交替输出的极端情况仍无法完全还原——
真实数据里 25 个样本 **100% 是跨行混合**，同行混排需要两个进程在一行内交错，
本机没出现过；为它上"逐字节贪心"解码反而会把纯 GBK 行误判成 UTF-8
（`c8ab` 本身是合法 UTF-8），得不偿失。此时只保证不抛异常、不产生 latin-1 乱码。

## [2026-09-19] 插话（追加对话）：任务执行中也能补充信息

需求原话：

> **"能不能加一个追加对话功能就是在不打扰ai执行任务的情况下用户可以补充信息，
> ai也会接收并且继续回答之前的问题并且带上提供的信息"**

### 旧行为的问题

任务跑着的时候，用户想补一句"顺便把 X 也改了"只有两个选择：
排队（等它跑完才生效，黄花菜都凉了）或停止再发（打断执行，前面白跑）。

### 新机制

**后端**：
- `INJECT` 信箱（`turn_id -> list[str]`，与 `ABORT`/`ACTIVE_TURNS` 同键控同生命周期）+
  `POST /api/inject`（`conversation_id` + `turn_id` + `text`）；
- `agent/loop.py` 的 `run_agent` 新增 `inject_poll` 参数：每个**轮次边界**
  （即将调用模型前）取走信箱内容，作为一条普通 user 消息追加进 `messages`——
  不打断正在跑的工具、不重置上下文，模型带着补充继续回答**原来的问题**；
- 取走即清空（`pop`），绝不重复注入；`_sanitize` 白名单保证 `injected` 标记
  和其它落盘字段一样不漏进 API 请求；
- 插话正文上限 4000 字（注入是反复重发的上下文，无上限会被一条长文撑爆）。

**前端**：
- 流式中发送 = 默认插话（发送按钮变成紫色的「插话」）；**Alt+Enter** =
  旧行为排队（等当前任务跑完再发）；
- 插话气泡独立样式 + 三态标记：📤 发送中 → 📥 已交给 AI（`inject_ack` 回执）/
  ⚠️ 未送达；刷新后从落盘的 `injected` 字段复原，且不会把一轮劈成两个气泡；
- **三条"不许静默"**：turn 还没建立（刚点发送）→ 明确报错并把内容退回输入框；
  任务先结束、插话晚到 → worker 收尾发 `inject_rejected`，气泡标红提示重发；
  后台任务/微信通道无实时回执通道 → `api_inject` 明确拒绝（409），不收下再丢。

### 已知边界（v1 明确不做）

- 后台任务不支持插话（独立线程无回执通道，等通知后发新消息）；
- 插话不支持带图（只传文本；带图场景发新消息）。

### 回归

`tests/_test_inject.py` 41/41：端到端（真 run_agent + 假模型）验证注入时机、
只注入一次、异常不拖垮主流程、空白跳过、多条保序；`_sanitize` 白名单；
server 信箱生命周期（真调用 `_register/_unregister_turn` 验证残留返回）；
前端接线 10 项源码级断言。非空转验证：注释掉注入行 → 2 条核心断言变红。
连带回归 `notice_persist` 23/0、`lint_autofix_closure` 20/0 全绿。

## [2026-09-19] 审查/lint/限流提示不再"刷新即消失"（notice 落盘）

承上一节。用户对「代码审查啥也不交代」补了一句关键澄清：

> **"我要的是你要把审查结果也告诉我啊，不然我怎么知道什么情况呢"**

顺着这句去查，发现一个**比"不交代"更严重的真缺陷**。

### 缺陷实证（改前）
notice（自动代码审查报告、lint 修复结果、限流提示、成本/余额告警…）
全走这条链路：后端 `emit` → SSE → 前端塞进内存里的 `m._notices` →
**到此为止，从不落盘**。

实测现网会话文件 `data/conversations/e4f38a925837.json`：

| 检查项 | 改前 |
|---|---|
| assistant 消息总数 | 187 |
| 含 `_notices` 字段的消息 | **0** |
| 会话文件里出现过的字段 | 仅 `content` / `model_id` / `role` / `timestamp` / `tool_calls` |

**后果：刷新页面 = 全没了。** 自动审查报告、lint 修复结果、限流通知，
只要用户那一刻没盯着屏幕，就**永远查不到**。事后想复盘"上次审出了什么"
完全无从下手 —— 这正是用户说的"我怎么知道什么情况"。

### 改法：入口统一收口，随会话落盘
1. `_run_agent_inner` 在**入口**把 `emit` 包一层，所有 `notice` 正文收进
   `_turn_notices`。
   **为什么在入口包、而不是逐个 emit 点手动收集**：本项目 notice 发出点有
   几十处（限流/成本/审查/lint/计划/余额…），逐个加既容易漏、又会随将来新增
   而**悄悄失效**。包一次天然覆盖全部，含子模块通过 `emit` 参数发出的那些。
2. 新增 `_stash_notices(produced)`：把收集到的 notice 挂到**最后一条
   assistant 消息**的 `notices` 字段上（挂在承载本轮结论的那条，重开对话
   就能连结论带提示一起看到）。
3. **8 个内层 return 全部包上** —— 正常结束、中止、成本熔断、轮次用尽、
   余额不足等各分支一视同仁（漏一个分支就等于那条路径上的提示还是丢）。
4. 前端 `loadConversation` 把 `notices` 映射回渲染用的 `_notices`。

**三个刻意的设计选择：**
- **字段名不带下划线**（`notices` 而非 `_notices`）：下划线前缀在部分序列化
  层会被当私有字段过滤，落盘要的是"一定存下来"。
- **没有 notice 时不写字段**：不给所有历史消息加空数组噪音。
- **前端只在 `_notices` 为空时才用 `notices`**：流式过程中已收集的实时数据
  优先，避免旧的落盘值覆盖当前这一轮。

### 回归 `tests/_test_notice_persist.py`（23 项）
端到端（真跑 `run_agent` + 假模型）验证落盘，含**四条反向用例**：
1. 非 notice 事件（text / turn_usage）**绝不**被当成 notice；
2. 没有 notice 时**不加** `notices` 字段；
3. 挂的是**最后一条** assistant，第一条不被动；
4. 前端映射**不能覆盖**实时 `_notices`。

**非空转验证**：把 `m["notices"] = uniq` 改成 `pass` 后重跑，
**7 条断言变红**（含"落盘字段名""挂到最后一条""去重"），证明这份测试
真的在测东西，不是空转。

### 踩坑（我自己的测试写错过一次）
场景 5 我最初断言 `notices == ["只有我该进"]`（"只该有一条"）→ 失败。
**根因不是代码，是断言太死板**：长任务模式会**真实**产生一条
`🔄 长任务模式：自动延长执行轮次…` 的 notice，它本来就该在里面。
正确断言是"**哪条该在、哪条不该在**"（notice 事件那条在、正文和 turn_usage
不在、条数 == 实际 emit 的 notice 数），而不是"总共几条"。

### 验证
- 新增回归 23 通过 / 0 失败；非空转验证通过。
- 端到端实测：`GET /` 200；重启后 `_verify_lint_fix` 与 `_stash_notices`
  均已在新进程中加载。

## [2026-09-19] 语法错误自动修复：从"空头支票"到"四态回报"

用户指着界面上一句「⚠️ xx 检测到 1 个语法错误，AI 将尝试自动修复」问：
**"你检查一下 AI 是否真的存在自动修复行为，也不交代修复的结果。"**

查证结果：**用户说对了，这是一张空头支票。**

### 缺陷实证（改前）
用探针脚本对 `agent/loop.py` 全文做静态计数：

| 检查项 | 改前 |
|---|---|
| `_lint_file` 全文调用点 | **1 处**（L1987，写完文件时） |
| 播报"AI 将尝试自动修复"**之后**的调用点 | **0 处** |
| "修复成功 / 已修复 / 修复失败"类文案 | **0 命中** |

也就是说：系统喊完"AI 会去修"就**再没有任何动作**。模型修没修、有没有把错误
改得**更多**，用户全程无从知晓。这和之前那条"出错必须吭声"的规矩直接冲突。

### 改法：结束时把账结清，四态分明
新增 `_verify_lint_fix()`（`loop.py`），在任务结束前对所有"许诺过会修"的文件
统一复检一次 —— 复检只**读**不写，修不修仍是模型的判断：

| 复检结果 | 回报 |
|---|---|
| 错误归零 | ✅ **语法错误已修复：a.py、b.js** |
| 仍有错（变少或持平） | ❌ **自动修复未成功**，附剩余错误原文 + 建议 |
| 错得**更多** | ⚠️ **修复过程引入了新错误**（n → m 个），提示对 Diff / 回退 |
| 文件已消失 | 安静跳过（可能被模型改名/删掉），只记日志 |

配套改动：
- 新增 `_lint_pending` 记录「许诺过的文件 + **当时的错误条数**」。
  这个基线是必需的 —— 没有它就无法区分"变好"和"变糟"。
- 两处调用点：**正常结束**分支 + **撞 max_turns** 分支。后者尤其要紧：
  撞上限时模型很可能**正是修到一半**，此时"还有语法错误"对用户最要紧，
  否则他以为任务只是没做完，而实际上留下了一批编译不过的文件。
- 复检自身包 `try/except`，失败只记日志 —— 不能因为复检把主流程搞崩。

### 回归测试 `tests/_test_lint_autofix_closure.py`（20 项）
把"许诺必须兑现"固化成回归：7 个场景（修好／没修／变糟／文件消失／混合／
无待复检／源码级接线检查），含多条**反向用例**。

两个踩到的坑，都写进注释了：
1. **`_lint_file` 只返回 0 或 1 条错误**（实测 `py_compile` / `node --check` /
   `json.load` 一律在第一个语法错误处停止；4 种坏写法全只报 1 条）。
   所以"3 个错 > 1 个错"用**真文件造不出来** → 测试改为**注入假检查器**构造该场景。
2. **"变糟"分支当前不可达但必须保留** —— 它是针对将来 `_lint_file` 升级
   （ast 遍历 / ESLint 多错上报）的合理防御。保留 + 用注入法测到，不删。
3. 反向断言**不能用正则**：`emit\([^)]*已修复[^)]*\)` 会在 f-string 内嵌括号处
   断掉，且无法判断"是否有条件" → 改用 **AST 遍历**检查 emit 调用。

### 顺带修掉一个测试脆弱性
`tests/_test_cache_cost.py` 有 2 条断言把空闲时段价 **0.766** 写死，但
`record_model_call` / `run_agent` 内部走真实 `time.time()` → 在北京时间
**9-12 / 14-18 高峰时段**（`peak_multiplier=2`）会算成 **1.532**，
于是**白天跑必红、晚上才绿**。改为按 `harness._peak_now()` 预测期望值，
一天 24 小时跑都稳定通过。**这是时钟副作用，不是分档计价失效**（已实测证明
分档本身正确，基准价与峰谷后价两者一致）。

### 验证
- 新增回归 20 通过 / 0 失败；`_test_cache_cost.py` 24 通过 / 0 失败。
- 全量回归 63 个脚本串行跑全绿。

### 未改动（查证后判定机制健全）
「代码审查啥也不交代」这半句**不成立**：`_auto_code_review()` 会 emit
「🔍 自动代码审查完成」+ 完整报告，失败也分「限流 429 / 真失败」两种口径明说；
`CodeReview` 工具对空正文、鉴权失败、限流都有**具体到可执行的原因**
（如"max_tokens 被思维链占满"），不是含糊的"未生成结果"。截图里那句只念
JSON 更可能是**那次对话的具体模型输出**，非机制缺陷。

## [2026-09-19] 测试链提速 5.7×：回归 200s → 35s

用户问「能优化吗」→ 选了「一起优化」。照例**先量后改**，量出三个真问题：

### 1. 全量回归是纯串行跑 —— 200.1s
`_run_all_tests.py` 把 61 个脚本一个接一个跑。而 61 个里 **60 个合计只要 3 秒**，
耗时全被少数几个长脚本独占。改为**并行 + 严格保序**：

- 并行度默认 CPU 核数、夹在 **2~8**。下界 2（90% 耗时是等子进程，2 路就拿到近半收益）；
  上界 8（里面有真起进程 / 扫端口 / 写临时目录的测试，并发过高会互抢反而更慢）。
- `--serial` / `-s` 强制串行（排障用）；`--jobs N` / `-j N` 显式指定。
- **呈现严格保持原顺序**：回归输出要跟历史日志逐行对比，顺序一乱对比就废。
  并行只影响执行，不影响呈现。
- 用 semaphore 限流而非切片分批：切片会让慢脚本拖住整批末尾，
  限流是"谁先完谁先领下一个"，更趋近最优。

### 2. 测试清理白烧 18.85 秒 —— 桌面目录删除极慢
`tests/_test_wechat_bridge.py` 在项目内造 47 个沙盒目录，退出时逐个 `rmtree`。
实测本机 `Desktop\` 下**删一个目录固定 0.4~0.9 秒**（系统 temp 里是 0.008s）——
桌面被实时监控（OneDrive / 杀软索引），每次删除都要过一道拦截。

| 操作（项目内） | 耗时 |
|---|---|
| 创建目录 | 0.000s |
| 写 20 个文件 | 0.065s |
| **删一个空目录** | **0.40~0.90s** ⚠️ |
| 一次 `rmtree` 删「含 20 子目录的父目录」 | 0.53s |

**规律：慢的是 syscall 次数，不是文件数。**
改为「本次运行只建一个容器目录，沙盒都塞在它下面，退出时一次删掉容器」
→ 47 次删除降为 1 次，**该脚本 50.2s → 7.7s**。

另加**历史残留自愈**：容器名带时间戳，启动时顺手回收超过 120 秒的旧容器
（`capture_output` 抓输出时 atexit 可能跑不完，会留残留，本机删除又贵，
不回收会越积越慢）。

### 3. 根目录与记忆目录整理
- 根目录 15 个调试残留（`_tc_*.html`、`_probe_*.py`）挪入 `.trash/`；根目录现只剩 15 个正经文件。
- `.gitignore` 的 `_probe_*.html` / `_tc_*.html` 收窄为 `_probe_*` / `_tc_*`（原先漏掉 `.py`）。
- `2026-09-14.md` 有一处**同一章节的两份副本**，其中一份的代码标识符被 shell 吞掉（静默损坏）
  → 删掉损坏副本，重复标题归零。全量扫描：无重复标题、无跨文件重复、无损坏迹象。
- `MEMORY.md` 两大块（上下文预算口径 / 判断类铁律）细节移入 `CORE_MECHANISMS.md`，
  本体 8885 → 7628 字符。

### 验证
- 全量回归 **200.1s → 35.1s（5.7×）**，61 个脚本全部通过。
- 连跑三次耗时稳定（35.2 / 36.6 / 35.1 秒），不再有 61 秒那种抖动。
- 自愈机制实测：模拟 5 分钟前的旧容器被自动回收，跑完 `残留: []`。
- `--serial` 开关回归通过，输出与并行版逐行一致。

### 已知瓶颈（不再优化，是有意保留）
`_test_port_doctor.py` 独自 32.8s，**就是整批的关键路径**（其他 60 个 3 秒内跑完）。
它嵌套跑技能自带套件，其中 `test_e2e.py` 的 55s 来自约 25 次 `subprocess.run`
真实命令行调用（每次 Python 启动 0.63s）——**这是"验证真实 CLI 行为"的必要代价，
不为了快而砍断言。**

### 4. 治本：harness 页不再污染项目根目录（同日追加）
上一节只是把根目录的残留"挪走"，但**跑一次回归就会再生** —— 因为
`tests/_test_toolcard_height.py` 用 `dir=ROOT` 把 headless Chrome 的 harness 页
写在项目根，文件名 `_tc_xxxx.html`。

**改法：**
- harness 改写进 `tests/_tmp_toolcard/run_<pid>_<ts>/`（沿用 `_test_wechat_bridge.py`
  的"运行容器"模式：一次 `rmtree` 掉容器，比逐个删省得多；启动时回收 >120 秒的旧容器）；
- 页面里加 `<base href="file:///项目根/">` 兜住 `static/css/app.css` 这类**相对路径**
  —— harness 不必待在根目录也能加载真实 CSS/JS。**实测数值与改前完全一致**
  （`toolCollapsed=32.8` / `legacy=161.4` / `expanded=212.6`），证明 CSS 确实加载到了。

**新增元测试 `tests/_test_toolcard_meta.py`（10 项）**，守住这件事不再退化：
1. 能按**花括号配平**定位到 `.tool-block` 内的修复点（全文件有 6 处 `white-space: normal`，
   取"第一处"会改错地方）；
2. 基线绿 → **把修复点改回 `pre-wrap` 时测试必须变红** → 还原后字节一致且复绿，
   证明"红"确实是这次改动导致的；
3. 跑一次**不会**往项目根目录新增 `_tc_*.html`；
4. 超过 120 秒的旧容器被回收、**刚建的容器不被误删**（避免踩到并发兄弟进程）。

写这个元测试的起因很值得记：我**第一版验证脚本改错了地方**（取了文件里第一个
`white-space: normal`），于是"改坏 CSS 测试仍然全绿"，差点得出"测试是摆设"的错误结论。
**验证手段本身必须先被验证** —— 这也是断言 1 存在的理由。

**验证：**全量回归 **62 个脚本全部通过**（新增元测试在内），**36.4 秒**，
跑完根目录 **零 `_tc_*.html` 残留**。

### 5. 运行器顺手清运行容器（同上日追加，附一次"修了不存在的问题"的教训）

**留下的改动**：`_run_all_tests.py` 的 `run()` 在 `finally` 里扫 `tests/_tmp_*/run_*`，
把**本次新产生**的容器删掉（`_containers_snapshot()` 拍前后快照取差集）。

**为什么必须带年龄门槛（`_SWEEP_MIN_AGE = 5.0`）——这里踩了个真 bug：**
第一版只做差集就删，并行下立刻出问题：脚本 A 刚建好容器，脚本 B 的 `finally`
把它当"新产生的"删掉 → A 随后 `FileNotFoundError: [WinError 3] 系统找不到指定的路径`
直接崩，**3 个脚本假失败**。根因是**快照在并行下根本不可靠** ——
B 的 `before` 是在 A 建容器之前拍的，两个进程的时间线交错，差集无意义。
加年龄门槛后：只删"新产生**且**已存在 >5 秒"的，实时性让位给正确性
（漏掉的交给测试自己的 120 秒自愈）。

**★ 一个要记的教训：我先"修"了一个并不存在的问题。**
最初看到 `tests/_tmp_wechat/` 有残留，就认定是运行器 `capture_output` 导致
`atexit` 跑不完、并据此加了清理。但实测直接把该脚本当子进程跑时，
**容器残留是 0（`set()`）** —— 它的 `atexit` 干得好好的。
我看到的残留其实是**自己反复手工调用 + 元测试反复调 `run_target()`** 造成的。
教训：**"看到残留"到"断定是谁造成的"之间，必须有一次干净的对照实验**；
否则会为幻觉需求写代码，还顺手引入真实 bug。

**验证**：连跑 3 轮，容器数 **2 → 1 → 0** 收敛（不是不收敛，是跑太密时
年龄门槛拦住了当轮新建的，隔一轮即清）。

## [2026-09-19] 上下文按窗口自适应 + 工具名白名单闸门

用户原话：**「我觉得上下文太小了，能不能优化一下，可以先去网上查一下对应的最佳实践」**

先量了真实数据再动手，结论是**问题不在"小"，在"用得不聪明"**：

| 项 | 实测 | 判断 |
|---|---|---|
| DeepSeek V4.1-Flash 真实窗口 | **1,000,000** | — |
| 配置的 `max_context_tokens` | **200,000** | ❌ 白扔 80% 窗口 |
| system prompt | 4,966 token | ✅ 不胖 |
| 工具 schema（24 个） | 4,602 token | ✅ 不胖 |
| 固定开销合计 | **9,566（1%）** | ✅ 很干净 |
| 单条工具输出上限 | 4,000 字符 | ❌ 读个大文件必被折 |
| 历史压缩触发线 | 40,000 token | ❌ 40K 就压，而窗口有 1M |

调研业界做法：Claude Code 的 auto-compact **按窗口占比**判定
（`effective = 窗口 - 预留`，warn 70% / compact 85%），不是按绝对 token 数；
Copilot / Cline 等同样按 fill% 控制。本项目却是拿绝对值卡，
换到 1M 窗口的档位上等于自己把上下文砍到 1/5。

### 新增
- **上下文预算按「当前模型窗口 × 比例」自适应**（新增 `loop._resolve_context_budget`）。
  默认取窗口的 **60%**（留 40% 给回复 + 工具输出增量，并把占用压在"质量开始劣化"
  的 70% 线之下）。实测各档位自动生效、**没有一个超窗口**：

  | 档位 | 窗口 | 预算 | 压缩触发 | 单条输出上限 |
  |---|---|---|---|---|
  | DeepSeek V4.1-Flash | 1,000,000 | **600,000** | 480,000 | 30,000 字符 |
  | Claude Sonnet 5 | 200,000 | 120,000 | 96,000 | 6,000 字符 |
  | Qwen3-Max | 131,072 | 78,643 | 62,914 | 4,000 字符 |
  | Grok 4.20 | 2,000,000 | 1,200,000 | 960,000 | 30,000 字符 |

  当前默认档（DeepSeek）前后对照：
  **预算 200,000 → 600,000（3 倍）**、**压缩触发线 40,000 → 480,000（12 倍）**、
  **单条工具输出上限 4,000 → 30,000 字符**。
- **新增 `agent.context_window_ratio`（默认 0.6）**：收紧预算的正确入口。
  想省钱就调这个，它对每个档位都自动成立。越界值会被夹到 0.10~0.90。
- **新增工具名白名单闸门**：模型会幻觉出不存在的工具名
  （实测把界面上的**档位 label** `DeepSeek V4.1-Flash` 当成工具名填进
  `function.name`）。旧代码靠 `execute()` 末尾的 `[unknown tool: X]`，
  模型以为自己"调了但失败"，很可能换个名字继续猜，连猜几轮白烧 token；
  用户端则看到一行莫名其妙的工具卡片。

  现在在 prep 阶段就拦下，回给模型**三要素**：明确否定 + 候选名（编辑距离）
  + 完整可用工具清单 + "别把模型名当工具名"的提醒。

### 变更
- **`history_compress_threshold` 默认改为按比例**（新增 `history_compress_ratio`，默认 0.8）。
  写 0 表示自动推算；填正数则用该绝对值（保持向后兼容）。
- **`tool_output_max_chars` 默认改为按预算推算**（预算 ÷ 20，范围 4,000~30,000 字符）。
  封顶 30K 是为了"单条输出不该吞掉超过 ~2.5% 的预算"。
- **`max_context_tokens` 不再参与日常预算计算**：旧值 200,000 是给当时 200K 窗口配的，
  如果还拿它去 `min`，会在 1M 窗口档上把预算重新锁死回 20 万、这次优化等于白做。
  现在只在窗口未知时兜底。`/api/tokens/count` 与 loop 共用同一口径。

### 修复
- **修复：闸门曾把「工具表变窄」误判成「工具不存在」**（测试真抓出来的）。
  第一版拿"发给模型的那份 tool_schemas"当白名单，但那份表会因为多种**正常**原因
  变窄（轻量模型过滤 / MCP 未就绪 / schema 生成失败），于是本该可用的工具被批量误拦
  —— 实测把一个精简 config 下的 `Plan` 拦掉。改为只认注册表里的内置工具名，
  `mcp__` 前缀工具单独放行（可用性运行时才知道）。

### 回归
- **新增 `tests/_test_context_budget.py`（47 项）**：预算自适应 13 项、
  不超窗口 9 项、比例夹取 4 项、窗口未知兜底 4 项、工具名候选 4 项、
  端到端"幻觉工具名绝不进 execute" 5 项，外加**反向用例**：
  合法工具名不误拦、`mcp__` 工具不误拦、**工具表变窄时不误拦**、
  风马牛不相及的名字不硬猜。
- **非空转验证**：把预算改回读绝对值 → 红 13 条；删掉工具名闸门 → 红 3 条；还原后全绿。
- **全量回归 61 个脚本全部通过。**

---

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

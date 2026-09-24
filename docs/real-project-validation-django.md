# AgentStudio 真实大项目端到端验证报告（Django）

日期：2026-09-24 ｜ 验证人：小Q ｜ 目标仓库：django/django @ SSH 浅克隆 → `D:\realtest\django`（7091 文件）

## 验证方式

不碰 IDE、不走手工路径：驱动脚本通过 `POST /api/chat/agent`（SSE 流式）向运行中的
AgentStudio（unattended 模式，成本上限 ¥5）下发真实修改任务，全程只看 API 产出。
事后用 `git diff` + 独立 import 验证做账实核对，**不信任 agent 自己的汇报**。

## 任务 1（冷启动）：html.py 新增 strip_duplicate_spaces

| 指标 | 值 |
|---|---|
| 总耗时 | 604.9s，其中 **前 523s 是 Django 冷建索引**（7091 文件 → 620MB pickle，含 2 万 chunk 远程向量化） |
| agent 实际工作时间 | ~82s |
| 工具调用 | 30 次（Grep 定位 → Read → Edit ×2 → 写临时验证脚本 → 跑 → 装 asgiref → 重跑 → 删脚本 → 查 git status） |
| 改动 | `django/utils/html.py` +17 行，**git diff 证实只有这一个文件** |
| 独立验证 | 函数 import 实测行为正确（U+0020 折叠、tab/换行/NBSP 不动、非 str 抛 TypeError） |
| 检索表现 | 首个工具 Grep 一步命中 `django/utils/html.py`，零次试错 |

亮点：agent 主动发现 Django 运行期依赖缺失并 pip install asgiref 后重跑验证；正确指出单测落点
（`tests/utils_tests/test_html.py::TestUtilsHtml`，第 223 行 `test_strip_spaces_between_tags` 之后）；
拒绝加 `@keep_lazy_text` 并给出理由（惰性对象会绕过类型检查）。

## 任务 2（热启动）：version.py 新增 complete_version_to_dict

| 指标 | 值 |
|---|---|
| 总耗时 | **66.7s**（热索引，增量指纹比对秒过） |
| 精确成本 | **¥0.0466**（turn_usage 权威值：prompt 210,211 / completion 4,657 / **缓存命中 195,712 = 93%**） |
| 工具调用 | 22 次 |
| 改动 | `django/utils/version.py` +19 行，复用 `get_complete_version()`，git diff 证实无越界 |
| 独立验证 | 默认参数返回当前 VERSION dict ✓ / 自定义五元组 ✓ / 非法输入 AssertionError 与 get_complete_version 一致 ✓ |

亮点：
- auto_context 自动检索注入 8 段相关代码（有 notice 告知用户，符合"出错/动作必须吭声"铁律）；
- 自动代码审查跑完（quick 深度，评分 7/10），且诚实提示"本轮修改了源码但从未运行过测试"；
- **主动指出 DEP 20 边界**：2028 日历版本四元组会 `ValueError`（get_complete_version 本身接受 4/5 元），
  按"只复用不扩大改动"的要求先不处理并说明取舍——验证时实测确实抛 DeprecationWarning + 该边界，判断准确。

## 冷热对比与结论

| | 冷启动（任务1） | 热启动（任务2） |
|---|---|---|
| 总耗时 | 604.9s | 66.7s |
| 索引阶段 | 523s（一次性） | 增量比对秒过 |
| 每任务成本 | ~¥0.05（同量级） | ¥0.0466（精确值） |

之前给 8.5/10 的判断在真实企业级框架上得到验证：检索一步命中、改动最小且守文件内风格、
验证-清理-汇报链路完整、诚实报告边界与未验证项。

## 发现的问题（按优先级）

1. **冷建索引 8.7 分钟无流式进度**：首个模型调用前 build_repo_map 阻塞，用户在这 8 分钟里
   只看到"任务下发中"。索引完成后有 notice，但过程无进度事件。建议：冷建时按阶段发
   progress SSE 事件（walk 完成 → 分词 x% → 向量化 x%）。
2. **620MB pickle**（7091 文件 + 2 万向量）：Django 这种中型仓库已经这个体积，需留意
   加载内存（实测进程 RSS 2.4GB 含索引）。放大预算前先想清楚。
3. **Bash 工具实际是 cmd.exe**：系统提示声称 Git Bash，agent 实测 `pwd`/`ls` 失败后自行
   改用 Windows 命令绕过。提示与实态不一致，浪费了一轮试错。
4. （验证方自身教训）同回合对同一文件并行多个 Edit 会互相覆盖，编辑必须串行。

## 产物

- 任务1日志：`D:\realtest\django_run_log_run2.txt`
- 任务3日志：`D:\realtest\django_run_log.txt`
- 驱动脚本：`D:\realtest\driver_django_test.py`
- 实际改动保留在 `D:\realtest\django`（未回滚，可 `git diff` 查看）

---

# 附加轮：全接口打压与修复（2026-09-24 上午）

## API 接口面探测（33 项 smoke test）

- 31/33 正常；2 个 400 为正确参数校验。
- 确认的设计内行为：`fs/list` 只允许 home+默认项目根浏览；`file/read` 的 path 为项目相对路径。
- **修复的真实 bug：`gitpanel.git_diff(path="")` 拼出 `git diff -- `（git 128 报错）**，空 path 现在返回整仓 diff，含回归测试。

## Agent 任务压测（Django 仓库，逐级加压）

| 任务 | 内容 | 耗时 | 成本 | 独立验证 |
|---|---|---|---|---|
| A（medium） | 给 strip_duplicate_spaces 补真实单测 + 跑 runtests | 210s | ~¥0.05 | **25/25 tests OK**（我自己复跑） |
| B（hard） | slugify 新增 allow_dots 参数（默认行为零变化约束）+ 补测 + 跑 runtests | 213s | ~¥0.05 | **26/26 tests OK**；diff 极简、默认行为不变、组合参数正确（我复跑+功能实测） |
| C（hard，并发） | AgentStudio 自身 24 个工具只读盘点（与 B **并发**运行） | ~210s | ~¥0.04 | 工具数/注册表位置/分类全部属实（我对照 registry 抽查） |

并发运行（B+C 同时）未出现串话/锁死；C 的 SSE 驱动被宿主收割后服务端任务照常完成（runstate 正确落盘）。

## 第二轮发现并修复

1. **语义检索 hubness 污染**：13 字节 fixture（"django/django"）余弦 0.55 压过真代码 0.44，中文纯语义 top1 全是垃圾。修复 = 过短块（<32 有效字符）不进向量库 + 查询侧过滤；新增 `tests/_test_semantic_hub_filter.py`（9/0）。
2. **RemoteBackend trust_env**：宿主 shell 的 HTTP(S)_PROXY 让 embedding 探测全部走本地代理失败 → 索引重建向量全丢（08:44 实锤）。修复 session.trust_env=False，代理只认 config 显式配置。
3. **`.agentstudio/` 混进检索**（handoff.md 排到第 2 名）：加入 DEFAULT_DIR_RULES，实测污染清零。
4. **Bash 提示与实态不符**：shell=True 实为 cmd.exe，系统提示/工具描述却写 Git Bash——每个任务浪费多轮试错。已按实测重写；修复后最终验证任务 23 秒完成、零试错。
5. **冷建索引无进度**：新增「正在构建索引/构建完成」notice 对（get_stats 触发构建前后），回归全过。

## 遗留事项（需要主人）

- ~~智谱 embedding 余额耗尽（HTTP 429）~~ → **已解决**：主人一句"千问不也有embedding吗"拍板，切到 DashScope `text-embedding-v3`（千问 key 现成，实测 10 条/批可用，v3 约 ¥0.5/百万 token），写入 config.json 的 `embedding` 槽位。建议给 embedding 余额加监控提醒（balance_watch 目前只盯 LLM 余额）——仍待做。

---

# 千问切换轮：embedding 批次弹性修复（2026-09-24 下午）

## 背景实锤

切 DashScope 后首次全量重建：30207 chunks 编码跑了 **862s（14.4 分钟）**，最后一批 `ReadTimeout` 让 `encode` **整体 return 空**——30207 块颗粒无收（log 内无一行 [semantic] 已编码；pkl 63MB 但零向量）。这是"单批失败拖垮整体"的真缺陷：前面 14 分钟的成果全作废，还可能反复白烧钱重编。

## 修复（`agent/embeddings.py` + `agent/codeindex.py`）

1. **单批失败重试 3 次**（`_BATCH_RETRIES=3`，指数退避 `_RETRY_BACKOFF=2`），read 超时 60→120s。
2. **失败批只占位不拖垮**：重试仍失败的批次用空向量占位（`out.extend([[]] * len(batch))`），保留其余全部成果；下次增量构建会自动补齐这些块。
3. **dim 取首个非空向量**（原来是取第一个，遇到占位空向量会算错维度）。
4. 回归：`tests/_test_embedding_batch_resilience.py` 8/0；semantic/ledger/codeindex 全过。18 条实测 18/18 向量。

## DashScope 适配细节（同轮修）

- **批量上限 10**：实测 25/64 条 400、10 条可用 → `RemoteBackend` 支持 `batch_size`，DashScope 端点自动设 10。修复时曾漏改切片窗口（`texts[i:i+BATCH_SIZE]` 未跟 range 同步），实测抓出后统一为 `self.batch_size`。
- **代理陷阱**：宿主 `HTTP(S)_PROXY` 曾让探测走本地代理失败 → `session.trust_env=False`（上一轮已修，本轮重建受益）。

## 验证（实测结果）

- 全量重建：**1575.6s（26.3 分钟）成功**，向量库 **30207/30207 满编**（pkl 63MB→340MB）；对比上一轮 862s 编完却因最后一批超时全量作废——多花的 12 分钟是 120s 超时 + 重试兜底的真实代价，换回"零成果作废"。
- 热查询 **1.0s**（重建期间首个请求 1580s，属冷建；第二次查询即热）。
- 中文语义质量（对照上轮"top1 全垃圾"）：
  - 查询「版本五元组转字典」→ #3 `django/utils/version.py`（正是五元组转字典的实现文件），另有对应测试文件；
  - 查询「中间件如何注册处理请求」→ #1 `tests/middleware/test_security.py`、#2 `tests/middleware/tests.py`、#4 `docs/topics/http/middleware.txt`、#5 `django/contrib/messages/middleware.py`，前八名全部 middleware 相关。
- 日志实锤：`[semantic] 已编码 30207 chunks（27298K chars，向量库 30207/30207）`。
- 相关提交：`7ba7234`（批次弹性）、`bfe5eff`（ignore .agentstudio）、`0315641`（本报告）。

---

# embedding 预算监控轮（2026-09-24 中午）

## 需求与方案

主人拍板给 embedding 加跨阈值提醒。先实测：`sk-ws-` key 对 DashScope 的
`token-plan/balance`、`coding-plan/balance` 均 404——**余额远端查不到**。
方案改为**本地用量台账**：编码响应自带 `usage.total_tokens`（真实计量），
按单价估算当月成本，跨阈值提醒一次。

## 实现（`agent/embedding_ledger.py` 新模块 + 三处接线）

- 台账落 `data/embedding_usage.json`（按月桶，tmp+os.replace，损坏静默重建）；
- 阈值 `embedding.cost_threshold_cny`（默认 0=关；本机配 10 元），单价
  `price_cny_per_mtok`（显式配置 > 模型查表 v3=0.7 > 兜底 1.0）；
- 提醒三通道：agent 循环每轮 notice（不打断任务）、搜索响应
  `embedding_alert` 字段、`GET /api/embedding/usage` 查询 + `/reset` 重置；
- 语义对齐 balance_watch：跨阈值提醒一次，同月不重复，月末滚动/reset 重武装；
- 记账是旁路逻辑：台账写失败/损坏绝不打断编码（测试实锤）。
- 测试 21/0（`tests/_test_embedding_usage_alert.py`）。

## 顺带抓出的两个真 bug（都在烧真钱/拖时间）

1. **账实核对永久误判**（`7ba7234` 之后引入的检查的反例）：Django 有 622 个
   空 `__init__.py`——指纹了但天然无 chunk，旧判据把 `chunked_files(3597) <
   指纹数(4219)` 一律当"意外残缺"→ **每次重启后首次检索都全量重建+全量重编码
   （26 分钟 + ~¥9.5 API 费）**。修复：构建记录 `no_content_files`，三处核对
   （is_index_fresh / _try_incremental / _check_ledger_consistency）共用
   `_ledger_healthy` 权威判据；legacy 索引保守一回，存盘后走精确判据。
   测试 10/0（`tests/_test_ledger_healthy.py`）。
2. **供应商故障时的雪崩延迟**：DashScope 对本 key 返回 400 Access denied
   （风控）后，每个查询都被"探测 3 次重试"拖 20 多秒。修复：连续 5 批全败
   熔断本会话 + get_backend 负缓存（探测失败也记 key）。实测熔断后查询 0.0s
   降级 BM25。

## 部署状态

- 修复后实测：重启后首次检索 29.4s（=340MB pickle 热加载，**不再重建**），
  向量库 30012/1024/remote 满血，top1 精确命中；后续查询熔断秒回。
- **遗留（外部）**：DashScope 当前对本 key 全面 400"Access denied, account
  in good standing"——疑似突发大量编码请求触发风控。向量检索会在供应商
  恢复后自动回来（进程重启即重试）；期间检索自动降级 BM25 不中断。
  需要主人去阿里云百炼控制台确认账户状态。
- 提交：`e43aff8`。

---

# 性能优化轮：三项 ROI 落地（2026-09-24 下午）

## 先破案再动手：655ms 的真凶不是 BM25

cProfile 实测（Django 30k chunks）：BM25 postings 驱动打分本体只要 **7ms**
（上轮已优化）。带向量路径实测 **~770ms/查询且与查询内容无关**（拼错词同价）
——常数开销，真凶是 `_semantic_scores` **每次查询把 N×1024 的 Python 浮点
列表重新 np.asarray**（3 万 chunks = 3000 万次浮点装箱）。

## ① 向量矩阵缓存（769ms → 11.5ms，67 倍）

- `CodeIndex` 增加 `_vec_mat/_vec_mat_ids/_vec_version`，`_bump_vec_version()`
  在全部 6 处 `_vectors` 变更点（load/全量/增量删除/编码写入/dim 变更清空/
  无后端清空）失效缓存；首次查询付一次性打包成本，后续全走缓存。
- 正确性抽查：英文 hybrid、中文纯语义 top 与优化前逐项一致。
- 10 万文件级（300k chunks）的矩阵重建成本按比例放大 ~10 倍，此缓存就是
  655ms 日用无感化的主修复。

## ③ PageRank 局部重排（万节点图 97ms → 3ms，32 倍）

- 数学依据：rank 影响沿反向边每轮传播一跳，t 轮迭代后 t 跳外文件 rank 不变。
  增量构建传 `dirty=变动文件集`，受影响集 = dirty 沿 reverse_deps 的
  ≤iterations 跳闭包；闭包外文件冻结暖启动值（恰为它们 t 轮后的值）。
- 冷启动无冻结值 → 自动回退全图；`_update_dependency_graph` 传入
  `dirty=changed|removed`，全量构建不受影响。
- 测试 5/0（`tests/_test_pagerank_partial.py`）：top 排序一致、闭包外
  rank 逐字冻结、新文件 dirty 安全、冷启动等价全图、漂移有界。

## ② 多仓库索引管理面（企业级多 repo 并开的缺口）

- `GET /api/codebase/repos`：枚举已知项目（默认项目 + 进程内索引缓存 +
  最近 30 个会话的 project_dir），逐仓读 KB 级 meta 给出台账：文件数/
  chunked/向量数/体积/构建时间/截断标记——**不反序列化大 pickle**；
  meta 保存时补记 `vectors_count`/`emb_backend`。
- `POST /api/codebase/repos/delete`：删单仓索引（`_trash` 可恢复）+ 清
  进程内缓存，下次检索自动重建。不提供同步重建——重建可达半小时，
  不该挂在 HTTP 请求里，删索引是唯一诚实的"强制重建"入口。
- 前端：用量弹窗新增「🗂 索引管理」入口 → 独立弹窗（`app.idxmgr.js`，
  模仿 usage modal 风格；删索引带 confirm；遮罩/ESC 关闭已接入）。

## 回归与提交

- 全部相关回归 131/0（scale 21 + incr 18 + capacity 39 + hub 9 + pagerank 5
  + batch 8 + usage 21 + ledger 10）。
- 服务已重启，`GET /api/codebase/repos` 实测列出 3 仓库（AgentStudio /
  interview-assistant / Django 324.5MB·4219 文件）。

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

# AgentStudio

一个**本地运行**的 AI 编程助手：Flask 后端 + 原生 JavaScript 前端，
自带 agent 循环，支持多模型切换、多模态（视觉 / 生图 / 联网搜索）与可插拔技能。

- 单机运行，默认监听 `127.0.0.1:8999`，数据全部留在本机。
- 前端零构建：直接改 `static/` 下的 html/js/css，刷新即生效。
- 模型可换：**19 档内置可选**，在界面上一键切换，密钥各自独立配置：
  - **日常主力**：DeepSeek V4.1-Flash / V4-Pro、Groq GPT-OSS-120B / 20B、小米 MiMo-V2.5-Pro
  - **旗舰推理**：Claude Sonnet 5、Claude Fable 5.1 / 5、Qwen3-Max、Kimi K2.7 Code、智谱 GLM-5、Grok 4.20
  - **免费 / 低价**：智谱 GLM-4.5-Flash（免费）、GLM-4.7-Flash（免费）、GLM-4.5-Air（$0.20/$1.10）
  - **国产新锐**：Hunyuan Hy3 / Hy4-Preview（腾讯混元）、Groq Qwen3.8-27B
  - 协议：OpenAI 兼容 / Anthropic 原生，均支持代理
  - 附 **模型总台**（🧩）：网格纵览全部模型，10 种筛选（免费/旗舰/需代理/Agent强 等），一键切换

> ⚠️ 本项目为**个人专有软件**，未开放源码授权。详见 [LICENSE](LICENSE)。

---

## 定位说明

> **本项目是本地单人开发工具，用于辅助开发企业级大型项目，不面向团队协作/多用户/云端部署。**
>
> 以下能力是**有意不做**的（本地单人场景不需要）：
> - 团队协作、多用户账号、RBAC 权限
> - CI/CD 流水线、Docker 容器化部署
> - 审计日志、合规导出、操作追溯
> - 分布式状态、消息队列、数据库层
> - PWA、离线缓存、移动端适配
>
> 这些不是缺陷，而是**设计取舍**。本项目的能力投入到：
> Agent 循环、工具系统、编辑安全（Checkpoint + Staging）、
> 代码索引、长任务管理、错误自愈、状态恢复——
> 这些才是本地开发大型项目真正需要的基础设施。
>
> 评估本项目时请以此定位为基准，不要拿团队协作产品的标准衡量个人工具。

---

## 功能特性

| 领域 | 能力 |
|---|---|
| 对话与工具 | 自建 agent 循环，多轮工具调用；读写文件、执行命令、代码检索、并行读取/写入、并行子代理 |
| 长会话 | 上下文自动压缩、工具输出截断与分段、历史压缩到"打杂模型"以省成本；预算口径含 system prompt + 工具 schema 固定开销（≈9.6K/请求） |
| 成本控制 | 用量统计与计费估算，单轮花费上限（`max_cost_per_run`），超限弹窗确认 |
| 多模型 | `config.json` 的 `models` 数组 + `active_model_id`；支持 OpenAI 兼容与 Anthropic 原生两种协议，19 档内置可选，**模型总台**网格纵览 + 筛选切换 |
| 模型可用性提示 | 推理(thinking)档模型（要求回传 `reasoning_content`）被自动识别后，下拉加 `⚠️多轮不可用`、提示条给出警告 —— **只提示，绝不自动替换用户的选择** |
| 多模态 | 图片理解（GLM-4.6V-Flash）、文生图（通义万相 Wanx）、联网搜索（多后端：Tavily / Bing / DuckDuckGo，不填 key 也能搜） |
| 模型洞察 | 自动生成能力标签（速度快/编码强/Agent强/长上下文/需代理 等）与推荐场景；下拉精简显示、信息条胶囊 + 悬浮详情卡；价格倍率按 75%输入+25%输出 混合折算 |
| **代码编辑** | 内置 CodeMirror 6 编辑器（语法高亮、多标签、Ctrl+S 保存）；**选中代码弹出快速操作栏**（解释/优化/修复/生成测试/自定义修改） |
| **Diff 审查** | Agent 编辑全部进暂存区，用户逐文件**接受/拒绝**；并排 diff 视图支持**逐 hunk 接受/拒绝**（精细到每一块改动）；单词级高亮、上一处/下一处导航；批量全部接受/拒绝 |
| **Debug 修复** | 终端命令失败自动弹出红色提示条，**一键让 AI 分析错误并生成修复**；工具栏常驻「🔧 修复」按钮可手动触发 |
| 技能 | 遵循 Agent Skills 标准：system prompt 只给 `name` + `description`，模型按需加载正文 |
| 扩展 | MCP 客户端接入、检查点回滚、代码索引、自定义 hooks |
| 远程控制 | 手机端微信指挥本机 agent：企业微信机器人（官方、零封号）/ wxauto / gewechat 三种后端可切换（见 [WECHAT_SETUP.md](WECHAT_SETUP.md)） |

---

## 快速开始

### 1. 环境要求

- Python 3.11 及以上（实测 3.12 / 3.13 均可）
- 无需 Node / 无需前端构建

### 2. 安装依赖

```bash
pip install -r requirements.txt
```

### 3. 准备配置

```bash
# Windows
copy config.example.json config.json
# macOS / Linux
cp config.example.json config.json
```

然后编辑 `config.json`，至少填入**一个模型**的密钥：

```jsonc
{
  "models": [
    {
      "id": "deepseek",
      "label": "DeepSeek V4.1-Flash",
      "provider": "openai-compatible",
      "model": "deepseek-flash",
      "base_url": "https://api.deepseek.com/v1",
      "api_key": "你的密钥",
      "enabled": true,
      "pricing": {
        "currency": "USD",
        "input": 0.15,
        "output": 0.60,
        "unit": 1000000
      }
    }
    // ... 更多模型见 config.example.json
  ],
  "active_model_id": "deepseek"
}
```

> `config.json` 已被 `.gitignore` 排除，**不要**把它提交到任何仓库。
> 其余槽位（`vision` 视觉、`image` 生图、`search` 搜索、`helper` 打杂模型）
> 留空即视为未启用，不影响主流程。
> 完整模板请复制 `config.example.json`，里面预置了 19 档模型配置（api_key 为空，填了即用）。

### 4. 启动

```bash
# 推荐：启动并把 stdout/stderr 写入 log/server_YYYYMMDD.log
python run_with_log.py

# 或者直接启动
python server.py
```

Windows 上也可以双击 `start.bat`：它会自动查找可用的 Python 解释器
（依次尝试 `AGENTSTUDIO_PYTHON` 环境变量、项目内 `.venv`、PATH 上
**第一个装了 flask 的** python），检查 8999 端口的占用情况
（**仅**在确认占用者是 `python.exe` 时才结束该进程，否则只提示、不动手），
后台启动服务并打开浏览器。脚本本身为纯 ASCII，不受系统代码页影响。

启动后访问 <http://localhost:8999>。
若 `python` 不在 PATH，请用解释器的完整路径执行上面两条命令中的任意一条。

---

## 目录结构

```
AgentStudio/
├─ server.py                  Flask 入口：HTTP 路由、配置读写、会话管理
├─ run_with_log.py            带日志的启动器
├─ start.bat                  Windows 一键启动
├─ config.example.json        配置模板（不含任何密钥）
├─ requirements.txt           运行依赖
├─ WECHAT_SETUP.md            微信助手接入与使用指南（手机远程控制）
│
├─ agent/                     agent 核心（与 HTTP 层解耦）
│  ├─ loop.py                 主循环：模型调用 → 工具执行 → 回填结果
│  ├─ context.py              系统提示词与上下文拼装
│  ├─ providers.py            模型适配（OpenAI 兼容 / Anthropic 原生）
│  ├─ tools.py                内置工具集（含 Skill 工具）
│  ├─ harness.py              运行轨迹（trace）记录 + 工具编排、并行调度
│  ├─ fs_access.py            文件系统访问沙箱
│  ├─ codeindex.py            代码索引与检索
│  ├─ checkpoint.py           检查点与回滚
│  ├─ memory.py               项目记忆
│  ├─ mcp_client.py           MCP 客户端
│  ├─ wechat_backend.py / wechat_bridge.py / wechat_session.py   微信助手后端与桥接（见 WECHAT_SETUP.md）
│  ├─ billing.py / usage_store.py   用量统计与计费
│  └─ diff_engine.py / edit 相关   编辑与差异
│
├─ builtin_skills/            随产品分发的内置技能
│  ├─ disk-space-doctor/      磁盘空间体检
│  ├─ port-doctor/            端口占用排查
│  └─ balance-checker/        API 余额查询
│
├─ static/                    前端（无构建，改完刷新即生效）
│  ├─ index.html
│  ├─ css/app.css  css/trace.css
│  └─ js/  （前端 2026-09-18 拆成 11 个按依赖顺序加载的 classic script，共享全局词法作用域）
│       app.core.js app.usage.js app.editor.js app.diff.js app.filetree.js
│       app.render.js app.events.js app.plan.js app.conv.js app.ui.js app.bootstrap.js
│     + panels.js（独立模块）
│
├─ scripts/                   冒烟脚本
├─ tests/                     回归测试（_test_*.py / _test_*.js，位置无关，可在任意目录执行）
└─ _run_all_tests.py          一键跑全部回归
```

运行时目录（`data/`、`.agentstudio/`、`log/`、`__pycache__/` 等）**不会**进入版本库，
详见 [.gitignore](.gitignore)。

其中 `data/traces/<conv_id>/<run_id>.json` 保存每次 agent run 的完整轨迹。轨迹**不会被
自动回收**很容易变成无界增长，因此 `agent/harness.py` 内置保留策略：每个会话按最新保留
`agent.trace_max_runs_per_conv` 次（默认 200），全局再留 `agent.trace_max_total_runs`
（默认 3000）兜底，超出即裁掉最老的；设为 `0` 表示不限制。剪枝是**惰性**的（每 50 次写入
触发一次），所以单个会话的文件数会短暂冲到 `上限 + 49` 再回落，但不会无界增长。

---

## 内置技能

技能按**三层**加载，后一层覆盖前一层：

1. `builtin_skills/` —— 随产品分发（本仓库）
2. `~/.agentstudio/skills/` —— 用户级（跨项目可复用）
3. `<项目>/.agentstudio/skills/` —— 项目级

加载遵循 Agent Skills 标准：system prompt 里只出现技能的 `name` 和 `description`，
模型判断需要时再调用 `Skill` 工具读取正文与脚本路径 —— 这样几十个技能也不会撑爆上下文。

| 技能 | 用途 | 安全设计 |
|---|---|---|
| **disk-space-doctor**<br>磁盘空间体检 | 给系统盘/任意盘做空间体检，找出可安全回收的空间并协助腾出 | 只读体检出报告 → 用户挑项目 → 才动手 |
| **port-doctor**<br>端口占用排查 | 查端口占用、定位占用进程、按需释放端口 | `scan`/`query` 只读；`release` 默认只预览，需 `--confirm` 才真执行；系统关键进程与**调用方自身进程链**一律硬拒绝 |
| **balance-checker**<br>API 余额查询 | 查各模型 API 账户余额、低余额提醒、无接口的给控制台直达链接 | 全程只读；密钥只发往服务商自己的接口、**绝不打印**；查不到如实报原因，绝不编数字 |

disk-space-doctor / port-doctor 的脚本**只用 Python 标准库**，不含机器专属路径，
拷到任何平台都能跑；balance-checker 复用仓库统一的计费模块（`agent/billing.py`，
需 requests），密钥从 `config.json` 读取且不外泄。
三者都自带 fail-closed 测试（`tests/run_all.py`）。

---

## 微信助手（手机远程控制）

用手机发条消息，就能远程指挥这台电脑上的 AgentStudio 干活。

- **通道可选**（换后端只改 `config.json` 的 `wechat.backend`）：
  **企业微信智能机器人**（官方接口、**零封号风险**，推荐）/ `wxauto`（需微信 3.9.x）/
  `gewechat`（个人微信协议，**有封号风险**）/ `mock`（调试）。
- **接入设置页**：<http://127.0.0.1:8999/static/wechat_setup.html>
  —— 连接（填 BotID/Secret 或扫码）、发现发送者、管理白名单、开关工具执行。
- **安全**：白名单为空 = 完全封闭；`allow_tools` 默认关（Agent 只回建议、不动手）。

完整接入步骤、配置说明与排错见 **[WECHAT_SETUP.md](WECHAT_SETUP.md)**。

---

## 测试

```bash
# 项目级回归：跑 tests/ 下全部 _test_*.py / _test_*.js
python _run_all_tests.py

# 只跑名字里含关键字的
python _run_all_tests.py port

# 单个技能的自检测试
python builtin_skills/port-doctor/tests/run_all.py
python builtin_skills/disk-space-doctor/tests/run_all.py
```

回归脚本自身是**位置无关**的，可从任意工作目录执行；`_run_all_tests.py`
会自动定位解释器与 node（可用 `AGENTSTUDIO_PYTHON` / `AGENTSTUDIO_NODE` /
`AGENTSTUDIO_NODE_PATH` 覆盖）。

> 回归脚本**不能只看退出码**：部分脚本即使有失败也返回 0，
> `_run_all_tests.py` 会额外解析结果行里的失败数，请以它的汇总行为准。

---

## 安全须知

- **密钥只放在 `config.json`**，该文件已被 `.gitignore` 排除；提交前请再用
  `git status` 确认它不在待提交列表里。
- 破坏性操作（写文件、执行命令、清理磁盘、释放端口）默认走
  **"先预览 → 用户确认 → 再执行"** 两段式闸门。
- `server.py` 默认只绑定 `127.0.0.1`。若改成 `0.0.0.0`，同一局域网内其他设备
  即可访问你的服务与密钥接口，**不要**在公网环境这样做。
- 端口 8999 常被本应用自己占用，排查时请用内置的 **port-doctor** 技能，
  不要盲目 `taskkill` 一堆 `python`/`node` 进程。

---

## 设计取舍（为什么这么做）

- **暂存式编辑**：改文件前先落到暂存区，用户在 diff 预览里逐文件接受 / 拒绝。
  不依赖 git，任何目录都能用，而且"改了什么、改了几行"在落盘前就看得见。
- **Checkpoint 安全网**：每次写操作前自动快照，可回滚到任意历史版本
  （回滚前还会再建反向快照，回滚本身也能回滚）。
- **透明工作流**：读了哪些文件、跑了什么命令、花了多少钱、哪一步失败——
  全部可见，面向非技术用户可读，而不是埋在日志里。
- **零构建前端**：原生 JS + CSS，不需要 Node / 打包器，有 Python 就能跑；
  改 `static/` 下的文件刷新即生效，少一整条构建链的故障面。
- **数据全在本机**：会话、索引、检查点、密钥都留在本地目录，
  服务默认只绑 `127.0.0.1`。

---

## 文档导航

| 文档 | 用途 |
|---|---|
| [CHANGELOG.md](CHANGELOG.md) | 版本变更记录 |
| [docs/audit_2026-09-24_todo-persistence.md](docs/audit_2026-09-24_todo-persistence.md) | **审计报告①**：7 个 todo 持久化 bug + 修复 |
| [docs/audit_2026-09-24_round2.md](docs/audit_2026-09-24_round2.md) | **审计报告②**：9 条链路复审 + 端到端真跑 |
| [docs/RECOMMEND_middleware_2026-09-24.md](docs/RECOMMEND_middleware_2026-09-24.md) | **中间件方案**：mysql/redis/rabbitmq 触发决策树 + compose 模板 |
| [docs/enterprise-scale-probe.md](docs/enterprise-scale-probe.md) | 大规模仓库索引探测（50K+ 文件） |
| [docs/env-vars-reference.md](docs/env-vars-reference.md) | 环境变量参考手册（性能/预算旋钮） |
| [docs/real-project-validation-django.md](docs/real-project-validation-django.md) | 大型 Django 项目实战验证 |
| [docs/longtask_token_optimization_analysis.md](docs/longtask_token_optimization_analysis.md) | 长任务 token 优化分析 |
| [docs/industry-research-long-task-bottlenecks.md](docs/industry-research-long-task-bottlenecks.md) | 长任务瓶颈行业调研 |
| [.workbuddy/memory/MEMORY.md](.workbuddy/memory/MEMORY.md) | **项目长期约定（铁律）**——必读 |
| [.workbuddy/memory/2026-09-24.md](.workbuddy/memory/2026-09-24.md) | 当日工作日志 |

## 已知问题与未偿还债

见 `.workbuddy/memory/MEMORY.md` 末尾"留给下轮的债"段，以及
每份审计报告的"留给下轮的债"段。

---

## 许可证

个人专有软件，**保留所有权利**（All Rights Reserved）。
未经作者书面许可，不得复制、修改、分发或商用。详见 [LICENSE](LICENSE)。

变更记录见 [CHANGELOG.md](CHANGELOG.md)。

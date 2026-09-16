# AgentStudio

一个**本地运行**的 AI 编程助手：Flask 后端 + 原生 JavaScript 前端，
自带 agent 循环，支持多模型切换、多模态（视觉 / 生图 / 联网搜索）与可插拔技能。

- 单机运行，默认监听 `127.0.0.1:8999`，数据全部留在本机。
- 前端零构建：直接改 `static/` 下的 html/js/css，刷新即生效。
- 模型可换：DeepSeek / Claude（Anthropic 原生 API）/ Qwen / Kimi / GLM / MiMo，
  在界面上一键切换，密钥各自独立配置。

> ⚠️ 本项目为**个人专有软件**，未开放源码授权。详见 [LICENSE](LICENSE)。

---

## 功能特性

| 领域 | 能力 |
|---|---|
| 对话与工具 | 自建 agent 循环，多轮工具调用；读写文件、执行命令、代码检索、并行读取/写入、并行子代理 |
| 长会话 | 上下文自动压缩、工具输出截断与分段、历史压缩到"打杂模型"以省成本 |
| 成本控制 | 用量统计与计费估算，单轮花费上限（`max_cost_per_run`），超限弹窗确认 |
| 多模型 | `config.json` 的 `models` 数组 + `active_model_id`；支持 OpenAI 兼容与 Anthropic 原生两种协议 |
| 多模态 | 图片理解（Qwen-VL）、文生图（通义万相 Wanx）、联网搜索（多后端：Tavily / Bing / DuckDuckGo，不填 key 也能搜） |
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

然后编辑 `config.json`，至少填入**主模型**的密钥：

```jsonc
{
  "main": {
    "provider": "deepseek",
    "api_key": "你的密钥",
    "base_url": "https://api.deepseek.com/v1",
    "model": "deepseek-chat"
  },
  "active_model_id": "deepseek"
}
```

> `config.json` 已被 `.gitignore` 排除，**不要**把它提交到任何仓库。
> 其余槽位（`vision` 视觉、`image` 生图、`search` 搜索、`helper` 打杂模型）
> 留空即视为未启用，不影响主流程。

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
│  ├─ harness.py              工具编排、并行调度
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
│  └─ port-doctor/            端口占用排查
│
├─ static/                    前端（无构建，改完刷新即生效）
│  ├─ index.html
│  ├─ css/app.css  css/trace.css
│  └─ js/app.js    js/panels.js
│
├─ scripts/                   冒烟脚本
├─ tests/                     回归测试（_test_*.py / _test_*.js，位置无关，可在任意目录执行）
└─ _run_all_tests.py          一键跑全部回归
```

运行时目录（`data/`、`.agentstudio/`、`log/`、`__pycache__/` 等）**不会**进入版本库，
详见 [.gitignore](.gitignore)。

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

## 许可证

个人专有软件，**保留所有权利**（All Rights Reserved）。
未经作者书面许可，不得复制、修改、分发或商用。详见 [LICENSE](LICENSE)。

变更记录见 [CHANGELOG.md](CHANGELOG.md)。

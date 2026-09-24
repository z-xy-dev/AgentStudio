# AgentStudio 环境变量参考手册

> 面向需要在**大型项目**（>2 万文件）或**特殊环境**下运行 AgentStudio 的用户。
> 所有环境变量均有合理默认值，普通项目无需配置任何一项。

## 代码索引

索引控制的是"可搜索的代码符号量"——影响搜索精度和构建时间，不配置不影响功能。

### `AGENTSTUDIO_INDEX_MAX_FILES`

- **默认**：`20000`
- **作用**：索引最多收录多少个文件。超出部分计入 `files_dropped` 截断台账（不静默）。
- **何时调大**：项目实际文件数超过 2 万。Django（~7k）和 Flask（~5k）默认预算够用。
- **代价**：冷建时间近线性增长，搜索延迟也随语料近线性增加。
- **示例**：10 万文件级项目设 `100000`

### `AGENTSTUDIO_INDEX_MAX_CHUNKS`

- **默认**：`60000`
- **作用**：索引最多切出多少个 chunk（一个文件可能切多个 chunk）。这是 BM25 倒排索引的硬上限。
- **何时调大**：文件数多且平均行数高（大型单体仓库）。默认 6 万 chunk 对 2 万文件项目够用。
- **代价**：索引内存占用近线性增加（pickle 文件体积随之膨胀）。
- **示例**：`AGENTSTUDIO_INDEX_MAX_CHUNKS=300000`

### `AGENTSTUDIO_INDEX_SCAN_LIMIT`

- **默认**：`100000`
- **作用**：文件系统扫描的上限（walk 阶段）。比 `MAX_FILES` 高是因为 walk 要过一遍 ignore 过滤，先扫再筛。
- **何时调大**：项目目录树极深（如 monorepo 含 node_modules 等，但已被 ignore 覆盖则不需要）。
- **代价**：walk 时间增长。

### `AGENTSTUDIO_INDEX_PARALLEL`

- **默认**：`1`（开启并行分词）
- **作用**：`0` 一键关闭多进程并行分词。
- **何时关闭**：调试场景（排查分词问题时排除并行干扰），或单核环境。

### `AGENTSTUDIO_INDEX_PARALLEL_MIN`

- **默认**：`600`
- **作用**：低于这个 batch 数时不启动多进程（开销大于收益的短路）。
- **何时调**：一般不需要。极小项目（<600 chunks）自动走单进程路径。

## 语义向量（Embedding）

语义向量是搜索的增强层。无 embedding 后端时自动退化为纯 BM25，功能不受影响。

### `AGENTSTUDIO_EMB_MAX_CHUNKS`

- **默认**：`20000`
- **作用**：向量库目标容量。构建时按文件重要度（PageRank）优先编码核心文件，每次 build 向全覆盖收敛。
- **何时调大**：需要更广的语义覆盖时。注意：每条 chunk 是一次 API 调用（远程后端）或一次 GPU 运算（本地后端）。
- **代价**：API 费用（远程）或构建时间（本地）。

### `AGENTSTUDIO_EMB_MAX_CHARS`

- **默认**：`1500`
- **作用**：单个 chunk 送入 embedding 的最大字符数。超出截断。

### `AGENTSTUDIO_EMB_BATCH`

- **默认**：`32`
- **作用**：批量编码的批次大小。远程 API 一般有批次上限，32 是安全值。

### `AGENTSTUDIO_EMB_MODEL`

- **默认**：`sentence-transformers/all-MiniLM-L6-v2`
- **作用**：本地后端的模型名（HuggingFace 模型 ID）。

### `AGENTSTUDIO_EMB_LOCAL`

- **默认**：未设置（自动检测）
- **作用**：设为任意非空值强制使用本地后端（不调远程 API）。

### `AGENTSTUDIO_EMB_REMOTE_MODEL`

- **默认**：`embedding-3`
- **作用**：远程 API 后端的模型名。

## 文件系统安全

### `AGENTSTUDIO_FS_ALLOW_SENSITIVE`

- **默认**：未设置（敏感路径保护开启）
- **作用**：设为 `1` 关闭敏感路径拦截（`.env`、密钥文件等）。
- **警告**：仅在受信任的封闭环境使用。生产环境不建议关闭。

### `AGENTSTUDIO_WECHAT_SENSITIVE_DIRS`

- 微信桥接专用，控制微信数据目录的敏感路径列表。

## 工具执行（内部）

以下变量由 agent loop 在调用 Bash 工具时自动注入子进程环境，用户**不需要手动设置**：

- `AGENTSTUDIO_TOOL`：当前工具名
- `AGENTSTUDIO_TOOL_ARGS`：工具参数（JSON，截断 4000 字符）
- `AGENTSTUDIO_TOOL_DIGEST`：工具调用的摘要指纹
- `AGENTSTUDIO_TOOL_PATHS`：工具调用涉及的文件路径

## 大项目推荐配置

### 中型项目（2 万~5 万文件）

```bash
# 默认预算即可，无需额外配置
```

### 大型项目（5 万~10 万文件）

```bash
export AGENTSTUDIO_INDEX_MAX_FILES=100000
export AGENTSTUDIO_INDEX_MAX_CHUNKS=300000
export AGENTSTUDIO_INDEX_SCAN_LIMIT=150000
```

冷建预期：~10 分钟（一次性），增量重建 ~15s，搜索延迟 ~650ms。

### 超大型项目（10 万+ 文件）

```bash
export AGENTSTUDIO_INDEX_MAX_FILES=200000
export AGENTSTUDIO_INDEX_MAX_CHUNKS=500000
export AGENTSTUDIO_INDEX_SCAN_LIMIT=300000
export AGENTSTUDIO_EMB_MAX_CHUNKS=50000  # 向量覆盖更多核心文件
```

冷建预期：~20 分钟（一次性），索引体积 ~800MB pickle。建议首次构建后保持 `.agentstudio/index/` 目录不被清理，后续启动走增量加载。

## Windows 用法

Windows 环境下用 `set` 替代 `export`：

```powershell
$env:AGENTSTUDIO_INDEX_MAX_FILES = "100000"
$env:AGENTSTUDIO_INDEX_MAX_CHUNKS = "300000"
```

或在启动 AgentStudio 前一次性设置（当前终端会话有效）。

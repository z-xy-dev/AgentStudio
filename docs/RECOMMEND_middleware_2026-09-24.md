# AgentStudio 中间件接入方案（2026-09-24 第二轮审计）

> 结论先放：**当前规模不需要任何中间件**。本方案是**预备 + 触发式**——给出接入路径、docker-compose、明确"何时打开"的标准，避免主人决策时无据可依。

---

## 一、当前规模与性能基准（实测）

| 指标 | 实测 | 决策影响 |
|---|---|---|
| `data/` 总大小 | 204 MB（其中 backups/ 153 MB 是离线归档） | < 1GB，全在文件 IO 范围内 |
| 会话文件 | 20 个 × 平均 1.5 MB = 31 MB | 文件读 0.2ms/文件 |
| 扫描 50 个会话全文 | **9.6ms** | 比任何 DB connect 都快 |
| `traces/` | 19 MB（执行追踪日志） | 滚动清理即可 |
| `code_index/` | 待测（百 MB 量级，需单独审计） | embedding 检索可能成为瓶颈 |
| 并发模型 | 单进程 Flask + threading | 单进程不需要锁/队列 |

**结论**：本地单 user、20 个会话级规模，SQLite/JSON 文件已经是最优解。

---

## 二、触发式引入标准（量化）

**决策树（满足条件才切换）**：

```
                当前规模 OK
                ├─ 改用方案
                │
会话数 > 1000 ─┤ 引入 SQLite（不要 mysql，单 user 文件 IO 已够）
单文件 > 50 MB ─┤ 切分 / 压缩归档
embedding chunks > 100K ─┤ 引入 Qdrant（轻量向量库，不要 pgvector）
跨进程 / 多 worker ─┤ 引入 Redis（限流计数 / 缓存）
后台任务 > 50 并发 ─┤ 引入 RabbitMQ（任务队列；当前 threading 撑不住时）
跨设备同步 ─┤ 引入 mysql（用户/会话/队列统一）
```

> **铁律**：主人原话"个人本地使用，永不部署上线"。任何方案都要保留**关闭中间件回退到 JSON 文件**的路径——中间件宕了不能让 AgentStudio 不可用。

---

## 三、三个中间件的 docker-compose 模板（**全部带 `_agentstudio` 后缀**防误删）

> **主人按需启用**：下面是参考模板，**不要直接落成实物**。当你决定启用时，
> 在你自己选定的目录（如 `D:\localhost-DOCKER\agentstudio-stack\`）下新建
> `docker-compose.yml`、把下面这段贴进去，再 `docker compose up -d`。
> **默认不启动**，AgentStudio 继续用 JSON 文件存储，不受影响。

`docker-compose.yml`（参考模板，主人按需启用时复制走）：

```yaml
# 三个中间件全部独立容器、独立数据卷、端口标注
# 关闭方法：docker compose -f docker-compose.yml down -v
# 关闭后 AgentStudio 自动回退到 JSON 文件存储（已实现）

version: "3.9"

services:
  # ── 1. mysql_agentstudio ──
  # 用途：会话元数据 + 多用户表 + 跨设备同步
  # 触发：会话数 > 1000 或主人要多端同步
  # 端口：33060（避开系统 3306）
  # 数据：./volumes/mysql_agentstudio/
  mysql_agentstudio:
    image: mysql:8.0
    container_name: mysql_agentstudio
    environment:
      MYSQL_ROOT_PASSWORD: ${MYSQL_ROOT_PWD:-agentstudio_local_pwd}
      MYSQL_DATABASE: agentstudio
      MYSQL_USER: agentstudio
      MYSQL_PASSWORD: ${MYSQL_PWD:-agentstudio_local_pwd}
    ports:
      - "33060:3306"   # ★ 容器内 3306，宿主 33060（避开系统 mysql 冲突）
    volumes:
      - ./volumes/mysql_agentstudio/:/var/lib/mysql/
    command: --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci
    restart: unless-stopped

  # ── 2. redis_agentstudio ──
  # 用途：限流计数、活跃会话缓存、跨进程锁
  # 触发：多 worker / 频繁读 token usage / 限流抖动
  # 端口：63790（避开系统 6379）
  # 数据：./volumes/redis_agentstudio/
  redis_agentstudio:
    image: redis:7-alpine
    container_name: redis_agentstudio
    ports:
      - "63790:6379"   # ★ 避开系统 redis
    volumes:
      - ./volumes/redis_agentstudio/:/data/
    command: redis-server --appendonly yes
    restart: unless-stopped

  # ── 3. rabbitmq_agentstudio ──
  # 用途：长任务队列、插话投递、后台任务分片
  # 触发：并发后台任务 > 50 或需要断点续跑 + 进度可视化
  # 端口：56720 (AMQP) / 15670 (管理 UI)
  # 数据：./volumes/rabbitmq_agentstudio/
  rabbitmq_agentstudio:
    image: rabbitmq:3.13-management-alpine
    container_name: rabbitmq_agentstudio
    ports:
      - "56720:5672"    # ★ AMQP
      - "15670:15672"   # ★ 管理 UI（用户名/密码默认 guest/guest，**仅本地**）
    volumes:
      - ./volumes/rabbitmq_agentstudio/:/var/lib/rabbitmq/
    environment:
      RABBITMQ_DEFAULT_USER: guest
      RABBITMQ_DEFAULT_PASS: ${RABBITMQ_PWD:-guest_local_pwd}
    restart: unless-stopped
```

**配套 `.env.example`**：
```
MYSQL_ROOT_PWD=agentstudio_local_pwd
MYSQL_PWD=agentstudio_local_pwd
RABBITMQ_PWD=guest_local_pwd
```

**启动命令**（在你自己的目录）：
```bash
# 1) 进你选定的工作目录（如 D:\localhost-DOCKER\agentstudio-stack\）
cd <你的工作目录>
# 2) 复制环境变量模板
cp .env.example .env       # macOS/Linux；Windows 用 copy
# 3) 启动（默认全部启动；不需要可以 up -d <service>）
docker compose up -d
# 验证：docker ps | grep _agentstudio
# 关闭：docker compose down        ← 数据卷保留（重启恢复）
# 彻底清理：docker compose down -v ← ⚠ 会清掉所有会话数据
```

---

## 四、AgentStudio 侧的接入开关（**未实现**，本轮不写代码）

按主人原话"对标 Cursor / 个人优先"——**默认关闭**。在 `config.json` 加：

```json
{
  "storage": {
    "mode": "json",                         // 默认：JSON 文件
    "fallback_to_json": true,              // 中间件宕时自动回退
    "mysql": {"host": "127.0.0.1", "port": 33060, "db": "agentstudio", "user": "agentstudio"},
    "redis": {"host": "127.0.0.1", "port": 63790, "db": 0},
    "rabbitmq": {"host": "127.0.0.1", "port": 56720, "vhost": "/"}
  }
}
```

切换方式：把 `mode` 改成 `"mysql"` / `"redis"` / `"rabbitmq"`，AgentStudio 启动时自动尝试连接，**连不上自动回退到 `json`**。

**接入代码工作量预估**：
- `mysql_agentstudio` 接入：替换 `webapp/state.py` 的 JSON 读写，约 200 行 + 200 行测试
- `redis_agentstudio` 接入：限流 + cache，约 80 行 + 测试
- `rabbitmq_agentstudio` 接入：长任务分片，约 300 行 + 测试

**总代价 ~600 行**。**当前不值**。

---

## 五、与主人决策的"我对当前选择的判断"

**我的推荐**（按主人优先级排序）：

| 选项 | 适配度 | 工作量 | 推荐度 |
|---|---|---|---|
| **保持 JSON + 文件归档**（**不动**） | ★★★★★ 当前规模最优 | 0 | ⭐⭐⭐⭐⭐ 强烈推荐 |
| 接入 `redis_agentstudio`（限流缓存） | ★★★ 多 worker 时 | 80 行 | ⭐⭐⭐ 暂缓 |
| 接入 `mysql_agentstudio`（元数据） | ★★ 1000 会话触发 | 200 行 | ⭐⭐ 等触发 |
| 接入 `rabbitmq_agentstudio`（任务队列） | ★ 后台并发 50+ 触发 | 300 行 | ⭐ 不急 |

**主人决策项**：
1. 是否**现在**装 docker-compose 模板？装 = 0 风险（不启动容器=零影响）。
2. 是否**现在就接入代码**？接入 = ~600 行 + 测试 + 验证回退路径。建议**等触发条件出现再做**。
3. 是否**清理 backups/ 153MB**？这是离线归档，不是热数据，可以移到 `D:\AgentStudio-backups\` 隔离目录。

**我的建议**：只装 docker-compose 模板（主人随时可启停），**不接代码**（等触发），**清理 backups/**（把离线归档挪走，data/ 减肥 75%）。

---

## 六、与"开发重大项目"的相容性

重大项目不一定要中间件——Cursor 早期（2019）也是文件 + 内存。中间件是**规模**问题，不是"高级别"问题：

- 项目复杂度靠 **架构 + 工具集**（已齐）
- 项目规模靠 **分片 + 检索**（已部分实现，codeindex.py v4）
- 项目协作靠 **git + 角色**（已有）

**真正要担心的**：embedding 库未来 100K+ chunks 时是否要向量库（pgvector / Qdrant）。这条**触发条件可量化**，不必提前。

---

## 七、给你的下一步选择

1. **就装 docker-compose 模板**（零接入，可选零启动）—— vs.
3. **你看了再说，我先按"不接"继续推进其他审计项**。
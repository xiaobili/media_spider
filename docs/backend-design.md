# MediaSpider 后端设计文档

> 面向个人 NAS 的 OpenList / 本地媒体库刮削与重命名工具
> 后端：Python 3.12 + FastAPI + SQLAlchemy 2.0 + SQLite
> 文档状态：设计稿 v0.1 · 2026-12-09
> 实现状态：P0 + M1a + M1b + M2 + M3 + M4 + M5 + M6 已实现（2026-12-10，代码见 `backend/`，任务记录见 `tasks/plan.md`、`tasks/m1b-plan.md`、`tasks/m2-plan.md`、`tasks/m3-plan.md`、`tasks/m4-plan.md`、`tasks/m5-plan.md`、`tasks/m6-plan.md`）。
> 上位文档：`docs/design.md`（产品与总体设计）
> 本文档负责：模块边界、数据库 DDL、API 契约、流水线算法、适配器语义、错误码、测试与实施顺序。

---

## 0. 一页纸摘要

### 目标

在单容器、单用户、单进程的约束下，实现一条可预览、可审核、可撤销的媒体整理流水线：

```
识别运行：扫描 → 解析 → 刮削 → 写入 DB
执行操作：生成变更单 → 审核 → 预检 → 应用 → 撤销
```

后端必须同时满足：

- **只读识别与写操作分离**：识别运行不修改媒体文件；只有变更单应用阶段写文件。
- **全量 / 增量 / 单条目扫描**：默认增量，只处理变化文件；全量用于规则升级与修复；单条目扫描限定子树。
- **剧集为刮削单元**：每部剧一次搜索 + 一次剧集级详情，单集不逐集请求 Provider。
- **计划与应用幂等**：无变化操作剔除；应用可中断恢复；撤销可执行。
- **OpenList 真实约束**：`rename overwrite` 不可依赖；QUARK 有 30–45 秒最终一致性；上传 `File-Path` 需要 URL 编码探测。

### 关键决策

| 决策 | 选择 |
|---|---|
| 进程模型 | 单进程 asyncio：FastAPI + 进程内任务执行器 + APScheduler |
| 数据库 | SQLite（WAL）+ SQLAlchemy 2.0 async + Alembic |
| 主键 | 前缀 + ULID 字符串（如 `run_01J...`） |
| 时间 | UTC ISO 8601 TEXT；文件 mtime 用 epoch 毫秒 |
| 路径 | 业务层统一使用相对媒体库根路径的 POSIX 逻辑路径 |
| 读取与写入 | 识别只读；应用按媒体库 `write_concurrency` 并发写，同一条目内保序 |
| 变更单与运行 | 解耦，`change_sets` 不绑定 `run_id` |
| 单条目扫描 | 复用运行模型，`runs.scope_item_id` 限定子树 |
| Provider 缓存 | 新增 `provider_cache` 表，TTL 默认 7 天 |
| 删除文件 | `missing` 软删除，不物理删除记录 |
| 认证 | 单用户 + Argon2id + 服务端 session + CSRF |

### 不做

- 多用户、多租户、权限系统。
- 下载器集成、播放、转码。
- 自动删除源文件。
- WebDAV 挂载。
- AI 识别 / 大模型刮削。

---

## 1. 范围、约束与假设

### 1.1 范围

本文档覆盖后端 MVP（M0–M4）的完整实现设计：

- 配置、启动、迁移、健康检查。
- 领域模型、数据库、索引、状态机。
- API 契约与 SSE。
- 扫描、解析、刮削、计划、应用、撤销。
- 本地文件系统与 OpenList 适配器。
- TMDB / Bangumi Provider 与缓存。
- 认证、密钥、日志、错误码、测试、部署。

M5（置信度门控）与 M6（定时 / 监控、失败重试、通知）均已实现，语义见 §8.9 与 §11.4。

### 1.2 约束

- **单用户**：个人 NAS 内网使用，不做权限模型。
- **单进程**：不引入 Redis / Celery / 独立 worker 容器。
- **SQLite**：单写者；所有写操作短事务，避免长事务阻塞 API。
- **Python 3.12**：`asyncio`、`tomllib`、类型语法可用。
- **OpenList / 本地 FS**：两种端点能力不同，必须通过能力探测降级。
- **网络不稳定**：Provider 与 OpenList 都需要超时、重试、退避与限流。

### 1.3 核心假设

来自 `docs/design.md`，构建前仍需在真实环境验证：

1. 中文 / 动漫文件名解析准确率可接受。
2. OpenList 目标驱动重命名 / 上传可靠且可逆。
3. STRM 播放地址在 Emby 中稳定可播。

M0 已验证的解析与 OpenList 写操作结论见：

- `docs/m0/guessit-report.md`
- `docs/m0/guessit-seasons-report.md`
- `docs/m0/guessit-movies-report.md`
- `docs/m0/guessit-anime-report.md`
- `docs/m0/openlist-write-report.md`
- `docs/m0/quark-file-probe.md`

---

## 2. 系统架构

### 2.1 进程与组件

```mermaid
flowchart LR
  UI[Vue 3 SPA] -->|REST + SSE| API[FastAPI routes]
  API --> SEC[Auth / CSRF / 限流]
  API --> SVC[应用服务层]
  SVC --> RUN[RunService + 任务执行器]
  RUN --> SCAN[Scanner]
  RUN --> PARSE[Parser]
  RUN --> SCRAPE[Scraper]
  SVC --> PLAN[Planner]
  SVC --> EXEC[Executor]
  SCAN --> ADP[MediaEndpoint 适配器]
  SCRAPE --> PROV[TMDB / Bangumi]
  EXEC --> ADP
  EXEC --> STRM[STRM / 元数据写入]
  SVC --> EMBY[Emby / Jellyfin]
  RUN --> DB[(SQLite WAL)]
  PLAN --> DB
  EXEC --> DB
  SVC --> DB
```

单进程内有两个并发域：

1. **HTTP 域**：FastAPI 请求处理，短事务，只做查询、配置、变更单编辑与任务入队。
2. **任务域**：一个 asyncio worker 顺序消费 `runs`；同一媒体库的运行与应用互斥。应用阶段按 `write_concurrency` 在条目之间并发，条目内保持顺序。

### 2.2 分层与依赖方向

```
api/           路由、鉴权、DTO 校验、SSE
  ↓
services/      用例编排、事务边界、权限（单用户）
  ↓
pipeline/      scanner / parser / scraper / planner / executor / strm
  ↓
adapters/      local / openlist / emby
providers/     tmdb / bangumi
  ↓
db/            SQLAlchemy models / session / migrations
domain/        枚举、值对象、纯函数
core/          配置、日志、异常、加密、路径规范化
```

规则：

- `api` 不得直接调用 `adapters` / `providers`。
- `pipeline` 不得依赖 FastAPI。
- `domain` 不依赖任何 I/O。
- 所有外部 I/O 通过显式接口注入，便于测试替身。

### 2.3 识别运行与执行操作的边界

```mermaid
sequenceDiagram
  participant U as 用户
  participant API as FastAPI
  participant W as Worker
  participant S as Scanner/Parser/Scraper
  participant DB as SQLite

  U->>API: POST /api/runs {scan_mode}
  API->>DB: INSERT run(status=queued)
  API-->>U: 202 {run_id}
  W->>DB: claim run
  W->>S: scan → parse → scrape
  S->>DB: media_items / media_files / candidates
  W->>DB: run completed + stats
  W-->>API: SSE 事件
  U->>API: POST /api/changesets {item_ids}
  API->>DB: Planner 读取 media_items，生成 change_ops
  API-->>U: 201 changeset(planned)
  U->>API: POST /api/changesets/{id}/apply
  API->>DB: changeset=applying，入执行队列
  W->>S: 预检 → 执行 → 反向操作
  U->>API: GET /api/changesets/{id}（轮询）
```

---

## 3. 模块与目录结构

```
backend/
├── app/
│   ├── main.py                 # FastAPI 入口、lifespan、静态文件托管
│   ├── cli.py                  # Typer / argparse：识别、计划、维护命令
│   ├── api/
│   │   ├── deps.py             # session、当前用户、CSRF、分页
│   │   ├── auth.py
│   │   ├── endpoints.py
│   │   ├── libraries.py
│   │   ├── runs.py
│   │   ├── items.py
│   │   ├── changesets.py
│   │   ├── settings.py
│   │   ├── stream.py           # STRM 固定重定向（可选）
│   │   └── health.py
│   ├── core/
│   │   ├── config.py           # 环境变量 + Settings
│   │   ├── logging.py          # JSON 日志、脱敏
│   │   ├── errors.py           # 错误码与异常
│   │   ├── crypto.py           # Argon2、Fernet、session token
│   │   ├── paths.py            # 逻辑路径规范化与安全校验
│   │   └── ids.py              # 前缀 ULID
│   ├── db/
│   │   ├── base.py             # metadata、UTC 类型、JSON 类型
│   │   ├── session.py          # async engine / session factory
│   │   ├── models.py
│   │   └── migrations/         # Alembic
│   ├── domain/
│   │   ├── enums.py
│   │   ├── values.py           # FileInfo / Fingerprint / ContentKey
│   │   ├── scoring.py
│   │   └── naming.py
│   ├── pipeline/
│   │   ├── scanner.py
│   │   ├── reconciler.py       # 变更对账、重命名合并、missing
│   │   ├── parser.py
│   │   ├── scraper.py
│   │   ├── planner.py
│   │   ├── executor.py
│   │   ├── strm.py
│   │   └── preflight.py
│   ├── adapters/
│   │   ├── base.py             # MediaEndpoint Protocol
│   │   ├── local.py
│   │   ├── openlist.py
│   │   └── emby.py
│   ├── providers/
│   │   ├── base.py             # ScrapeProvider Protocol
│   │   ├── tmdb.py
│   │   ├── bangumi.py
│   │   └── cache.py
│   ├── services/
│   │   ├── run_service.py
│   │   ├── scan_service.py
│   │   ├── library_service.py
│   │   ├── item_service.py
│   │   ├── changeset_service.py
│   │   ├── settings_service.py
│   │   ├── playback_service.py
│   │   └── emby_service.py
│   └── workers/
│       ├── runner.py           # asyncio 队列
│       ├── scheduler.py        # APScheduler
│       └── events.py           # SSE 事件总线
├── tests/
│   ├── unit/
│   ├── contract/
│   ├── integration/
│   ├── golden/
│   └── live/
├── alembic.ini
├── pyproject.toml
└── Dockerfile
```

### 3.1 关键模块职责

| 模块 | 职责 | 不负责 |
|---|---|---|
| `run_service` | 创建 / 查询 / 取消运行；入队 | 不直接扫描文件 |
| `scanner` | 列目录、过滤、读取 FileInfo | 不解析标题 |
| `reconciler` | 集合差、重命名合并、missing、last_seen | 不写媒体文件 |
| `parser` | 文件名 / 目录结构 → 解析结果、条目树 | 不访问网络 |
| `scraper` | Provider 搜索、打分、详情、缓存 | 不写媒体文件 |
| `planner` | 目标态、操作列表、空操作剔除、预检 | 不执行写操作 |
| `executor` | 预检、应用、验证、反向操作、撤销 | 不生成计划 |
| `adapters` | 端点 I/O、路径解析、能力探测、重试 | 不决定业务规则 |
| `providers` | 外部元数据 API、限流、缓存 | 不决定命名与落点 |

### 3.2 接口注入

`main.py` 在 lifespan 中构造单例：

```python
@dataclass
class Services:
    settings: SettingsService
    endpoints: EndpointService
    libraries: LibraryService
    runs: RunService
    items: ItemService
    changesets: ChangesetService
    playback: PlaybackService
    emby: EmbyService
    runner: Runner
    events: EventBus
```

测试通过 `create_app(overrides=...)` 注入临时目录、SQLite 与假 Provider。

---

## 4. 配置、启动与生命周期

### 4.1 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `MEDIASPIDER_HOST` | `0.0.0.0` | 监听地址 |
| `MEDIASPIDER_PORT` | `8080` | 监听端口 |
| `MEDIASPIDER_DATA_DIR` | `/data` | SQLite、备份、密钥 |
| `MEDIASPIDER_SECRET_KEY` | — | Fernet / session 签名密钥；未设置则生成文件 |
| `MEDIASPIDER_LOG_LEVEL` | `INFO` | `DEBUG/INFO/WARN/ERROR` |
| `MEDIASPIDER_TZ` | `Asia/Shanghai` | 调度与日志展示时区 |
| `MEDIASPIDER_ADMIN_USER` | `admin` | 首次启动管理员用户名 |
| `MEDIASPIDER_ADMIN_PASSWORD` | — | 首次启动密码；未设置则进入初始化页 |
| `MEDIASPIDER_MAX_CONCURRENT_RUNS` | `1` | MVP 默认全局串行 |
| `MEDIASPIDER_PROVIDER_CONCURRENCY` | `4` | Provider 请求并发上限 |
| `MEDIASPIDER_DB_BUSY_TIMEOUT_MS` | `5000` | SQLite busy timeout |
| `MEDIASPIDER_SESSION_DAYS` | `7` | 会话有效期 |
| `MEDIASPIDER_STATIC_DIR` | `/app/static` | Vue 构建产物 |

配置读取顺序：环境变量 > `/data/settings.json`（仅非密钥）> 代码默认值。密钥只从环境变量或密钥文件读取，不落库明文。

### 4.2 启动顺序

1. 创建数据目录与子目录：`backups/db`、`backups/files`、`logs`。
2. 加载 / 生成 `secret.key`（0600）；未设置 `MEDIASPIDER_SECRET_KEY` 时告警。
3. 初始化日志（stdout JSON）。
4. 运行 Alembic 迁移；失败则拒绝启动。
5. 打开 SQLite，设置 PRAGMA。
6. 确保管理员用户存在；无密码则标记 `needs_setup=true`。
7. 恢复运行状态：
   - `running` → `interrupted`；
   - `applying` 变更单 → `partially_applied`；
   - `queued` 运行保留。
8. 启动任务 worker、SSE 事件总线、APScheduler（如启用）。
9. 挂载静态文件与路由。
10. 写入 `/data/version.json`（应用版本 + Alembic head）。

### 4.3 关闭顺序

1. 停止接收新运行。
2. 请求 worker 取消当前运行；等待当前操作结束（最多 10 秒）。
3. 关闭调度器。
4. 关闭 SSESubscriber 队列。
5. dispose SQLAlchemy engine。

### 4.4 首次初始化

- 若 `MEDIASPIDER_ADMIN_PASSWORD` 存在：创建管理员并写入 `users`。
- 否则：`GET /api/health` 返回 `needs_setup=true`；前端引导 `POST /api/auth/setup` 创建管理员。
- 初始化完成后该接口永久关闭（存在用户即 409）。

---

## 5. 领域模型

### 5.1 枚举

```python
class MediaType(StrEnum):
    MOVIE = "movie"
    TV = "tv"
    ANIME = "anime"

class ItemKind(StrEnum):
    MOVIE = "movie"
    TV = "tv"        # 顶层剧集 / 动漫
    SEASON = "season"
    EPISODE = "episode"

class ItemStatus(StrEnum):
    DISCOVERED = "discovered"
    PARSED = "parsed"
    MATCHED = "matched"
    PLANNED = "planned"
    APPLIED = "applied"
    NEEDS_REVIEW = "needs_review"
    REJECTED = "rejected"
    IGNORED = "ignored"
    FAILED = "failed"
    MISSING = "missing"

class RunKind(StrEnum):
    IDENTIFY = "identify"

class ScanMode(StrEnum):
    INCREMENTAL = "incremental"
    FULL = "full"

class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"

class RunStage(StrEnum):
    SCAN = "scan"
    PARSE = "parse"
    SCRAPE = "scrape"
    DONE = "done"

class ChangeSetStatus(StrEnum):
    PLANNED = "planned"
    APPLYING = "applying"
    PARTIALLY_APPLIED = "partially_applied"
    APPLIED = "applied"
    UNDONE = "undone"
    FAILED = "failed"

class OpKind(StrEnum):
    MKDIR = "mkdir"
    RENAME = "rename"
    MOVE = "move"
    UPLOAD = "upload"
    WRITE_TEXT = "write_text"

class OpStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    APPLIED = "applied"
    FAILED = "failed"
    SKIPPED = "skipped"

class FileRole(StrEnum):
    VIDEO = "video"
    SUBTITLE = "subtitle"
    NFO = "nfo"
    POSTER = "poster"
    FANART = "fanart"
    STRM = "strm"
    OTHER = "other"

class ApplyPolicy(StrEnum):
    REVIEW_ALL = "review_all"
    AUTO = "auto"
```

`ItemKind` 只描述媒体条目；Provider 的 `MediaType` 描述媒体库。动漫库的顶层条目仍为 `TV`，剧场版为 `MOVIE`。

### 5.2 条目状态机

```
discovered → parsed → matched → planned → applied
     │           │         │         │
     │           │         │         └─→ failed（可重试）
     │           │         └─→ needs_review（低置信度 / 多候选）
     │           └─→ rejected（无法识别）
     └─→ ignored（样本、花絮、非视频）

任意状态 ──→ missing（扫描确认文件已删除；文件回归后重新识别）
```

规则：

- 剧集 / 动漫的匹配、置信度、候选记在顶层 `TV` 条目；单集只维护自身解析与计划状态，匹配状态继承。
- `missing` 是软删除：记录保留，默认列表与计划排除。
- `ignored` 不进入计划；可由用户恢复。
- `rejected` 不进入计划；需人工匹配后才能继续。
- `failed` 可重试；不自动进入计划。
- 父条目（`TV` / `SEASON`）在全部子条目 `missing` 时同步为 `missing`；任一子条目回流则恢复。

### 5.3 运行状态机

```
queued → running → completed
              ├──→ failed
              ├──→ cancelled
              └──→ interrupted（进程重启）
```

- 同一媒体库同时只允许一个运行。
- MVP 全局最多一个运行（`MAX_CONCURRENT_RUNS=1`），避免 SQLite 写竞争；后续可提高为按库串行。
- 取消在阶段边界与条目边界检查；已写入的识别结果保留。

### 5.4 变更单与操作状态机

```
change_set: planned → applying → applied
                         ├──→ partially_applied → applying（继续）
                         ├──→ undone
                         └──→ failed

change_op: pending → running → applied
                         ├──→ failed
                         └──→ skipped
```

- 应用按条目并发调度，同一条目内的操作仍按 8.6.1 顺序执行；每个操作独立提交，`applied` 后立即写入 `inverse_json` 与 `applied_at`。同一变更单允许多个 `running` 操作并存（受 `write_concurrency` 限制）。
- 部分失败时，变更单进入 `partially_applied`；未执行操作保持 `pending`。
- 撤销在同一条目内按逆序执行，条目之间按同一 `write_concurrency` 并发；只处理仍处于已知状态的操作。

### 5.5 标识、时间与路径

**ID**：`{prefix}_{ulid}`，ULID 26 位 Crockford Base32，单调递增。前缀：

| 对象 | 前缀 |
|---|---|
| User | `usr_` |
| Endpoint | `ep_` |
| Library | `lib_` |
| NamingTemplate | `tpl_` |
| ProviderConfig | `prov_` |
| MediaItem | `item_` |
| MediaFile | `file_` |
| Candidate | `cand_` |
| Run | `run_` |
| RunLog | `log_` |
| ChangeSet | `cs_` |
| ChangeOp | `op_` |
| Override | `ovr_` |
| Backup | `bak_` |
| ProviderCache | `pc_` |
| Session | 随机 32 字节，不再加前缀 |

**时间**：数据库统一 `TEXT`，UTC ISO 8601，毫秒精度，固定格式：

```
YYYY-MM-DDTHH:MM:SS.sssZ
```

文件 `mtime` 单独用 `INTEGER` epoch 毫秒，避免时区与格式问题。`last_seen_at` / `missing_since` 用 ISO 时间。

**逻辑路径**：

- 统一 POSIX、NFC、以 `/` 开头、无尾斜杠（根路径为 `/`）。
- 不允许 `.`、`..`、空段、反斜杠、NUL、控制字符。
- 业务层与数据库中的 `source_path` / `target_path` 均相对**媒体库根路径**。
- API 响应同时返回 `path`（库相对）与 `display_path`（`library.root_path + path`），前端展示用后者。
- Endpoint 自身有 `base_url` 与 `root_path`：
  - local：`base_url` 为容器挂载点（如 `/media`），`root_path` 为挂载内路径（如 `/`）。
  - openlist：`base_url` 为服务地址，`root_path` 为远端根路径（如 `/`）。
- 适配器负责把「endpoint 路径」映射为实际 I/O；业务层不拼接 `base_url`。

**指纹**：

```
fingerprint = sha256(library_id + "\0" + normalized_path + "\0" + size + "\0" + mtime_ms)
```

**内容键**（用于外部重命名合并，不含路径）：

1. 双方都有 `hash`：`sha256:{hash}`。
2. `mtime_ms` 可用：`size:{size}|mtime:{mtime_ms}`。
3. 无 `mtime`：`size:{size}|name:{basename}`。

---

## 6. 数据库设计

### 6.1 SQLite 约定

启动连接时执行：

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
PRAGMA synchronous = NORMAL;
PRAGMA temp_store = MEMORY;
```

写事务使用 `BEGIN IMMEDIATE`，避免读事务升级为写事务时发生 `SQLITE_BUSY`。遇到 `SQLITE_BUSY` 重试 3 次，退避 50/150/400ms。

- JSON 列统一 `TEXT`，写入前由 Pydantic 校验；DDL 用 `CHECK (json_valid(col))`。
- 布尔用 `INTEGER` 0/1。
- 时间用 ISO TEXT；`mtime` 用 INTEGER。
- 外键全部显式声明；`media_items.parent_id` 自关联 `ON DELETE CASCADE`。
- 删除媒体库只删配置与历史，不删源文件；数据库级联删除对应记录。

### 6.2 表清单

| 表 | 说明 |
|---|---|
| `users` | 单用户管理员 |
| `sessions` | 服务端会话 |
| `endpoints` | OpenList / 本地端点 |
| `libraries` | 媒体库配置 |
| `naming_templates` | 命名模板 |
| `provider_configs` | Provider 密钥 / 优先级 |
| `provider_cache` | Provider 响应缓存 |
| `media_items` | 电影 / 剧集 / 季 / 单集 |
| `media_files` | 视频与伴随文件 |
| `candidates` | 刮削候选（仅刮削单元） |
| `runs` | 识别运行 |
| `run_logs` | 运行日志 / SSE 重放 |
| `change_sets` | 变更单 |
| `change_ops` | 原子操作与反向操作 |
| `overrides` | 人工纠正缓存 |
| `settings` | 非密钥设置 |
| `backups` | 文件备份 |

### 6.3 关系

```
Endpoint 1 ──< Library 1 ──< MediaItem 1 ──< MediaFile
                    │              │  │
                    │              │  └──< Candidate（仅 movie / tv 单元）
                    │              │
                    │              └──< MediaItem 自关联（parent_id）
                    │                     TV 1 ──< SEASON 1 ──< EPISODE
                    │
                    ├──< ChangeSet 1 ──< ChangeOp
                    ├──< Run 1 ──< RunLog
                    └──< Override
```

`ChangeSet` 不再关联 `Run`：计划按当前 `media_items` 快照生成，操作通过 `item_id` 关联条目。

### 6.4 完整 DDL

以下为参考 DDL；实际以 Alembic 迁移为准。

```sql
-- ========== 用户与会话 ==========
CREATE TABLE users (
  id            TEXT PRIMARY KEY,
  username      TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);

CREATE TABLE sessions (
  id            TEXT PRIMARY KEY,             -- 随机 32 字节 base64url
  user_id       TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  csrf_token    TEXT NOT NULL,
  created_at    TEXT NOT NULL,
  last_seen_at  TEXT NOT NULL,
  expires_at    TEXT NOT NULL
);
CREATE INDEX idx_sessions_expires ON sessions(expires_at);

-- ========== 端点与媒体库 ==========
CREATE TABLE endpoints (
  id                      TEXT PRIMARY KEY,
  name                    TEXT NOT NULL UNIQUE,
  kind                    TEXT NOT NULL CHECK (kind IN ('openlist','local')),
  base_url                TEXT,
  root_path               TEXT NOT NULL DEFAULT '/',
  credentials_enc         TEXT,
  enabled                 INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
  capabilities_json       TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(capabilities_json)),
  capabilities_checked_at TEXT,
  created_at              TEXT NOT NULL,
  updated_at              TEXT NOT NULL,
  CHECK (kind <> 'openlist' OR base_url IS NOT NULL)
);

CREATE TABLE naming_templates (
  id          TEXT PRIMARY KEY,
  name        TEXT NOT NULL,
  media_type  TEXT NOT NULL CHECK (media_type IN ('movie','tv','anime')),
  template    TEXT NOT NULL,
  is_default  INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0,1)),
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE UNIQUE INDEX uq_naming_default
  ON naming_templates(media_type) WHERE is_default = 1;

CREATE TABLE libraries (
  id                     TEXT PRIMARY KEY,
  name                   TEXT NOT NULL,
  endpoint_id            TEXT NOT NULL REFERENCES endpoints(id) ON DELETE RESTRICT,
  root_path              TEXT NOT NULL,
  media_type             TEXT NOT NULL CHECK (media_type IN ('movie','tv','anime')),
  naming_template_id     TEXT REFERENCES naming_templates(id) ON DELETE SET NULL,
  provider_priority_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(provider_priority_json)),
  apply_policy           TEXT NOT NULL DEFAULT 'review_all' CHECK (apply_policy IN ('review_all','auto')),
  auto_threshold         INTEGER NOT NULL DEFAULT 90 CHECK (auto_threshold BETWEEN 0 AND 100),
  review_threshold       INTEGER NOT NULL DEFAULT 60 CHECK (review_threshold BETWEEN 0 AND 100),
  write_concurrency      INTEGER NOT NULL DEFAULT 4 CHECK (write_concurrency BETWEEN 1 AND 16),
  scan_options_json      TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(scan_options_json)),
  strm_options_json      TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(strm_options_json)),
  enabled                INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
  created_at             TEXT NOT NULL,
  updated_at             TEXT NOT NULL,
  CHECK (auto_threshold >= review_threshold)
);
CREATE INDEX idx_libraries_endpoint ON libraries(endpoint_id);

CREATE TABLE provider_configs (
  id              TEXT PRIMARY KEY,
  provider        TEXT NOT NULL UNIQUE CHECK (provider IN ('tmdb','bangumi')),
  enabled         INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
  credentials_enc TEXT,
  priority        INTEGER NOT NULL DEFAULT 0,
  options_json    TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(options_json)),
  updated_at      TEXT NOT NULL
);

-- ========== Provider 缓存 ==========
CREATE TABLE provider_cache (
  id           TEXT PRIMARY KEY,
  provider     TEXT NOT NULL CHECK (provider IN ('tmdb','bangumi')),
  cache_kind   TEXT NOT NULL CHECK (cache_kind IN (
                  'search_movie','search_tv','search_anime',
                  'detail_movie','detail_tv','detail_anime',
                  'season','episodes')),
  query_hash   TEXT NOT NULL,
  payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
  fetched_at   TEXT NOT NULL,
  expires_at   TEXT NOT NULL,
  UNIQUE (provider, cache_kind, query_hash)
);
CREATE INDEX idx_provider_cache_expires ON provider_cache(expires_at);

-- ========== 媒体条目与文件 ==========
CREATE TABLE media_items (
  id             TEXT PRIMARY KEY,
  library_id     TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
  parent_id      TEXT REFERENCES media_items(id) ON DELETE CASCADE,
  kind           TEXT NOT NULL CHECK (kind IN ('movie','tv','season','episode')),
  source_path    TEXT NOT NULL,
  parsed_title   TEXT,
  year           INTEGER,
  season         INTEGER,
  episode_start  INTEGER,
  episode_end    INTEGER,
  fingerprint    TEXT,
  status         TEXT NOT NULL CHECK (status IN (
                   'discovered','parsed','matched','planned','applied',
                   'needs_review','rejected','ignored','failed','missing')),
  confidence     INTEGER CHECK (confidence BETWEEN 0 AND 100),
  match_provider TEXT,
  match_id       TEXT,
  metadata_json  TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata_json)),
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL,
  CHECK (parent_id IS NULL OR parent_id <> id)
);
CREATE INDEX idx_items_library_status ON media_items(library_id, status);
CREATE INDEX idx_items_parent ON media_items(parent_id);
CREATE INDEX idx_items_fingerprint ON media_items(fingerprint);
CREATE UNIQUE INDEX uq_items_live_path
  ON media_items(library_id, source_path) WHERE status <> 'missing';

CREATE TABLE media_files (
  id            TEXT PRIMARY KEY,
  item_id       TEXT NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
  path          TEXT NOT NULL,
  role          TEXT NOT NULL CHECK (role IN (
                  'video','subtitle','nfo','poster','fanart','strm','other')),
  size          INTEGER,
  mtime_ms      INTEGER,
  hash          TEXT,
  last_seen_at  TEXT NOT NULL,
  missing_since TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  UNIQUE (item_id, path)
);
CREATE INDEX idx_files_item ON media_files(item_id);
CREATE INDEX idx_files_path ON media_files(path);
CREATE INDEX idx_files_missing ON media_files(missing_since);

CREATE TABLE candidates (
  id           TEXT PRIMARY KEY,
  item_id      TEXT NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
  provider     TEXT NOT NULL,
  provider_id  TEXT NOT NULL,
  score        INTEGER NOT NULL CHECK (score BETWEEN 0 AND 100),
  feature_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(feature_json)),
  raw_json     TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(raw_json)),
  selected     INTEGER NOT NULL DEFAULT 0 CHECK (selected IN (0,1)),
  created_at   TEXT NOT NULL,
  UNIQUE (item_id, provider, provider_id)
);
CREATE INDEX idx_candidates_item_score ON candidates(item_id, score DESC);
CREATE UNIQUE INDEX uq_candidates_selected
  ON candidates(item_id) WHERE selected = 1;

-- ========== 运行与日志 ==========
CREATE TABLE runs (
  id            TEXT PRIMARY KEY,
  library_id    TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
  kind          TEXT NOT NULL DEFAULT 'identify',
  scan_mode     TEXT NOT NULL DEFAULT 'incremental' CHECK (scan_mode IN ('incremental','full')),
  scope_item_id TEXT REFERENCES media_items(id) ON DELETE SET NULL,
  status        TEXT NOT NULL CHECK (status IN (
                  'queued','running','completed','failed','cancelled','interrupted')),
  stage         TEXT CHECK (stage IN ('scan','parse','scrape','done')),
  stats_json    TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(stats_json)),
  error         TEXT,
  created_at    TEXT NOT NULL,
  started_at    TEXT,
  finished_at   TEXT
);
CREATE INDEX idx_runs_library_created ON runs(library_id, created_at DESC);
CREATE INDEX idx_runs_status ON runs(status);

CREATE TABLE run_logs (
  id           TEXT PRIMARY KEY,
  run_id       TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  level        TEXT NOT NULL CHECK (level IN ('debug','info','warn','error')),
  message      TEXT NOT NULL,
  context_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(context_json)),
  created_at   TEXT NOT NULL
);
CREATE INDEX idx_run_logs_run_created ON run_logs(run_id, created_at);

-- ========== 变更单与操作 ==========
CREATE TABLE change_sets (
  id         TEXT PRIMARY KEY,
  library_id TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
  status     TEXT NOT NULL CHECK (status IN (
               'planned','applying','partially_applied','applied','undone','failed')),
  policy     TEXT NOT NULL CHECK (policy IN ('review_all','auto')),
  stats_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(stats_json)),
  created_at TEXT NOT NULL,
  applied_at TEXT,
  undone_at  TEXT
);
CREATE INDEX idx_changesets_library_created ON change_sets(library_id, created_at DESC);
CREATE INDEX idx_changesets_status ON change_sets(status);

CREATE TABLE change_ops (
  id           TEXT PRIMARY KEY,
  changeset_id TEXT NOT NULL REFERENCES change_sets(id) ON DELETE CASCADE,
  item_id      TEXT REFERENCES media_items(id) ON DELETE SET NULL,
  kind         TEXT NOT NULL CHECK (kind IN ('mkdir','rename','move','upload','write_text')),
  role         TEXT,
  source_path  TEXT,
  target_path  TEXT,
  payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
  inverse_json TEXT,
  confidence   INTEGER CHECK (confidence BETWEEN 0 AND 100),
  status       TEXT NOT NULL CHECK (status IN ('pending','running','applied','failed','skipped')),
  error        TEXT,
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL,
  applied_at   TEXT
);
CREATE INDEX idx_ops_changeset_status ON change_ops(changeset_id, status);
CREATE INDEX idx_ops_item ON change_ops(item_id);
CREATE INDEX idx_ops_kind_status_applied ON change_ops(kind, status, applied_at);

-- ========== 纠正、设置、备份 ==========
CREATE TABLE overrides (
  id           TEXT PRIMARY KEY,
  library_id   TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
  fingerprint  TEXT NOT NULL,
  provider     TEXT NOT NULL,
  provider_id  TEXT NOT NULL,
  payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL,
  UNIQUE (library_id, fingerprint)
);

CREATE TABLE settings (
  key        TEXT PRIMARY KEY,
  value_json TEXT NOT NULL CHECK (json_valid(value_json)),
  updated_at TEXT NOT NULL
);

CREATE TABLE backups (
  id            TEXT PRIMARY KEY,
  op_id         TEXT REFERENCES change_ops(id) ON DELETE SET NULL,
  original_path TEXT NOT NULL,
  backup_path   TEXT NOT NULL,
  size          INTEGER,
  created_at    TEXT NOT NULL,
  expires_at    TEXT
);
CREATE INDEX idx_backups_expires ON backups(expires_at);
CREATE INDEX idx_backups_op ON backups(op_id);
```

### 6.5 迁移与备份

- Alembic 每次迁移一个小版本；迁移前自动执行 `VACUUM INTO '/data/backups/db/pre_migrate_<version>.db'`。
- 启动时检查 `alembic_version`；迁移失败拒绝启动，保留旧库。
- 每日 03:00 备份数据库到 `/data/backups/db/`，保留 7 份。
- 文件备份与数据库备份分开；文件备份默认 30 天 / 2 GB，先到先清。
- `missing` 记录与 `provider_cache` 过期记录按保留策略清理；清理前只删实现记录，不动源文件。

---

## 7. API 设计

### 7.1 通用约定

- 前缀：`/api`。
- 内容类型：`application/json; charset=utf-8`；上传为 `multipart/form-data`。
- 认证：`ms_session` HttpOnly Cookie + `X-CSRF-Token`（所有非 GET / HEAD）。
- 分页：`?page=1&page_size=50`；`page_size` 上限 200。
- 列表响应：`{ "items": [...], "page": 1, "page_size": 50, "total": 123 }`。
- 错误响应：

```json
{
  "code": "CHANGESET_STATE_INVALID",
  "message": "变更单当前状态不允许应用",
  "detail": { "status": "applied" },
  "request_id": "req_01J..."
}
```

- 时间：UTC ISO 8601；前端按 `MEDIASPIDER_TZ` 展示。
- 所有写接口要求 CSRF；登录接口除外。
- OpenAPI 由 FastAPI 生成；前端用 `openapi-typescript` 生成类型。

### 7.2 认证

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/setup` | 首次初始化管理员；已有用户返回 409 |
| POST | `/api/auth/login` | 用户名 / 密码登录；设置 session cookie，返回 CSRF token |
| POST | `/api/auth/logout` | 注销当前会话 |
| GET | `/api/auth/me` | 当前用户、CSRF token、是否完成初始化 |

登录请求：

```json
{ "username": "admin", "password": "..." }
```

响应：

```json
{
  "user": { "id": "usr_01J...", "username": "admin" },
  "csrf_token": "csrf_...",
  "expires_at": "2026-12-16T12:00:00.000Z"
}
```

- 登录限流：每 IP 5 次 / 分钟，失败指数退避。
- 会话空闲 24 小时或绝对 7 天过期；每次请求刷新 `last_seen_at`（最多每分钟一次）。
- CSRF token 与会话绑定；不接受 Cookie 中的 CSRF token 作为唯一凭证。

### 7.3 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/endpoints` | 端点列表（凭据掩码） |
| POST | `/api/endpoints` | 创建端点并测试 |
| PATCH | `/api/endpoints/{id}` | 更新端点 |
| DELETE | `/api/endpoints/{id}` | 删除端点；被媒体库引用时 409 |
| POST | `/api/endpoints/{id}/test` | 测试连通性与能力 |
| POST | `/api/endpoints/{id}/refresh-capabilities` | 重新探测能力 |

创建端点请求：

```json
{
  "name": "家庭 OpenList",
  "kind": "openlist",
  "base_url": "http://192.168.1.8:5244",
  "root_path": "/",
  "credentials": {
    "token": "...",
    "poll_interval": "1.0",
    "consistency_timeout": "45"
  }
}
```

- 写并发在媒体库上配置（`write_concurrency`，默认 `4`，范围 `1–16`）；端点只保留硬上限 `16` 作为多个媒体库共享端点时的总并发保护。
- `poll_interval`：一致性轮询的最大间隔（秒），默认 `1.0`；实际间隔从 `0.1s` 指数退避到该值。
- `consistency_timeout`：等待最终一致的总超时（秒），默认 `45`。
- 非法或越界的调优值会回退到默认值，不影响端点创建。

响应只返回 `credentials_configured: true`，不返回明文。

### 7.4 媒体库

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/libraries` | 列表；含运行统计与待审数 |
| POST | `/api/libraries` | 创建 |
| GET | `/api/libraries/{id}` | 详情 |
| PATCH | `/api/libraries/{id}` | 更新 |
| DELETE | `/api/libraries/{id}` | 删除配置与历史，不删文件 |
| POST | `/api/libraries/{id}/test` | 测试端点与根路径 |
| POST | `/api/libraries/{id}/runs` | 兼容入口：等价于 `POST /api/runs` |

创建 / 更新请求：

```json
{
  "name": "电视剧库",
  "endpoint_id": "ep_01J...",
  "root_path": "/TV",
  "media_type": "tv",
  "naming_template_id": "tpl_01J...",
  "provider_priority": ["tmdb", "bangumi"],
  "apply_policy": "review_all",
  "auto_threshold": 90,
  "review_threshold": 60,
  "write_concurrency": 4,
  "scan_options": {
    "default_scan_mode": "incremental",
    "min_size_mb": 50,
    "max_depth": 12,
    "ignore_patterns": ["Sample", "Trailers", "Featurettes", "@eaDir"],
    "follow_symlinks": false,
    "hash_mode": "off"
  },
  "strm_options": {
    "metadata_target": "both",
    "mirror": { "endpoint_id": "ep_02J...", "root_path": "/Mirror/TV" },
    "strm_targets": [{ "endpoint_id": "ep_02J...", "root_path": "/STRM/TV" }],
    "url_strategy": "resolver",
    "content_template": "{{ playback_url }}\n"
  }
}
```

`hash_mode`：`off` / `changed` / `all`。默认 `off`，避免对大视频做全量哈希；外部重命名合并优先使用 `size + mtime`。

`write_concurrency`：应用 / 撤销时媒体库内条目之间的写并发数，默认 `4`，范围 `1–16`；单库实际并发 = `min(write_concurrency, endpoint.concurrency_limit)`，同一端点的多个媒体库共享端点级信号量，端点总并发不超过端点上限；同一条目内操作仍保持顺序。

### 7.5 运行

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/runs` | 创建识别运行 |
| GET | `/api/runs` | 运行历史（`library_id`、`status`、`scan_mode`） |
| GET | `/api/runs/{id}` | 运行详情 |
| GET | `/api/runs/{id}/events` | SSE 进度与日志 |
| POST | `/api/runs/{id}/cancel` | 取消 |
| POST | `/api/runs/{id}/retry` | 重试 `failed` / `cancelled` / `interrupted` 运行 |
| POST | `/api/items/{id}/scan` | 单条目扫描运行（`scope_item_id`） |

创建运行请求：

```json
{
  "library_id": "lib_01J...",
  "scan_mode": "incremental",
  "scope_item_id": null
}
```

- `scan_mode` 默认 `incremental`。
- `scope_item_id` 必须属于该媒体库；仅允许 `movie` / `tv`，服务端会展开子树。
- 同一媒体库已有运行中任务时返回 409 `RUN_ACTIVE`。
- 响应 202：

```json
{
  "id": "run_01J...",
  "status": "queued",
  "scan_mode": "incremental",
  "scope_item_id": null,
  "events_url": "/api/runs/run_01J.../events"
}
```

运行详情：

```json
{
  "id": "run_01J...",
  "library_id": "lib_01J...",
  "kind": "identify",
  "scan_mode": "incremental",
  "scope_item_id": null,
  "status": "running",
  "stage": "scrape",
  "stats": {
    "scanned": 1284,
    "processed": 15,
    "skipped": 1269,
    "missing": 2,
    "merged": 4,
    "parsed": 15,
    "matched": 14,
    "needs_review": 3,
    "rejected": 1
  },
  "error": null,
  "created_at": "...",
  "started_at": "...",
  "finished_at": null
}
```

### 7.6 SSE

`GET /api/runs/{id}/events`：

```
Content-Type: text/event-stream
Cache-Control: no-cache
```

事件类型：

| event | data |
|---|---|
| `snapshot` | 当前运行完整状态（连接建立时） |
| `progress` | `{stage, done, total, percent, stats}` |
| `log` | `{id, level, message, at}` |
| `done` | `{status, stats, error}` |
| `heartbeat` | `{}` |

- 每个事件带 `id:`（`run_logs.id` 或进度序号），支持 `Last-Event-ID` 重放。
- 连接建立后先发 `snapshot`，再按 `Last-Event-ID` 补发日志，最后订阅实时事件。
- 心跳每 15 秒；30 秒无事件发送注释行。
- 运行结束后发送 `done` 并关闭。

### 7.7 条目

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/items` | 条目列表；默认仅顶层 `movie` / `tv`，排除 `missing` |
| GET | `/api/items/{id}` | 详情：解析、匹配、候选、文件、子条目 |
| POST | `/api/items/{id}/scan` | 单条目扫描运行 |
| POST | `/api/items/{id}/match` | 人工指定匹配 |

列表参数：

- `library_id`（必填）
- `kind`：`movie` / `tv` / `season` / `episode`
- `status`：可重复
- `parent_id`
- `include_children=true`
- `include_missing=true`
- `q`：标题 / 原名 / 文件名模糊搜索
- `page` / `page_size`

列表默认排序：`updated_at DESC`；可选 `confidence ASC`、`title ASC`。

详情响应：

```json
{
  "id": "item_01J...",
  "library_id": "lib_01J...",
  "parent_id": null,
  "kind": "tv",
  "source_path": "/繁花",
  "display_path": "/TV/繁花",
  "title": "繁花",
  "year": 2023,
  "status": "matched",
  "confidence": 94,
  "provider": "tmdb",
  "provider_id": "229971",
  "metadata": {},
  "children": [
    {
      "id": "item_01J...",
      "kind": "episode",
      "season": 1,
      "episode_start": 1,
      "episode_end": 1,
      "status": "applied",
      "confidence": 94,
      "files": []
    }
  ],
  "files": [],
  "candidates": []
}
```

人工匹配请求：

```json
{ "provider": "tmdb", "provider_id": "229971" }
```

- 仅允许对刮削单元（`movie` / `tv`）操作；单集请求返回 422。
- 成功后写入 `overrides`（剧集指纹 = 归一化标题 + 年份；电影 = 标题 + 年份 + 大小档位），并更新整部剧。

### 7.8 变更单

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/changesets` | 基于已识别条目生成变更单 |
| GET | `/api/changesets` | 列表（`library_id`、`status`） |
| GET | `/api/changesets/{id}` | 详情（含操作） |
| PATCH | `/api/changesets/{id}/operations/{op_id}` | 修改目标路径 / 启用禁用 |
| POST | `/api/changesets/{id}/apply` | 应用（可指定操作子集） |
| POST | `/api/changesets/{id}/undo` | 撤销（可指定操作子集） |
| POST | `/api/changesets/{id}/retry` | 重置 enabled 的 failed 操作并重新应用 |

创建请求：

```json
{
  "library_id": "lib_01J...",
  "item_ids": ["item_01J...", "item_02J..."]
}
```

- `item_ids` 省略时默认整个媒体库。
- 允许 `movie` / `tv`；剧集自动展开到季 / 单集。
- `missing` / `ignored` / `rejected` 条目排除。
- 无变化操作剔除；全部无变化时返回 409 `NO_CHANGES`，不创建空变更单。
- 响应 201：

```json
{
  "id": "cs_01J...",
  "library_id": "lib_01J...",
  "status": "planned",
  "policy": "review_all",
  "stats": {
    "selected": 9,
    "items": 3,
    "ops": 9,
    "skipped_noop": 24,
    "auto": 0,
    "review": 9
  },
  "operations": [
    {
      "id": "op_01J...",
      "item_id": "item_01J...",
      "kind": "move",
      "role": "video",
      "source_path": "/最后生还者/Season 01/The.Last.of.Us.S01E02.mkv",
      "target_path": "/最后生还者/Season 01/最后生还者 - S01E02.mkv",
      "confidence": 79,
      "status": "pending"
    }
  ],
  "created_at": "...",
  "applied_at": null,
  "undone_at": null
}
```

应用：

- 请求体 `{ "op_ids": ["op_..."] }`；省略表示全部 `pending`。
- 状态必须为 `planned` / `partially_applied`，否则 409。
- 返回 202 `{ "id": "cs_...", "status": "applying" }`；前端轮询详情。
- 同一媒体库有运行中任务或另一个应用时 409 `LIBRARY_BUSY`。

撤销：

- 状态必须为 `applied` / `partially_applied`。
- 返回 202；轮询详情。
- 无法撤销的操作逐项报告，不阻塞其他操作。

### 7.9 设置

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/settings` | 非密钥设置 + 密钥掩码 |
| PUT | `/api/settings/providers` | Provider 密钥 / 优先级 |
| PUT | `/api/settings/templates` | 命名模板 |
| DELETE | `/api/settings/templates/{id}` | 删除命名模板 |
| PUT | `/api/settings/emby` | Emby 配置 |
| PUT | `/api/settings/notifications` | Webhook 通知配置 |
| PUT | `/api/settings/general` | 日志级别、时区、清理策略 |

- 密钥写入后只返回 `configured: true`、`masked: "••••7f2a"`。
- 保存密钥时先加密再入库；空字符串表示不修改，`null` 表示清除。

### 7.10 健康检查与流

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 无鉴权；返回版本、DB、worker、迁移状态、`needs_setup` |
| GET | `/api/stream/{token}` | 可选；校验签名后 302 到当前播放地址 |

健康响应：

```json
{
  "status": "ok",
  "version": "0.1.0",
  "db": "ok",
  "migrations": "current",
  "worker": "idle",
  "needs_setup": false
}
```

`/api/stream/{token}`：

- token 使用 Fernet / itsdangerous 签名，包含 `endpoint_id`、`logical_path`、`expires_at`。
- 验证后调用 OpenList 解析播放地址，302；不缓存签名 URL。
- 仅 GET；禁止路径越界；过期返回 410。

---

### 7.11 响应 DTO 契约

**原则**

- Pydantic v2 `response_model` 是唯一来源；路由不得返回裸 `dict`。
- OpenAPI 快照测试保证契约稳定；前端用 `openapi-typescript` 生成 `src/api/schema.d.ts`，不手写 DTO。
- JSON 字段保持 snake_case；时间统一 UTC ISO 8601；ID 为带前缀 ULID 字符串。
- 可空字段显式 `| null`；新增字段必须可选，禁止删除字段或修改类型。
- 列表统一 `PageDTO<T>`；错误统一 `ApiErrorDTO`；DELETE / logout 返回 204；apply / undo / cancel 返回 202 + 对应 Ack DTO。
- 响应 DTO 不暴露凭据密文、Provider 原始 JSON、操作内部载荷与反向信息。

以下 TypeScript 形态是 `openapi-typescript` 生成结果的阅读版本；后端 Pydantic 模型必须生成相同 schema。

#### 7.11.1 通用 DTO 与枚举

```ts
type ProviderName = "tmdb" | "bangumi";
type MediaType = "movie" | "tv" | "anime";
type EndpointKind = "openlist" | "local";
type ItemKind = "movie" | "tv" | "season" | "episode";
type ItemStatus =
  | "discovered" | "parsed" | "matched" | "planned" | "applied"
  | "needs_review" | "rejected" | "ignored" | "failed" | "missing";
type ScanMode = "incremental" | "full";
type RunKind = "identify";
type RunStatus = "queued" | "running" | "completed" | "failed" | "cancelled" | "interrupted";
type RunStage = "scan" | "parse" | "scrape" | "done";
type ChangeSetStatus =
  | "planned" | "applying" | "partially_applied" | "applied" | "undone" | "failed";
type ApplyPolicy = "review_all" | "auto";
type ChangeOpKind = "mkdir" | "rename" | "move" | "upload" | "write_text";
type ChangeOpStatus = "pending" | "running" | "applied" | "failed" | "skipped";
type FileRole = "video" | "subtitle" | "nfo" | "poster" | "fanart" | "strm" | "other";
type ChangeOpRole = FileRole | "movie_nfo" | "episode_nfo" | "tvshow_nfo";
type ChangeSetAckStatus = "applying" | "undoing";
type HashMode = "off" | "changed" | "all";
type MetadataTarget = "source" | "mirror" | "both";
type UrlStrategy = "direct" | "resolver";
type LogLevel = "debug" | "info" | "warn" | "error";

interface PageDTO<T> {
  items: T[];
  page: number;
  page_size: number;
  total: number;
}

interface ApiErrorDTO {
  code: string;
  message: string;
  detail: Record<string, unknown> | null;
  request_id: string;
}

interface EndpointRootDTO {
  endpoint_id: string;
  root_path: string;
}

interface RunStatsDTO {
  scanned: number;
  processed: number;
  skipped: number;
  missing: number;
  merged: number;
  parsed: number;
  matched: number;
  needs_review: number;
  rejected: number;
}
```

#### 7.11.2 资源 DTO

**认证**

```ts
interface UserDTO {
  id: string;
  username: string;
}

interface AuthSessionDTO {
  user: UserDTO;
  csrf_token: string;
  expires_at: string;
}

interface MeDTO {
  user: UserDTO;
  csrf_token: string;
  expires_at: string;
  needs_setup: boolean;
}
```

**端点**

```ts
interface EndpointCapabilitiesDTO {
  list: boolean;
  stat: boolean;
  mkdir: boolean;
  rename: boolean;
  move: boolean;
  upload: boolean;
  write_text: boolean;
  delete: boolean;
  hash: boolean;
  playback_url: boolean;
  driver: string;
  concurrency_limit: number;
}

interface EndpointDTO {
  id: string;
  name: string;
  kind: EndpointKind;
  base_url: string | null;
  root_path: string;
  credentials_configured: boolean;
  enabled: boolean;
  capabilities: EndpointCapabilitiesDTO | null;
  capabilities_checked_at: string | null;
  created_at: string;
  updated_at: string;
}

interface EndpointTestDTO {
  ok: boolean;
  latency_ms: number | null;
  capabilities: EndpointCapabilitiesDTO | null;
  message: string | null;
}
```

未探测成功时 `capabilities` 为 null；`EndpointDTO` 仍可返回，`capabilities_checked_at` 为 null。

**媒体库**

```ts
interface ScanOptionsDTO {
  default_scan_mode: ScanMode;
  min_size_mb: number;
  max_depth: number;
  ignore_patterns: string[];
  follow_symlinks: boolean;
  hash_mode: HashMode;
  video_exts: string[];
  companion_exts: string[];
}

interface StrmOptionsDTO {
  metadata_target: MetadataTarget;
  mirror: EndpointRootDTO | null;
  strm_targets: EndpointRootDTO[];
  url_strategy: UrlStrategy;
  content_template: string;
}

interface LibraryStatsDTO {
  item_count: number;
  review_count: number;
  missing_count: number;
  last_run_at: string | null;
  last_run_status: RunStatus | null;
}

interface LibraryDTO {
  id: string;
  name: string;
  endpoint_id: string;
  root_path: string;
  media_type: MediaType;
  naming_template_id: string | null;
  provider_priority: ProviderName[];
  apply_policy: ApplyPolicy;
  auto_threshold: number;
  review_threshold: number;
  write_concurrency: number;
  scan_options: ScanOptionsDTO;
  strm_options: StrmOptionsDTO;
  schedule: LibraryScheduleDTO;
  enabled: boolean;
  stats: LibraryStatsDTO;
  created_at: string;
  updated_at: string;
}

interface LibraryTestDTO {
  ok: boolean;
  latency_ms: number | null;
  message: string | null;
}
```

**运行**

```ts
interface RunDTO {
  id: string;
  library_id: string;
  kind: RunKind;
  scan_mode: ScanMode;
  scope_item_id: string | null;
  status: RunStatus;
  stage: RunStage | null;
  stats: RunStatsDTO;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

interface RunAcceptedDTO {
  id: string;
  status: RunStatus;
  scan_mode: ScanMode;
  scope_item_id: string | null;
  events_url: string;
}

interface RunCancelAckDTO {
  id: string;
  status: RunStatus;
}
```

**条目**

```ts
interface ItemMetadataDTO {
  title: string;
  original_title: string | null;
  aliases: string[];
  year: number | null;
  overview: string | null;
  poster_url: string | null;
  backdrop_url: string | null;
  genres: string[];
  runtime_minutes: number | null;
  rating: number | null;
  provider: ProviderName;
  provider_id: string;
  external_ids: Record<string, string>;
}

interface CandidateDTO {
  id: string;
  provider: ProviderName;
  provider_id: string;
  score: number;
  selected: boolean;
  title: string;
  year: number | null;
  overview: string | null;
  poster_url: string | null;
  reason: string | null;
}

interface ItemFileDTO {
  id: string;
  path: string;
  role: FileRole;
  size: number | null;
  mtime_ms: number | null;
  hash: string | null;
  last_seen_at: string;
  missing_since: string | null;
}

interface ItemSummaryDTO {
  id: string;
  library_id: string;
  parent_id: string | null;
  kind: ItemKind;
  source_path: string;
  display_path: string;
  title: string | null;
  year: number | null;
  season: number | null;
  episode_start: number | null;
  episode_end: number | null;
  status: ItemStatus;
  confidence: number | null;
  provider: ProviderName | null;
  provider_id: string | null;
  updated_at: string;
}

interface ItemDetailDTO extends ItemSummaryDTO {
  metadata: ItemMetadataDTO | null;
  children: ItemSummaryDTO[];
  files: ItemFileDTO[];
  candidates: CandidateDTO[];
  created_at: string;
}
```

**变更单**

```ts
interface ChangeSetStatsDTO {
  selected: number;
  items: number;
  ops: number;
  skipped_noop: number;
  auto: number;
  review: number;
}

interface ChangeOpDTO {
  id: string;
  item_id: string | null;
  kind: ChangeOpKind;
  role: ChangeOpRole | null;
  source_path: string | null;
  target_path: string | null;
  confidence: number | null;
  gate: "auto" | "review" | "suspect" | null;
  reason: string | null;
  status: ChangeOpStatus;
  error: string | null;
  applied_at: string | null;
}

interface ChangeSetSummaryDTO {
  id: string;
  library_id: string;
  status: ChangeSetStatus;
  policy: ApplyPolicy;
  stats: ChangeSetStatsDTO;
  created_at: string;
  applied_at: string | null;
  undone_at: string | null;
}

interface ChangeSetDTO extends ChangeSetSummaryDTO {
  operations: ChangeOpDTO[];
}

interface ChangeSetAckDTO {
  id: string;
  status: ChangeSetAckStatus;
}
```

Ack 状态是瞬态，不属于 `ChangeSetStatus`：apply 返回 `applying`，undo 返回 `undoing`；undo 期间资源 `status` 仍按 `applying` 处理，完成后为 `undone` / `partially_applied` / `failed`。前端轮询详情直到终态。

**设置**

```ts
interface CleanupSettingsDTO {
  log_retention_runs: number;
  backup_retention_days: number;
  backup_retention_bytes: number;
}

interface GeneralSettingsDTO {
  log_level: LogLevel;
  tz: string;
  cleanup: CleanupSettingsDTO;
}

interface ProviderConfigDTO {
  provider: ProviderName;
  enabled: boolean;
  priority: number;
  credentials_configured: boolean;
  credentials_masked: string | null;
}

interface NamingTemplateDTO {
  id: string;
  name: string;
  media_type: MediaType;
  template: string;
  is_default: boolean;
}

interface EmbyLibraryMappingDTO {
  library_id: string;
  emby_library: string;
  emby_item_id: string | null;
}

interface EmbyPathMappingDTO {
  source_prefix: string;
  target_prefix: string;
}

interface EmbySettingsDTO {
  base_url: string | null;
  api_key_configured: boolean;
  api_key_masked: string | null;
  library_mappings: EmbyLibraryMappingDTO[];
  path_mappings: EmbyPathMappingDTO[];
}

interface SettingsDTO {
  general: GeneralSettingsDTO;
  providers: ProviderConfigDTO[];
  templates: NamingTemplateDTO[];
  emby: EmbySettingsDTO;
  notifications: NotificationSettingsDTO | null;
}

interface NotificationSettingsDTO {
  webhook_url: string | null;
  enabled: boolean;
  configured: boolean;
}

interface LibraryScheduleDTO {
  enabled: boolean;
  mode: "interval" | "cron";
  interval_minutes: number;
  cron: string | null;
}
```

**健康**

```ts
interface HealthDTO {
  status: "ok" | "degraded";
  version: string;
  db: "ok" | "error";
  migrations: "current" | "pending" | "failed";
  worker: "idle" | "running" | "stopped";
  needs_setup: boolean;
}
```

#### 7.11.3 SSE 事件 DTO

```ts
interface SseProgressDataDTO {
  stage: RunStage;
  done: number;
  total: number;
  percent: number;
  stats: RunStatsDTO;
}

interface SseLogDataDTO {
  id: string;
  level: LogLevel;
  message: string;
  at: string;
}

interface SseDoneDataDTO {
  status: RunStatus;
  stats: RunStatsDTO;
  error: string | null;
}

type SseEvent =
  | { event: "snapshot"; data: RunDTO }
  | { event: "progress"; data: SseProgressDataDTO }
  | { event: "log"; data: SseLogDataDTO }
  | { event: "done"; data: SseDoneDataDTO }
  | { event: "heartbeat"; data: Record<string, never> };

type SseMessage = { id: string } & SseEvent;
```

SSE 线格式：`id: <run_logs.id | 进度序号>`、`event: <类型>`、`data: <JSON>`；`snapshot` 的 `data` 是完整 `RunDTO`。SSE 类型不通过 FastAPI `response_model` 生成；OpenAPI 不描述 `text/event-stream` body，事件 schema 由 `app/api/schemas.py` 中的 Pydantic 联合类型单独维护，前端由该 schema 生成或同步。

#### 7.11.4 端点 → 响应 DTO 映射

| 方法 | 路径 | 成功状态 | 响应 DTO |
|---|---|---:|---|
| POST | `/api/auth/setup` | 201 | `AuthSessionDTO` |
| POST | `/api/auth/login` | 200 | `AuthSessionDTO` |
| POST | `/api/auth/logout` | 204 | 无 body |
| GET | `/api/auth/me` | 200 | `MeDTO` |
| GET | `/api/endpoints` | 200 | `PageDTO<EndpointDTO>` |
| POST | `/api/endpoints` | 201 | `EndpointDTO` |
| PATCH | `/api/endpoints/{id}` | 200 | `EndpointDTO` |
| DELETE | `/api/endpoints/{id}` | 204 | 无 body |
| POST | `/api/endpoints/{id}/test` | 200 | `EndpointTestDTO` |
| POST | `/api/endpoints/{id}/refresh-capabilities` | 200 | `EndpointCapabilitiesDTO` |
| GET | `/api/libraries` | 200 | `PageDTO<LibraryDTO>` |
| POST | `/api/libraries` | 201 | `LibraryDTO` |
| GET | `/api/libraries/{id}` | 200 | `LibraryDTO` |
| PATCH | `/api/libraries/{id}` | 200 | `LibraryDTO` |
| DELETE | `/api/libraries/{id}` | 204 | 无 body |
| POST | `/api/libraries/{id}/test` | 200 | `LibraryTestDTO` |
| POST | `/api/libraries/{id}/runs` | 202 | `RunAcceptedDTO` |
| POST | `/api/runs` | 202 | `RunAcceptedDTO` |
| GET | `/api/runs` | 200 | `PageDTO<RunDTO>` |
| GET | `/api/runs/{id}` | 200 | `RunDTO` |
| GET | `/api/runs/{id}/events` | 200 | `text/event-stream` + `SseEvent` |
| POST | `/api/runs/{id}/cancel` | 202 | `RunCancelAckDTO` |
| POST | `/api/runs/{id}/retry` | 202 | `RunAcceptedDTO` |
| GET | `/api/items` | 200 | `PageDTO<ItemSummaryDTO>` |
| GET | `/api/items/{id}` | 200 | `ItemDetailDTO` |
| POST | `/api/items/{id}/scan` | 202 | `RunAcceptedDTO` |
| POST | `/api/items/{id}/match` | 200 | `ItemDetailDTO` |
| POST | `/api/changesets` | 201 | `ChangeSetDTO` |
| GET | `/api/changesets` | 200 | `PageDTO<ChangeSetSummaryDTO>` |
| GET | `/api/changesets/{id}` | 200 | `ChangeSetDTO` |
| PATCH | `/api/changesets/{id}/operations/{op_id}` | 200 | `ChangeOpDTO` |
| POST | `/api/changesets/{id}/apply` | 202 | `ChangeSetAckDTO` |
| POST | `/api/changesets/{id}/undo` | 202 | `ChangeSetAckDTO` |
| POST | `/api/changesets/{id}/retry` | 202 | `ChangeSetAckDTO` |
| GET | `/api/settings` | 200 | `SettingsDTO` |
| PUT | `/api/settings/providers` | 200 | `ProviderConfigDTO[]` |
| PUT | `/api/settings/templates` | 200 | `NamingTemplateDTO[]` |
| DELETE | `/api/settings/templates/{id}` | 204 | 无 body |
| PUT | `/api/settings/emby` | 200 | `EmbySettingsDTO` |
| PUT | `/api/settings/general` | 200 | `GeneralSettingsDTO` |
| GET | `/api/health` | 200 | `HealthDTO` |
| GET | `/api/stream/{token}` | 302 | 无 body |

所有非 2xx JSON 响应统一为 `ApiErrorDTO`；204 与 302 无 body。

#### 7.11.5 生成与校验

- DTO 模型集中在 `app/api/schemas.py`；请求 DTO 命名 `*CreateDTO` / `*UpdateDTO`，响应 DTO 命名 `*DTO`。
- 直接映射字段的响应 DTO 使用 `ConfigDict(from_attributes=True)`；请求 DTO 使用 `extra="forbid"`。
- 派生字段由 mapper 组装：`credentials_configured` / `*_masked`、`LibraryStatsDTO`、`display_path`、`title` ← `parsed_title`、`provider` ← `match_provider`、`provider_id` ← `match_id`、`CandidateDTO` 投影、`SseLogDataDTO.at` ← `created_at`、`ChangeOpDTO.reason` 来自变更操作的规划载荷（缺失为 null）。
- 每个返回 JSON 的 REST 路由必须声明 `response_model`；禁止返回裸 `dict` 或动态拼装的 JSON。SSE 与 302 流路由除外：SSE 通过 `responses` 的 `text/event-stream` 描述或独立事件 schema 维护。
- OpenAPI 快照：`tests/contracts/openapi.json`；`tests/contracts/test_openapi_snapshot.py` 重新生成并比较，漂移即 CI 失败。
- 路由映射测试：`tests/contracts/test_response_models.py` 断言每个路由的 `response_model` 与本表 7.11.4 一致。
- 前端：`npm run gen:api` 用 `openapi-typescript` 生成 `src/api/schema.d.ts`；生成文件提交到仓库，CI 检查其未过期。
- 版本策略：只新增可选字段；删除字段、修改类型或改变可空性需要显式版本升级。
- 全局异常处理：`RequestValidationError` → 422 `VALIDATION_ERROR`；`HTTPException` → 对应 code；`AppError` → `ApiErrorDTO`；不得返回 FastAPI 默认 `{"detail": ...}`。
- 每个路由通过 `responses={4xx: ApiErrorDTO, 5xx: ApiErrorDTO}` 或全局 OpenAPI `responses` 约定声明错误响应；快照测试覆盖。

---

## 8. 服务层与流水线设计

### 8.1 服务编排

| 服务 | 主要方法 | 事务边界 |
|---|---|---|
| `RunService` | `create_run`, `cancel_run`, `get_run` | 单事务创建 run；worker 每次进度更新短事务 |
| `ScanService` | `execute_run` | 每个扫描批次 / 条目组短事务 |
| `ItemService` | `list`, `get`, `scan_item`, `match` | 单事务 |
| `ChangesetService` | `plan`, `apply`, `undo`, `patch_op` | 计划单事务；应用按操作提交 |
| `LibraryService` | CRUD、测试端点 | 单事务 |
| `SettingsService` | 读取 / 保存、加密 | 单事务 |
| `PlaybackService` | 校验流 token、解析播放地址 | 无 DB 事务 |
| `EmbyService` | 刷新 / 验证 | 无 DB 事务；失败只记日志 |

### 8.2 扫描

#### 8.2.1 范围

| 模式 | 范围 | 解析 / 刮削 |
|---|---|---|
| `incremental` | 媒体库根路径或 `scope_item_id` 子树 | 仅新增、修改、重命名合并的条目 |
| `full` | 同上 | 全部条目重新解析；刮削按缓存 / TTL 重新评估 |
| 单条目 | `scope_item_id` 子树 | 默认增量 |

#### 8.2.2 算法

1. 解析库、端点、根路径；验证路径在库内。
2. 创建 `seen: dict[path, FileInfo]`、`ok_dirs`、`failed_dirs`。
3. 深度优先遍历：
   - 每个目录分页列出（本地 `os.scandir`；OpenList 分页）。
   - OpenList 列目录时强制 `refresh=true`（每个目录首页一次），绕过其目录缓存，
     确保扫描能看到其他客户端刚保存到网盘的文件。
   - 列目录失败 / 不完整 → 加入 `failed_dirs`，跳过该子树。
   - 成功 → 加入 `ok_dirs`。
4. 文件过滤：扩展名、大小、忽略规则、隐藏文件、符号链接（默认不跟随）。
5. 读取 `media_files` 中该范围的记录，构造 `recorded`。
6. 对账：
   - 路径命中：更新 `last_seen_at`、size、mtime、hash；若内容键变化 → `changed`。
   - 新文件 → `new`。
   - 记录存在但未见到 → `missing_candidates`。
7. 外部重命名合并（见 8.2.3）。
8. 未配对缺失：
   - 仅对 `ok_dirs` 下的记录置 `missing_since`。
   - OpenList 候选先 `stat` 确认；仍不存在才标记。
   - 条目无存活文件 → `missing`；父级同步。
9. 生成 `FileChange`：
   - `new` / `changed` / `merged` 进入解析。
   - `incremental` 跳过未变化；`full` 全部进入解析。
10. 聚合条目树（见 8.2.4），写 `media_items` / `media_files`。
11. 返回统计：`scanned / processed / skipped / missing / merged`。

#### 8.2.3 外部重命名 / 移动合并

输入：`missing_candidates`（旧记录）与 `new`（新文件）。

1. 按内容键分桶：
   - 双方有 hash 优先；
   - 否则 `size + mtime_ms`；
   - 无 mtime 退化 `size + basename`。
2. 桶内一对一配对；候选不唯一时用：
   - 扩展名一致；
   - 视频解析出的季 / 集号不冲突；
   - 标题 / 文件名相似度（rapidfuzz）。
3. 仍不唯一 → 放弃合并。
4. 整目录移动：允许一组文件一对一全匹配，标题随目录变化。
5. 合并动作：
   - 更新 `media_files.path`；
   - 更新 `media_items.source_path`；
   - 保留条目 ID、解析、匹配、候选、状态；
   - 父剧集 / 季路径按子文件重算。
6. 新文件名与旧解析明显冲突 → `needs_review`。
7. 未配对 → 回退「删除 + 新增」。

伴随文件：

- 视频配对成功后，同目录 NFO / 字幕 / 海报按目录映射跟随；
- 未跟随的再做独立内容配对。

#### 8.2.4 条目聚合

- 电影：一个视频 → 一个 `movie` 条目。
- 电视剧 / 动漫：
  - 顶层作品 → `tv` 条目；
  - 季目录 / 解析季号 → `season` 条目（可缺省）；
  - 单集 → `episode` 条目。
- 聚合键：`library_id + normalized_series_title + year + season`。
- 同一剧集的所有单集共享顶层匹配；单集不写 `candidates`。
- 无法归属的单集 → `needs_review`，不阻塞其他条目。

#### 8.2.5 指纹与哈希

- 指纹每次扫描更新；用于增量判断与预检。
- `hash_mode=off`：不计算视频 hash；NFO / 海报 / 字幕可计算小文件 hash。
- `hash_mode=changed`：仅对 size/mtime 变化的文件计算。
- `hash_mode=all`：全量计算；适合小库或需要强合并场景。
- 本地 hash 使用流式 SHA-256（1 MB chunk），不一次性读入内存。

### 8.3 解析

#### 8.3.1 输入选择

| 布局 | 主标题来源 | guessit 输入 |
|---|---|---|
| 电影 | 父目录名 | 父目录 + 文件名 |
| 平铺剧集 | 父目录名 | 相对路径 |
| 季结构 | 剧名 + 季号 | 相对路径或 `剧名 SxxExx` |
| 动漫发布组 | 顶层作品目录 | 顶层剧名 + 文件名 |

禁止：

- 把整个发布组目录拼进 guessit（会把 `[01-26]` 当集数范围）。
- 合成 `剧名 S1 01`（会被识别为多季）；使用 `S01E02`。

#### 8.3.2 步骤

1. 归一化：NFKC / NFC、全角转半角、分隔符、控制字符。
2. 布局识别。
3. 标题来源。
4. guessit 基础解析。
5. 动漫特化：字幕组、`第01话`、`01v2`、`SP/OVA/OAD/NCOP/NCED`、多集文件。
6. 电影识别：有年份且无集数 → 电影。
7. 多版本 / 合集：首版只记录，进入人工确认。
8. 自定义标签：`4K/4KSDR`、`杜比视界/HDR`、字幕标记。
9. 条目聚合。

#### 8.3.3 输出

```python
@dataclass(frozen=True)
class ParsedFile:
    source_path: str
    layout: Layout
    title: str
    original_title: str | None
    year: int | None
    season: int | None
    episode_start: int | None
    episode_end: int | None
    resolution: str | None
    source: str | None
    video_codec: str | None
    audio_codec: str | None
    release_group: str | None
    subtitle_tags: list[str]
    warnings: list[str]
```

解析器只做纯计算；不读写 DB、不访问网络。

#### 8.3.4 黄金语料

- `tests/golden/filenames/*.yml`：真实文件名 + 期望结果。
- 快照测试；新增规则必须补用例。
- 覆盖电影、平铺剧集、季结构、动漫发布组、多集、SP、字幕标签。

### 8.4 刮削

#### 8.4.1 单元

| 媒体 | 单元 |
|---|---|
| 电影 | 单部电影 |
| 电视剧 / 动漫 | 顶层 `tv` 条目（整部剧） |

- 每部剧一次搜索 + 一次剧集级详情。
- Provider 需要按季补拉时，适配器内部批量完成；不按单集请求。
- 单集不产生独立 `Candidate`。

#### 8.4.2 流程

1. 读取单元与解析结果。
2. 查询 Provider：
   - 电影：`search/movie`；
   - 电视剧：`search/tv`；
   - 动漫：Bangumi `search/subjects` + TMDB 补充。
3. 搜索缓存：`provider_cache`（`cache_kind=search_*`，TTL 7 天）。
4. 候选打分。
5. 硬规则过滤。
6. 选中最高分；低置信度 → `needs_review`。
7. 详情缓存（`detail_*` / `season` / `episodes`）。
8. 分发单集信息。
9. 写 `candidates`（仅单元）与 `media_items.metadata_json`。

#### 8.4.3 打分

```
score = 100 × (
    0.45 × title_similarity
  + 0.20 × year_score
  + 0.15 × type_score
  + 0.10 × episode_score
  + 0.10 × popularity_score
)
```

- `title_similarity`：归一化标题 / 别名 / 罗马音的最大值；`rapidfuzz.WRatio`。
- `year_score`：完全一致 1.0；±1 年 0.6；缺失 0.3。
- `type_score`：电影 / 剧集 / 动画匹配。
- `episode_score`：整部剧的季数 / 集数结构匹配；本地无集数信息时 0.5。
- `popularity_score`：Provider 热度 / 评分归一化。
- 硬规则：
  - 类型不匹配 → 淘汰；
  - 年份相差 > 2 → 分数上限 79；
  - 无候选 → `rejected` 或 `needs_review`（库配置）。
- 每个候选保存特征明细与 reason。

#### 8.4.4 Provider 行为

TMDB：

- 认证：API Key 或 Read Access Token。
- 语言：`zh-CN` 优先，缺失回退 `en-US`。
- 接口：`search/movie`、`search/tv`、`movie/{id}`、`tv/{id}`、`tv/{id}/season/{n}`、`configuration`。
- 剧集以 `tv/{id}` 为入口；分集按季批量拉取。
- 缓存：搜索 / 详情 / 季分别缓存；图片只存 URL。

Bangumi：

- 合法 `User-Agent` 必需；Token 可选。
- 接口：`/v0/search/subjects`、`/v0/subjects/{id}`、`/v0/episodes`。
- 条目类型过滤（动画 / 三次元）。
- 集数类型：本篇 / SP / OP / ED；本篇映射季集，SP 默认映射 Season 0（可配置忽略），OP/ED 默认忽略。
- 限流保守：默认 1 并发、1 req/s；Token 可提高。
- `/v0/episodes` 按 subject 分页一次取回整部列表。

#### 8.4.5 缓存与人工纠正

- `provider_cache` 键：`provider + cache_kind + query_hash`。
- `query_hash = sha256(canonical_json(query))`，键排序。
- TTL 默认 7 天；过期后重新请求。
- 手动刷新：删除对应缓存行。
- `overrides`：
  - 电视剧 / 动漫：归一化标题 + 年份；
  - 电影：归一化标题 + 年份 + 文件大小档位；
  - 命中 override 跳过搜索；Provider 数据变化时手动失效。

### 8.5 计划

#### 8.5.1 输入

- `library_id`
- `item_ids`（可选；顶层 `movie` / `tv`）
- 当前 `media_items` / `media_files` 事务快照

#### 8.5.2 范围

- 省略 `item_ids` → 整个媒体库。
- 剧集展开为其 `season` / `episode`。
- 排除 `missing` / `ignored` / `rejected`。
- `needs_review` / `planned` / `failed` 可进入计划，但保留低置信度提示。

#### 8.5.3 目标态

- 视频：命名模板渲染目标路径。
- 字幕：跟随视频同名。
- NFO / 海报 / 背景：按 `metadata_target` 写入源目录 / 镜像目录 / 两者；未配置 `mirror` 时，镜像落点回退为 `strm_targets`（与源目录相同则去重）。
- STRM：按 `strm_targets` 生成；内容模板可配置。
- 目录：按模板创建。

#### 8.5.4 操作生成

| 操作 | 生成条件 |
|---|---|
| `mkdir` | 目标目录不存在 |
| `rename` | 同目录改名 |
| `move` | 跨目录移动或同时改名 |
| `upload` | 海报 / 图片需要上传 |
| `write_text` | NFO / STRM 需要写入 |

同一目标路径只生成一个 `mkdir` 操作：计划阶段按 `target_path` 去重，避免同季多集并发创建同一目录。执行时按目录深度分层，父层完成后同层并行创建；撤销时按相反层序删除。

每个操作包含：

- `kind`、`role`、`source_path`、`target_path`；
- `payload_json`（目标端点 / 根路径 / 内容 hash / 备份策略）；
- `confidence` 与 `reason`；
- `inverse_json`（应用成功后写入）。

目标端点上下文放在 `payload_json`：

```json
{
  "source": { "endpoint_id": "ep_01J...", "root_path": "/TV" },
  "target": { "endpoint_id": "ep_02J...", "root_path": "/Mirror/TV" },
  "content_hash": "sha256:...",
  "backup": "if_exists"
}
```

#### 8.5.5 空操作剔除

| 操作 | 剔除条件 |
|---|---|
| `rename` / `move` | 规范化后 `source_path == target_path` |
| `mkdir` | 目标目录已存在 |
| `write_text` | 目标存在且内容 hash 相同（比较时忽略易变的 `dateadded`） |
| `upload` | 目标存在且同目标最近一次已应用的上传来自相同 Provider 图片 URL（内容 hash / 大小 + Provider 版本一致） |

- 剔除后无剩余操作的电影 / 剧集不进入变更单。
- `stats.skipped_noop` 记录剔除数量。
- 重复生成计划时，已整理好的文件自然为空。

#### 8.5.6 冲突与预检

冲突策略：

- 默认不覆盖。
- 同名文件存在 → 目标追加 ` (1)`、` (2)`。
- NFO / 海报需要覆盖 → 先备份，再替换。

预检（计划时 + 应用前）：

- 源文件仍存在且指纹未变。
- 目标父目录可创建 / 可写。
- 目标无冲突，或允许覆盖且有备份。
- 端点在线、能力满足、配额 / 空间足够。
- 路径在允许根内，无穿越。
- 本地磁盘空间足够。
- 只读检查最多 8 个在途并发执行；目标存在性按目录批量 `list` 并缓存，未知错误回退到逐路径 `stat`。

预检失败的操作不进入执行，记录 `error`。

### 8.6 应用与撤销

#### 8.6.1 应用顺序（按条目）

1. `mkdir` 目标目录。
2. `move` / `rename` 视频与关联字幕。
3. 备份已存在的 NFO / 海报。
4. `upload` 海报、`write_text` NFO。
5. 生成并写入 STRM。
6. 更新条目状态、源路径、文件路径与统计。

条目之间按 `write_concurrency` 并发；同一条目内严格按上述顺序执行。

#### 8.6.2 事务与幂等

- 每个操作独立短事务：`pending` → `running`（CAS）→ 执行 I/O → `applied` + `inverse_json` + `applied_at`；并发执行时 CAS 防止重复执行。
- 并发上限：单库并发 = `min(library.write_concurrency, endpoint.concurrency_limit)`；同一端点的所有媒体库共享 `endpoint_write_semaphores`，端点总在途写操作 ≤ `endpoint.concurrency_limit`。端点硬上限为 16，与媒体库上限一致。
- 操作失败 → `failed` + error；不阻塞同变更单其他条目；变更单最终 `partially_applied`。
- 幂等判断：
  - `rename` / `move`：目标存在且源不存在 → 视为已完成。
  - `write_text`：目标内容 hash 一致 → 视为已完成；若写入因目标已存在失败但 hash 一致，同样视为已完成。
  - `upload`：目标 hash / 大小一致 → 视为已完成；若上传因目标已存在失败但 hash / 大小一致，同样视为已完成。
  - `mkdir`：目录存在 → 视为已完成；并发下返回已存在（HTTP 200 + `code=403`（file exists）或 EEXIST）同样视为已完成，不记 `failed`。
- 进程重启：`running` 操作重新预检；按幂等规则继续，不盲目重试。
- DB 路径回写：视频移动后同步单集、季、剧集条目路径。模板不含季目录（单集直接位于剧集目录）时，季条目不再拥独立目录，保留原路径直到下一次扫描重整层级，避免与剧集条目共用 `source_path` 触发唯一约束。

#### 8.6.3 覆盖写与 OpenList

M0 结论：

- 123 / BAIDU / QUARK 的 `rename overwrite` 均失败，不可依赖。
- 覆盖已有 NFO / 海报采用：
  1. 备份原文件；
  2. 移除 / 移动到备份目录；
  3. 上传新文件；
  4. `get` + `list` + 大小 / hash 验证。
- 上传：
  - `File-Path` 头 URL 编码探测并缓存；
  - 123 / BAIDU 用 `quote(path, safe="")`；
  - QUARK 可能需 `quote(path, safe="/")` 或 raw；
  - 失败回退其他编码。
- QUARK 最终一致性：
  - 上传 / `mkdir` / `move` 后 `get` 与 `list` 可能短暂不一致；
  - 两者一致才算完成；
  - 超时 45 秒；
  - 不因一次 `list` 缺失立即重传。
- 瞬时 500（`object not found` / `upload proof fail` / `23008`）短重试 3 次。
- 移动进入新建目录前，等待目标目录在 `list` 中可见。
- 业务码检查：HTTP 200 + `code=403`（file exists）/ `code=500`（object not found）都必须处理。

#### 8.6.4 反向操作

| 正向 | inverse |
|---|---|
| `mkdir` | `rmdir`（仅空目录） |
| `rename` / `move` | 反向 move |
| `upload` / `write_text` 覆盖 | `restore_backup` |
| `upload` / `write_text` 新建 | `delete`（仅本工具创建且未被外部修改） |

#### 8.6.5 撤销

- 同一条目内逆序执行；条目之间按 `write_concurrency` 并发。
- 只撤销仍处于已知状态的操作：
  - 目标存在且源不存在 → 可逆；
  - 覆盖写 → 从备份恢复；
  - 新建文件 → 删除（仅本工具创建且未修改）。
- 无法撤销的操作跳过并报告，不阻塞其他操作。
- 撤销结果写入审计；变更单状态 `undone` / `partially_applied`。
- 备份保留：默认 30 天或 2 GB，先到先清。

### 8.7 STRM

`PlaybackUrlResolver`：

```python
class PlaybackUrlResolver(Protocol):
    async def resolve(self, endpoint_id: str, logical_path: str) -> str: ...
```

策略：

1. `direct`：直接使用 OpenList 解析出的播放地址。OpenList 若返回代理地址
   `/p/<path>`，改写为下载直链 `/d/<path>`，并在缺少时附加响应中的 `sign`
   查询参数；已是外部存储商直链的地址保持不变。
2. `resolver`（推荐）：STRM 写固定地址 `GET /api/stream/{token}`，服务端实时解析并 302。

- resolver 必须写入播放器可访问的**绝对** URL：配置 `MEDIASPIDER_PUBLIC_BASE_URL`
  后生成 `{base}/api/stream/{token}`；未配置时计划告警并退回相对路径。
- token 签名包含 `endpoint_id`、`logical_path`、`expires_at`；不包含明文凭据。
- token 默认有效期 365 天；重新计划 / 应用会重写 STRM 并续期。
- STRM 内容模板可配置，默认一行 `{{ playback_url }}` + 换行。
- 文件名与视频命名模板一致，扩展名 `.strm`；命名冲突时随实际目标视频追加 ` (1)`。
- 每个电影 / 单集一个 STRM。

### 8.8 Emby / Jellyfin

- 配置：地址、API Key（加密）、库映射（库名 + 可选 ItemId）、可选路径前缀映射。
- 应用成功后在后台刷新；失败只记录告警，不影响应用结果。按以下顺序选择：
  1. `POST /Items/{ItemId}/Refresh`：立即排入 Jellyfin 的高优先级刷新队列并返回，
     等价于 Web UI 的「刷新元数据 → 扫描新的和有修改的文件」。ItemId 取配置值；
     未配置时按 `emby_library` 从 `GET /Library/VirtualFolders` 解析。请求显式
     携带 `metadataRefreshMode=Default&imageRefreshMode=Default&Recursive=true`
     （服务端默认 `None`，不会真正刷新元数据/图片）。库根 ItemId 会在后台
     `ValidateChildren`，刷新元数据并发现新增 / 修改的文件。
  2. 无法定位 ItemId 时，`POST /Library/Media/Updated`：把本次应用的
     rename/move/upload/write_text 折算为 Jellyfin 可见的本地绝对路径并上报。
     rename/move 报告源路径 `Deleted`、目标路径 `Created`；upload/write_text
     报告 `Modified`。OpenList 逻辑路径无法被 Jellyfin 访问，自动跳过；
     `mkdir` 不产生条目。注意该接口走 Jellyfin 实时监控链路，会等待
     `LibraryMonitorDelay`（默认 60 秒）后才处理，适合轻量兜底而非即时刷新。
  3. 仍无法定位库时，`POST /Library/Refresh` 全库扫描。
- 路径前缀映射（`path_mappings`）：把本服务看到的路径前缀替换为 Jellyfin
  挂载的路径前缀，用于 Docker 等两边挂载点不同的部署；按最长前缀匹配。
- v1.0：拉取 Emby 条目与预期比对，报告缺失 / 命名异常。

### 8.9 置信度门控（M5）

- 计划阶段为每个操作写入顶层条目的 `confidence`、`gate_status` 与 `gate_hard_rule`。
- `apply_policy=auto` 时按阈值分类为 `auto` / `review` / `suspect`，写入
  `change_ops.payload_json.gate`；`review_all` 全部为 `review`。
- 自动应用：创建变更单后立即应用 `gate=auto` 的子集；库忙则保持 `planned`，
  可稍后整体应用。完整成功为 `applied`，仍有 pending 为 `partially_applied`。
- 例外队列：`pending` 且 `gate∈{review,suspect}` 的操作；`partially_applied`
  下仍可 PATCH 路径/启停并重新预检，随后 `POST /apply` 应用剩余操作。
- `stats.auto` / `stats.review` 是分类快照：操作应用后仍保留 gate 并继续计数。
- 硬规则绝对优先：`gate_status` 不是 `matched/planned/applied`，或本地与 Provider
  年份相差 > 2，即使 confidence=100 也不自动。
- 单个操作失败保留 `failed`；后台整体异常且仍有 pending 操作时为
  `partially_applied`，保证队列可继续处理。

---

## 9. 适配器设计

### 9.1 MediaEndpoint 协议

```python
class MediaEndpoint(Protocol):
    endpoint_id: str

    async def capabilities(self, refresh: bool = False) -> EndpointCapabilities: ...
    async def list_dir(
        self, path: str, page: int = 1, page_size: int = 200, *, refresh: bool = False
    ) -> DirPage: ...
    async def stat(self, path: str) -> FileInfo | None: ...
    async def read_bytes(self, path: str, limit: int) -> bytes: ...
    async def mkdir(self, path: str) -> None: ...
    async def rename(self, source: str, target: str) -> None: ...
    async def move(self, source: str, target: str) -> None: ...
    async def upload(self, local_path: Path, target: str) -> None: ...
    async def write_text(self, target: str, content: str) -> None: ...
    async def delete(self, path: str) -> None: ...
```

- `path` 为「endpoint 路径」：`endpoint.root_path` + library root + logical path，已规范化。
- 适配器内部再做根路径校验，拒绝 `..` 与越界。
- `delete` 仅用于撤销本工具创建的文件；业务层不得用它删除源视频。
- `capabilities` 返回：

```python
@dataclass(frozen=True)
class EndpointCapabilities:
    list: bool
    stat: bool
    mkdir: bool
    rename: bool
    move: bool
    upload: bool
    write_text: bool
    delete: bool
    hash: bool
    playback_url: bool
    driver: str
    concurrency_limit: int = 16
```

`concurrency_limit` 是端点写并发的硬上限（默认 16，与媒体库 `write_concurrency` 上限一致），由适配器按 kind 提供，作为端点级写信号量容量。

### 9.2 本地文件系统

- `base_url` 是容器挂载点（如 `/media`）；`root_path` 是挂载内路径。
- 列目录：`os.scandir`；不跟随符号链接（默认）。
- 写文件：临时文件 + 原子 `os.replace`。
- 覆盖前备份到 `/data/backups/files/`。
- 检查磁盘空间与权限。
- hash：流式 SHA-256；可配置。
- 写并发上限：`concurrency_limit = 16`（适配器常量，与 OpenList 一致）；实际并发由媒体库 `write_concurrency` 决定，并受端点级信号量共同限制。
- 大目录遍历：`scandir` 迭代；不一次性 `listdir`。

### 9.3 OpenList

- 认证：
  - 优先 API Token；
  - 也可用户名 / 密码登录换取 token；
  - token 失效自动重登一次。
- 操作：列目录、get、mkdir、rename、move、copy、remove、流式上传、表单上传、播放地址解析。
- 请求：
  - 每个端点独立并发上限（默认 16），作为 `EndpointCapabilities.concurrency_limit` 由适配器提供。
  - 该上限同时作为媒体库 `write_concurrency` 的封顶值与端点级写信号量容量，与媒体库上限一致。
  - 429 / 5xx 指数退避，最多 3 次；4xx 不重试。
  - 检查业务 `code`，不能只看 HTTP 200。
- 上传：
  - 流式接口，避免内存占用。
  - `File-Path` 编码探测：`all` / `slashes` / `raw`，按端点缓存。
  - 上传后 `get` + `list` 验证。
- 覆盖：
  - 不使用 `rename` 覆盖。
  - 备份 → 移除 / 移动 → 上传 → 验证。
- 最终一致性：
  - QUARK 30–45 秒；
  - 轮询 `get` + `list`；
  - 不立即重复上传。
- 能力探测：
  - 保存端点 / 启动时查询；
  - 不支持的操作在计划阶段标记失败；
  - 能力缓存，可手动刷新。
- 路径：
  - 规范化、NFC、URL 编码；
  - 拒绝根外路径；
  - 中文 / 空格 / 特殊字符测试。

### 9.4 Emby

- 认证：API Key。
- 接口：`/System/Info`（连通性）、`/Library/Media/Updated`（路径级增量刷新）、
  `/Items/{ItemId}/Refresh`（定向刷新）、`/Library/Refresh`（全库兜底）、
  `/Library/VirtualFolders`（按库名解析 ItemId）。
- 定向刷新显式传
  `metadataRefreshMode=Default&imageRefreshMode=Default&Recursive=true`，与 Web UI
  的「扫描新的和有修改的文件」一致；API 默认 `None` 不会真正刷新。
- 超时短；失败只记日志。
- 不参与识别或计划。

---

## 10. Provider 与缓存

### 10.1 ScrapeProvider 协议

```python
class ScrapeProvider(Protocol):
    name: str
    supported_types: set[MediaType]

    async def search(self, query: ScrapeQuery) -> list[CandidateData]: ...
    async def fetch(self, provider_id: str, media_type: MediaType) -> Metadata: ...
    async def fetch_season(self, provider_id: str, season: int) -> SeasonMetadata: ...
    async def fetch_episodes(self, provider_id: str) -> list[EpisodeMeta]: ...
```

- Provider 只返回数据；打分与选择在 `scraper`。
- Provider 错误分可重试 / 不可重试。
- 单个 Provider 失败按库优先级降级到下一个。

### 10.2 缓存

- 表：`provider_cache`。
- 键：`provider + cache_kind + query_hash`。
- 值：原始响应 JSON（或规范化后的 DTO）。
- TTL：7 天；图片 URL 随详情缓存。
- 失效：手动刷新、Provider 配置变更、库 Provider 优先级变更不影响缓存键。
- 不缓存：密钥、用户信息、播放地址（签名 URL 会过期）。

### 10.3 限流

| Provider | 默认并发 | 默认速率 | 备注 |
|---|---:|---:|---|
| TMDB | 4 | 40 req / 10s | 按官方限额留余量 |
| Bangumi | 1 | 1 req/s | Token 可提高；保守 |

- 所有请求共享全局 `asyncio.Semaphore`。
- 429 读取 `Retry-After`，退避。
- 连续失败熔断：同一 Provider 5 次失败后暂停 60 秒。

---

## 11. 任务执行器、调度与事件

### 11.1 Runner

- 一个 `asyncio.Task` 消费 `runs(status=queued)`。
- 每次只运行一个（MVP）；通过 DB 行锁 / 状态 CAS 抢占。
- 运行开始：`queued → running`；写 `started_at`。
- 运行结束：`completed / failed / cancelled`；写 `finished_at`。
- 每阶段更新 `stage` 与 `stats_json`；进度写入节流（最多每 500ms 一次）。
- 取消：设置 `run.cancel_requested`（内存 + DB 标记）；阶段 / 条目边界检查。
- 进程重启：`running → interrupted`；不自动恢复，用户重试。

### 11.2 锁

- `library_locks: dict[library_id, asyncio.Lock]`：
  - 同一媒体库的识别运行与应用互斥；
  - 全局运行数 ≤ 1（MVP）。
- `library_write_semaphores: dict[library_id, asyncio.Semaphore]`：应用 / 撤销时在条目之间限制并发，容量 = `min(library.write_concurrency, endpoint.concurrency_limit)`，默认 4。
- `endpoint_write_semaphores: dict[endpoint_id, asyncio.Semaphore]`：同一端点的所有写入共享，容量 = `endpoint.concurrency_limit`（默认 16）；每个写操作先获取库信号量，再获取端点信号量，保证端点总在途写操作 ≤ 上限。
- 端点读请求仍受各自并发上限约束；写操作不再使用 OpenList 默认的串行端点锁。
- Provider 信号量独立于端点锁与写并发。

### 11.3 SSE 事件总线

- 内存订阅：`dict[run_id, set[asyncio.Queue]]`。
- 发布事件时非阻塞 `put_nowait`；队列满则丢弃最旧事件并记录。
- 新连接：读 DB 当前状态 + `run_logs` 重放，再订阅。
- 事件不持久化进度；日志持久化。
- 运行结束 60 秒后清理订阅。

### 11.4 调度器（M6）

- APScheduler `AsyncIOScheduler`，MemoryJobStore；启动时按 `libraries.schedule_json`
  重建 job，库创建 / 更新 / 删除时同步；默认关闭（`enabled=false`）。
- `MEDIASPIDER_SCHEDULER_ENABLED` 控制是否启动调度器；CLI 不启动。
- 每个库可配置 interval（分钟）或 5 段 cron；非法配置跳过并记录 warning。
- 默认执行增量识别；auto 库在 `processed>0` 且无开放变更单时链式生成并应用变更单。
- 任务幂等：同一库同一时间只允许一个运行；库忙只记日志，下轮重试。
- 失败运行可通过 `POST /api/runs/{id}/retry` 重试；失败变更单通过
  `POST /api/changesets/{id}/retry` 重置并应用 failed 操作。
- 终态事件通过 Webhook 通知（`PUT /api/settings/notifications`）：`run.completed`、
  `run.failed`、`changeset.applied/partially_applied/failed/undone`；5 秒超时，
  失败只告警。

### 11.5 单条目扫描

- `POST /api/items/{id}/scan` 创建 `run(scope_item_id=item_id, scan_mode=incremental)`。
- 服务端展开子树；扫描范围只包含该条目。
- 不影响媒体库其他条目；仍写入同一 `runs` / `run_logs`。
- 同一媒体库已有运行 / 应用时 409。

---

## 12. 认证、安全与密钥

### 12.1 认证

- 单用户；`users` 表。
- 密码：Argon2id（`argon2-cffi`），参数按 OWASP 建议。
- 首次初始化：环境变量或 `/api/auth/setup`；存在用户后 setup 关闭。
- 登录失败限流：IP + 用户名，指数退避。

### 12.2 会话与 CSRF

- 服务端 session：随机 32 字节，DB 存 SHA-256；Cookie 存原文。
- Cookie：`ms_session`，`HttpOnly`、`SameSite=Lax`、`Path=/`；HTTPS 时 `Secure`。
- 绝对过期 7 天；空闲 24 小时过期。
- CSRF：session 绑定的随机 token；所有非 GET / HEAD 请求要求 `X-CSRF-Token`。
- 登录 / setup 不做 CSRF（无会话）；登录成功后轮换 session ID。

### 12.3 密钥

- `MEDIASPIDER_SECRET_KEY` 或 `/data/secret.key`（0600）。
- Fernet 加密：
  - `endpoints.credentials_enc`
  - `provider_configs.credentials_enc`
  - Emby API Key
- API 永不返回明文；只返回 `configured` / `masked`。
- 日志脱敏：`token`、`api_key`、`password`、`cookie`、`authorization`。

### 12.4 路径与 SSRF

- 所有路径基于 `endpoint.root_path + library.root_path` 解析；拒绝 `..`、根外路径、NUL。
- 本地端点不跟随符号链接；如必须支持，显式开关。
- 端点 / Provider 地址仅管理员可配置；校验 `http/https`，拒绝 file / gopher 等。
- 播放重定向 token 签名；不开放任意 URL 代理。

### 12.5 XML / 上传 / 依赖

- NFO 生成严格 XML 转义；读取仅作文本备份，不解析外部实体（防 XXE）。
- 上传图片校验 MIME / 大小（默认 20 MB）；不执行下载内容。
- 依赖锁定；定期 `pip-audit` / `npm audit`。
- 默认仅内网；公网暴露必须加 TLS / 反向代理认证。

---

## 13. 错误处理与重试

### 13.1 错误码

| code | HTTP | 可重试 | 说明 |
|---|---|---:|---|
| `VALIDATION_ERROR` | 422 | 否 | 请求参数不合法 |
| `UNAUTHORIZED` | 401 | 否 | 未登录 / 会话过期 |
| `FORBIDDEN` | 403 | 否 | 无权限 / CSRF 失败 |
| `CSRF_INVALID` | 403 | 否 | CSRF token 缺失 / 不匹配 |
| `NOT_FOUND` | 404 | 否 | 资源不存在 |
| `CONFLICT` | 409 | 否 | 唯一性 / 状态冲突 |
| `RUN_ACTIVE` | 409 | 否 | 同库已有运行 |
| `LIBRARY_BUSY` | 409 | 否 | 同库正在应用 / 运行 |
| `RUN_NOT_CANCELLABLE` | 409 | 否 | 运行已结束 |
| `CHANGESET_STATE_INVALID` | 409 | 否 | 变更单状态不允许操作 |
| `NO_CHANGES` | 409 | 否 | 计划剔除后为空 |
| `PREFLIGHT_FAILED` | 422 | 否 | 预检失败 |
| `PATH_OUTSIDE_ROOT` | 400 | 否 | 路径越界 |
| `PATH_CONFLICT` | 409 | 否 | 目标冲突且不可自动处理 |
| `ENDPOINT_UNREACHABLE` | 502 | 是 | 端点网络错误 |
| `ENDPOINT_AUTH_FAILED` | 502 | 否 | 端点认证失败 |
| `ENDPOINT_UNSUPPORTED` | 422 | 否 | 驱动不支持操作 |
| `PROVIDER_RATE_LIMITED` | 503 | 是 | Provider 限流 |
| `PROVIDER_UNAVAILABLE` | 502 | 是 | Provider 网络 / 5xx |
| `PROVIDER_AUTH_FAILED` | 502 | 否 | Provider 密钥无效 |
| `UPLOAD_VERIFY_FAILED` | 502 | 是 | 上传后验证失败 |
| `CONSISTENCY_TIMEOUT` | 504 | 是 | 云盘最终一致性超时 |
| `SECRET_KEY_MISSING` | 500 | 否 | 密钥未配置 |
| `RATE_LIMITED` | 429 | 是 | 本服务限流 |
| `INTERNAL_ERROR` | 500 | 视情况 | 未预期错误 |

### 13.2 异常层次

```python
class AppError(Exception):
    code: str
    http_status: int
    retryable: bool
    message: str
    detail: dict

class ValidationError(AppError): ...
class ConflictError(AppError): ...
class EndpointError(AppError): ...
class ProviderError(AppError): ...
class PreflightError(AppError): ...
```

- 路由层统一捕获 `AppError`，转换为错误响应。
- 未捕获异常记录堆栈，返回 `INTERNAL_ERROR` + `request_id`。
- Provider / 端点错误区分可重试；重试带退避与上限。

### 13.3 重试策略

| 场景 | 策略 |
|---|---|
| Provider 429 | `Retry-After`，最多 3 次 |
| Provider 5xx / 网络 | 指数退避 1/2/4s，最多 3 次 |
| Provider 4xx | 不重试 |
| OpenList 429 / 5xx | 指数退避 0.5/1/2s，最多 3 次 |
| OpenList 业务 code 500 | 短重试 3 次 |
| QUARK 最终一致性 | 轮询 45s，不立即重传 |
| SQLite BUSY | 50/150/400ms，最多 3 次 |

---

## 14. 日志、观测与健康

### 14.1 结构化日志

stdout JSON：

```json
{
  "ts": "2026-12-09T12:00:00.000Z",
  "level": "info",
  "event": "scan.directory",
  "request_id": "req_...",
  "run_id": "run_...",
  "library_id": "lib_...",
  "endpoint_id": "ep_...",
  "duration_ms": 42,
  "message": "listed directory",
  "path": "/TV/繁花"
}
```

- 脱敏过滤器处理 `token`、`api_key`、`password`、`cookie`、`authorization`。
- 请求日志：方法、路径、状态、耗时；不记录请求体中的密钥。
- Provider 日志：provider、operation、status、duration；不记录密钥。

### 14.2 运行日志

- 写 `run_logs`，同时 stdout。
- 级别：debug / info / warn / error。
- 单次运行日志上限（默认 5,000 条）；超出丢弃 debug/info，保留 warn/error。
- `context_json` 存结构化字段（item_id、path、provider、code）。
- 运行详情 UI 通过 DB / SSE 读取。

### 14.3 健康检查

`GET /api/health`：

- `SELECT 1` 检查 DB。
- `alembic_version` 是否为当前 head。
- worker 心跳（最近 30 秒是否有事件）。
- `needs_setup`。
- 不检查外部 Provider / OpenList（避免健康检查拖慢或泄漏凭据）。

### 14.4 审计

- `change_sets` + `change_ops` 即审计记录。
- 操作记录：源 / 目标、置信度、理由、反向操作、时间、错误。
- 运行日志保留最近 N 次（默认 100）或 30 天；可手动清理。
- 不记录明文密钥。

---

## 15. 测试策略

### 15.1 分层

| 层 | 工具 | 内容 |
|---|---|---|
| 单元 | pytest | 解析、打分、路径、指纹、空操作、状态机 |
| 契约 | pytest + respx | Provider / OpenList 响应录制 |
| 集成 | pytest-asyncio + temp dirs | 本地扫描、计划、应用、撤销 |
| API | httpx.AsyncClient | 鉴权、分页、错误码、SSE |
| E2E | Playwright（可选） | 创建库 → 运行 → 审核 → 应用 → 撤销 |
| Live smoke | 环境变量开关 | 真实 OpenList / TMDB / Bangumi |

### 15.2 必测用例

**解析**

- 电影、平铺剧集、季结构、动漫发布组黄金语料。
- 多集文件、SP、字幕标签、`4KSDR`、`杜比视界`。
- 快照测试；修复 bug 必须补用例。

**扫描对账**

- 新增 / 修改 / 删除后重跑。
- 列目录失败不误标 missing。
- OpenList 暂不可见不误标。
- 外部重命名：唯一匹配合并、多候选不合并、季集冲突不合并、整目录移动。
- 增量只处理变化；全量处理全部。
- 单条目扫描只影响子树。

**计划**

- 无变化文件不产生操作。
- 已应用后重新生成变更单为空。
- 多选剧集展开子条目；未选条目不受影响。
- 冲突后缀、覆盖备份、模板失败回退。

**应用 / 撤销**

- 条目之间按 `write_concurrency` 并发、同一条目内保序、按操作提交、条目内逆序撤销。
- 部分失败 → `partially_applied`。
- 幂等：重复应用不重复写。
- 中断恢复：`running` 操作重新预检。
- OpenList 覆盖写：备份 → 移除 → 上传 → 验证。
- QUARK 一致性轮询。

**API**

- 登录 / CSRF / 会话过期。
- 分页边界、参数校验、错误码。
- SSE 重连与 `Last-Event-ID`。
- 密钥掩码。

### 15.3 测试数据

- `tests/fixtures/`：真实 Provider 响应（脱敏）。
- `tests/golden/filenames/`：真实文件名与期望解析。
- `tests/fixtures/openlist/`：M0 响应样本。
- 临时 SQLite：`sqlite+aiosqlite:///:memory:` 或临时文件。
- 临时本地媒体目录：`tmp_path`。

### 15.4 覆盖率与门禁

- 核心模块（parser、scoring、planner、reconciler、executor）行覆盖率 ≥ 80%。
- 所有错误码至少有一次性状测试。
- 迁移测试：空库 → head；head → 空库（可选）。
- CI：ruff / mypy / pytest；前端 `vue-tsc` / vitest（独立）。

---

## 16. 性能与容量

| 场景 | 措施 |
|---|---|
| 大库扫描 | 增量默认；分页列目录；流式遍历；批量写 |
| 解析 | 纯 CPU；按需；黄金语料回归 |
| 刮削 | Provider 缓存；并发上限；熔断 |
| 计划 | 只读 DB 快照；操作批量插入 |
| 应用 | 按媒体库 `write_concurrency` 并发；每操作独立事务；端点上限封顶 |
| DB | WAL；索引；短事务；避免长事务 |
| JSON | 单字段上限（metadata 1 MB、raw 256 KB、日志 context 32 KB） |
| 列表 | 分页；默认 50；上限 200 |
| 日志 | 单次运行上限；保留策略 |
| 清理 | missing 记录 / 过期缓存 / 备份 TTL |

容量假设：

- 单库 100k 文件以内。
- SQLite 单文件数 GB；WAL 与索引可控。
- 超过 500k 文件时考虑分库 / 外部索引（不在 MVP）。

---

## 17. 部署与运维

### 17.1 Docker

多阶段构建：

```
node:22-alpine  → frontend/dist
python:3.12-slim → uv sync --frozen
最终镜像：dist → /app/static；非 root；健康检查
```

要求：

- 非 root 用户。
- `GET /api/health` 健康检查。
- 时区可配。
- volume：`/data`（SQLite、备份、密钥）、`/media`（本地媒体，按需）。
- 单容器；前端由 FastAPI 托管。

```yaml
services:
  mediaspider:
    image: mediaspider:latest
    ports:
      - "8080:8080"
    volumes:
      - ./data:/data
      - /mnt/media:/media
    environment:
      MEDIASPIDER_DATA_DIR: /data
      MEDIASPIDER_SECRET_KEY: ${MEDIASPIDER_SECRET_KEY}
    restart: unless-stopped
```

### 17.2 升级

1. 备份数据库到 `/data/backups/db/`。
2. 拉取新镜像。
3. 启动；Alembic 自动迁移。
4. 迁移失败 → 拒绝启动，旧库保留。
5. 写入 `/data/version.json`。

### 17.3 备份与恢复

- 数据库：每日 03:00；保留 7 份；升级前额外备份。
- 文件备份：默认 30 天 / 2 GB；先到先清。
- 恢复：
  - 停止容器；
  - 替换 `/data/mediaspider.db`；
  - 启动；
  - 校验 Alembic 版本。

### 17.4 运行环境

- 单进程；不要用多个 uvicorn worker（会破坏进程内任务执行器）。
- 若必须多 worker，需要把 worker 拆为独立进程并加 DB 锁；不在 MVP。
- 反向代理需支持 SSE（关闭 buffering，超时 ≥ 5 分钟）。

---

## 18. 实施顺序与验收

### 18.1 阶段

| 阶段 | 内容 | 验收 |
|---|---|---|
| **P0 骨架** | 配置、日志、DB、迁移、认证、健康检查、worker 骨架 | 容器启动；迁移成功；登录 / setup；health ok |
| **M1a 识别引擎** | 本地端点、扫描（全量 / 增量 / 单条目）、解析、TMDB / Bangumi 刮削、运行 / 日志、CLI | 对真实目录产出正确的电影 / 剧集条目与匹配；CLI 可运行；增量只处理变化；删除标记 missing |
| **M1b 计划引擎** | 命名模板、目标态、变更单、多选 / 单条目、空操作剔除、预检 | 选中单部 / 多部生成计划；无变化文件不进入变更单 |
| **M2 应用与撤销** | 本地执行、备份、幂等、中断恢复、撤销、审计 | 本地库完成「识别 → 计划 → 审核 → 应用 → 撤销」 |
| **M3 OpenList** | 端点适配、能力探测、上传编码、一致性、覆盖写 | 真实 OpenList 完成同等流程 |
| **M4 元数据与 STRM** | NFO / 海报 / STRM / Emby 刷新 | Emby 识别并播放 STRM，元数据正确 |
| **M5 门控** | 打分阈值、自动应用、例外队列 | 稳定库可一键自动整理 |
| **M6 自动化** | 定时 / 轮询监控、失败重试、Webhook 通知 | 配置 interval/cron 后新文件自动识别并在 auto 库整理；失败运行/变更单可重试；Webhook 收到终态事件 |

### 18.2 首个垂直切片

目标：**本地库 → 扫描 / 解析 / 刮削 → DB → CLI / API 查询**。

文件顺序：

1. `pyproject.toml`、`app/core/config.py`、`logging.py`、`errors.py`、`ids.py`、`paths.py`。
2. `db/base.py`、`session.py`、`models.py`、Alembic 初始迁移。
3. `domain/enums.py`、`values.py`、`scoring.py`。
4. `adapters/base.py`、`local.py`。
5. `pipeline/scanner.py`、`reconciler.py`。
6. `pipeline/parser.py` + 黄金语料。
7. `providers/base.py`、`tmdb.py`、`bangumi.py`、`cache.py`。
8. `pipeline/scraper.py`。
9. `services/run_service.py`、`workers/runner.py`。
10. `cli.py`（`mediaspider run --library ... --scan-mode ...`）。
11. `api/runs.py`、`api/items.py`、`api/health.py`。
12. 测试：单元、契约、集成、API。

验收：

- CLI 可运行识别并输出统计。
- 放入 3 个命名混乱的电影 + 1 部多集剧集。
- 运行增量识别：电影 3 条、剧集 1 张卡片 + 单集；未变化条目跳过。
- 运行全量识别：全部重新处理，缓存命中。
- 单条目扫描只影响该剧。
- API 可查询运行、条目、候选、文件。
- 无 Provider 密钥时给出明确错误；不崩溃。

### 18.3 开发规则

- 先写失败测试，再实现（TDD）。
- 每次只交付一个可运行切片。
- 新增解析规则必须补黄金语料。
- 新增 API 必须补 httpx 集成测试与 OpenAPI 快照。
- 任何写操作必须有 inverse 与撤销测试。

---

## 19. 后端决策记录

| 编号 | 决策 | 理由 |
|---|---|---|
| BADR-001 | 单进程 asyncio + 进程内 worker + SQLite | 单用户单机；避免 Redis / Celery；执行器接口隔离，未来可拆 |
| BADR-002 | 前缀 ULID 主键 | 时间有序、可读、避免自增 ID 暴露 |
| BADR-003 | 逻辑路径相对媒体库根路径 | 与端点 / 挂载解耦；路径可移植；便于 STRM 与镜像 |
| BADR-004 | SQLAlchemy async + aiosqlite | 与 FastAPI 异步一致；单写者下简单可靠 |
| BADR-005 | `change_sets` 不绑定 `run_id` | 计划按当前条目快照生成；支持多次识别后统一计划 |
| BADR-006 | 新增 `provider_cache` 表 | 搜索 / 详情 / 季缓存有独立 TTL 与失效策略 |
| BADR-007 | MVP 全局单运行 | 识别运行仍全局单运行；写操作由媒体库 `write_concurrency` 限流，避免 SQLite 与端点过载 |
| BADR-008 | `missing` 软删除 | 保留审计 / 撤销链路；避免误删记录 |
| BADR-009 | 每个操作独立提交并写 inverse | 进程崩溃后可恢复 / 撤销；减少长事务 |
| BADR-010 | 外部重命名按内容键一对一合并 | 避免重复条目与重复刮削；有歧义不合并 |
| BADR-011 | 服务端 session + CSRF | 单用户内网；可撤销会话；不引入 JWT 复杂度 |
| BADR-012 | 单条目扫描复用 run + `scope_item_id` | 统一进度 / 日志 / SSE；范围隔离简单 |
| BADR-013 | 写并发由媒体库 `write_concurrency` 控制 | 取代全局串行应用；同一条目保序，实际并发受端点上限封顶 |

---

## 20. 开放问题与风险

| 问题 | 影响 | 处理 |
|---|---|---|
| STRM 播放地址策略 | Emby 播放失败 / 过期 | M0 验证；优先服务端固定重定向 |
| Emby 监控的是 STRM 镜像还是源目录 | 元数据落点 | `metadata_target` 默认 `both`；按实际收敛 |
| 动漫季 / 绝对集数映射 | 集数错位 | 真实样本 + 手动纠正 + override |
| Bangumi 限流 | 批量刮削中断 | 1 req/s、缓存、退避、Token |
| QUARK 最终一致性 | 上传 / 移动误判 | `get` + `list` 轮询 45s；不立即重传 |
| OpenList 驱动能力差异 | 重命名 / 上传失败 | 能力探测；不支持时明确失败 |
| 全量扫描耗时 | 大库慢 / 限流 | 默认增量；缓存；并发上限；进度提示 |
| 大文件哈希成本 | 扫描慢 | 默认 `hash_mode=off`；按需开启 |
| SQLite 并发写 | API 阻塞 | WAL + busy_timeout + 短事务 + 单运行 |
| 外部重命名误合并 | 条目污染 | 内容键 + 一对一 + 季集兼容；歧义不合并 |
| 备份增长 | 磁盘占满 | TTL + 容量上限 + 清理提示 |
| 误操作 / 半写 | 数据损坏 | 预检 + 备份 + 原子本地写 + 幂等 |

**需要拍板 / 后续补充：**

1. STRM 用 OpenList 直链还是固定重定向？→ M0 实验后定。
2. Emby 指向源目录还是 STRM 镜像？→ 决定 `metadata_target` 默认值。
3. 动漫 SP / 绝对集数映射规则 → 真实库样本后定。
4. 是否需要 `force_rescrape`（全量扫描强制绕过 Provider 缓存）→ 独立选项，不混入扫描模式。
5. `hash_mode` 默认是否保持 `off` → 大库性能与重命名合并准确率的权衡。

---

## 附录 A：关键 JSON Schema

### A.1 `scan_options_json`

```json
{
  "default_scan_mode": "incremental",
  "min_size_mb": 50,
  "max_depth": 12,
  "ignore_patterns": ["Sample", "Trailers", "Featurettes", "@eaDir"],
  "follow_symlinks": false,
  "hash_mode": "off",
  "video_exts": ["mkv", "mp4", "avi", "ts", "m2ts", "mov", "wmv", "webm", "flv", "iso"],
  "companion_exts": ["nfo", "srt", "ass", "jpg", "jpeg", "png"]
}
```

### A.2 `strm_options_json`

```json
{
  "metadata_target": "both",
  "mirror": { "endpoint_id": "ep_01J...", "root_path": "/Mirror/TV" },
  "strm_targets": [{ "endpoint_id": "ep_01J...", "root_path": "/STRM/TV" }],
  "url_strategy": "resolver",
  "content_template": "{{ playback_url }}\n"
}
```

### A.3 `inverse_json`

```json
{
  "kind": "restore_backup",
  "backup_id": "bak_01J...",
  "target": { "endpoint_id": "ep_01J...", "root_path": "/TV" },
  "path": "/繁花/Season 01/tvshow.nfo"
}
```

支持的反向操作：

- `rmdir`
- `move`
- `restore_backup`
- `delete`

### A.4 `stats_json`（运行）

```json
{
  "scanned": 1284,
  "processed": 15,
  "skipped": 1269,
  "missing": 2,
  "merged": 4,
  "parsed": 15,
  "matched": 14,
  "needs_review": 3,
  "rejected": 1
}
```

### A.5 `stats_json`（变更单）

```json
{
  "selected": 9,
  "items": 3,
  "ops": 9,
  "skipped_noop": 24,
  "auto": 0,
  "review": 9
}
```

- `selected` 是当前 pending 操作数。
- `auto` / `review` 是创建时的分类快照：按 `payload_json.gate` 统计，操作被应用 / 失败后仍保留 gate 并继续计数。
- `suspect` 计入 `review`，具体值见每个操作的 `gate` 字段。

### A.6 `write_concurrency`（媒体库）

整数，默认 `4`，范围 `1–16`。单库的实际并发 = `min(write_concurrency, endpoint.concurrency_limit)`；同一端点的所有媒体库再共享端点级写信号量，端点总在途写操作 ≤ `endpoint.concurrency_limit`；同一条目内的操作顺序不变。

---

## 附录 B：状态转换表

### B.1 媒体条目

| 当前 | 事件 | 下一状态 |
|---|---|---|
| `discovered` | 解析成功 | `parsed` |
| `parsed` | 匹配成功 | `matched` |
| `parsed` / `matched` | 多候选 / 低置信度 | `needs_review` |
| `parsed` | 无法识别 | `rejected` |
| `matched` | 生成计划 | `planned` |
| `planned` | 应用完成 | `applied` |
| `planned` / `applied` | 失败 | `failed` |
| 任意 | 用户忽略 | `ignored` |
| 任意 | 扫描确认删除 | `missing` |
| `missing` | 文件回归 | 重新识别（按结果） |

### B.2 运行

| 当前 | 事件 | 下一状态 |
|---|---|---|
| `queued` | worker 抢占 | `running` |
| `running` | 全部阶段完成 | `completed` |
| `running` | 未处理异常 | `failed` |
| `queued` / `running` | 用户取消 | `cancelled` |
| `running` | 进程重启 | `interrupted` |

### B.3 变更单

| 当前 | 事件 | 下一状态 |
|---|---|---|
| `planned` | 开始应用 | `applying` |
| `applying` | 全部成功 | `applied` |
| `applying` | 部分失败 | `partially_applied` |
| `applying` | 全部失败 | `failed` |
| `partially_applied` | 继续应用 | `applying` |
| `applied` / `partially_applied` | 撤销 | `undone` / `partially_applied` |

---

## 附录 C：实施检查清单

### 后端骨架

- [ ] 配置读取与校验
- [ ] 结构化日志 + 脱敏
- [ ] SQLite PRAGMA + session
- [ ] Alembic 初始迁移
- [ ] 管理员初始化 / 登录 / CSRF
- [ ] 健康检查
- [ ] worker 骨架 + 重启恢复

### 扫描

- [ ] 本地端点列目录 / stat
- [ ] 文件过滤与指纹
- [ ] 全量 / 增量 / 单条目
- [ ] 删除对账 + 保护规则
- [ ] 外部重命名合并
- [ ] 条目聚合

### 解析

- [ ] 布局识别
- [ ] 电影 / 平铺 / 季结构 / 动漫
- [ ] 黄金语料快照
- [ ] 多集 / SP / 字幕标签

### 刮削

- [ ] TMDB 客户端
- [ ] Bangumi 客户端
- [ ] Provider 缓存
- [ ] 打分与硬规则
- [ ] 剧集单元分发
- [ ] override

### 计划 / 应用

- [ ] 命名模板 Sandbox
- [ ] 目标态与操作生成
- [ ] 空操作剔除
- [ ] 预检
- [ ] 本地应用 / 备份 / 幂等
- [ ] 撤销 / 审计
- [ ] OpenList 覆盖写与一致性
- [ ] NFO / 海报 / STRM
- [ ] Emby 刷新

### 质量

- [ ] 单元测试 ≥ 80%
- [ ] Provider / 适配器契约测试
- [ ] API 集成测试
- [ ] 迁移测试
- [ ] 无密钥错误路径
- [ ] 日志脱敏测试

---

## 附录 D：术语

| 术语 | 含义 |
|---|---|
| 识别运行 | 扫描 + 解析 + 刮削，只读 |
| 变更单 | 一组待执行 / 已执行操作 |
| 变更操作 | 单个原子文件操作，含反向操作 |
| 刮削单元 | 电影单片或整部剧集 |
| 单条目扫描 | 范围限定在一个电影 / 剧集子树的识别运行 |
| 增量扫描 | 只处理新增 / 修改 / 重命名合并的条目 |
| 全量扫描 | 重新解析全部条目，重新评估刮削 |
| 内容键 | size + mtime（+ hash），不含路径，用于重命名合并 |
| 逻辑路径 | 相对媒体库根路径的 POSIX 路径 |
| 空操作 | 目标态与当前态一致的操作，计划时剔除 |
| `missing` | 扫描确认文件消失的软删除状态 |

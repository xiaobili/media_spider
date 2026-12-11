# MediaSpider Backend（P0 + M1a + M1b + M2 + M3 + M4 + M5 + M6）

OpenList / 本地媒体库的识别后端：扫描 → 解析 → 刮削 → SQLite → API / SSE / CLI。
设计与契约以 `../docs/backend-design.md` 为准。

当前实现范围：

- **P0**：配置、JSON 日志、SQLite + Alembic、认证 / 会话 / CSRF、健康检查、任务执行器骨架。
- **M1a**：本地端点扫描（增量 / 全量 / 单条目）、文件名解析（电影 / 剧集 / 动漫）、
  TMDB / Bangumi 刮削、候选打分、运行日志 / SSE、Runs / Items / Match API、CLI。
- **M1b**：Jinja2 命名模板与模板设置、目标态计算、变更单（`change_sets` / `change_ops`）、
  单部 / 多部选择、空操作剔除、冲突后缀、计划时预检、Changesets API 与 `mediaspider plan`。
- **M2**：本地变更单应用 / 撤销、逐操作 CAS 与幂等、条目间写并发、部分失败、
  启动恢复、覆盖写备份、Apply/Undo API 与 CLI。
- **M3**：OpenList 端点适配（token / 用户名密码登录）、能力探测、分页读写、
  `File-Path` 上传编码探测与缓存、QUARK get+list 一致性轮询、覆盖写、备份恢复。
- **M4**：NFO / 海报 / STRM 生成与多端点写入；`resolver` 策略签发 Fernet
  播放 token（配置 `MEDIASPIDER_PUBLIC_BASE_URL` 后写入绝对
  `GET /api/stream/{token}`，302 到当前播放地址；`direct` 在应用时解析）；
  应用完成后按库映射定向或全库刷新 Emby（API Key 加密存储，失败只告警）。
- **M5**：置信度门控。`apply_policy=auto` 的库在创建变更单时立即应用
  `confidence >= auto_threshold` 且未命中硬规则的操作；其余 `review`/`suspect`
  操作留在同一变更单构成可编辑、可再次应用的例外队列。`stats.auto/review`
  为分类快照，操作带 `gate` 字段。
- **M6**：每库 interval / cron 调度（APScheduler，默认关闭）；计划触发的增量
  识别在 auto 库链式计划+应用；失败运行 / 变更单可显式重试；终态事件通过
  Webhook 通知（`PUT /api/settings/notifications`，5 秒超时，失败只告警）。

## 快速开始

要求 Python 3.12 + [uv](https://docs.astral.sh/uv/)。

```bash
cd backend
uv sync --dev

export MEDIASPIDER_DATA_DIR="$PWD/data"
uv run uvicorn app.main:app --host 0.0.0.0 --port 8080
```

首次启动后：

- `GET /api/health` 返回 `needs_setup=true`；
- 通过 `POST /api/auth/setup` 创建管理员，或设置 `MEDIASPIDER_ADMIN_PASSWORD` 让启动时自动创建。

OpenAPI：`http://127.0.0.1:8080/docs`。

## 前端（Vue 3 + Vite）

```bash
cd frontend
npm install
npm run dev        # http://127.0.0.1:5173，/api 代理到 :8080
npm run build      # 产物在 frontend/dist
```

生产环境由 FastAPI 直接托管 `MEDIASPIDER_STATIC_DIR`（默认 `/app/static`）下的
`index.html` 与 `assets/`；非 `/api/*` 的前端路由回退到 `index.html`。
Docker 镜像会在多阶段构建中生成并复制 `frontend/dist`。


## CLI 流程（本地库）

```bash
export MEDIASPIDER_DATA_DIR="$PWD/data"
export MEDIASPIDER_SECRET_KEY="请替换为随机密钥"

uv run mediaspider endpoint-add --name local --base-url /media --kind local
# OpenList：
# uv run mediaspider endpoint-add --name openlist --base-url http://192.168.1.8:5244 \
#   --kind openlist --token "$OPENLIST_TOKEN" --consistency-timeout 45
uv run mediaspider library-add --name TV --endpoint ep_xxx --root-path /TV --media-type tv
# 自动模式（M5）：
# uv run mediaspider library-add --name Movies --endpoint ep_xxx --root-path /Movies \
#   --media-type movie --apply-policy auto --auto-threshold 90 --review-threshold 60
# 定时调度（M6，服务启动后生效）：
# uv run mediaspider library-add --name Movies --endpoint ep_xxx --root-path /Movies \
#   --media-type movie --apply-policy auto --schedule-enabled \
#   --schedule-mode interval --interval-minutes 60
uv run mediaspider provider-set --provider tmdb --api-key "$TMDB_API_KEY"
uv run mediaspider run --library lib_xxx --scan-mode incremental
uv run mediaspider run --library lib_xxx --scan-mode full
uv run mediaspider plan --library lib_xxx
uv run mediaspider plan --library lib_xxx --items item_aaa,item_bbb
uv run mediaspider apply --changeset cs_xxx
uv run mediaspider undo --changeset cs_xxx
```

`run` 会输出最终状态与统计 JSON；无 Provider 密钥时不会崩溃，条目会进入 `needs_review`。
`plan` 按当前条目快照生成变更单并输出操作列表摘要；全部已是目标态时返回 `NO_CHANGES`。
`plan` 在 `apply_policy=auto` 的库会立即应用高分操作并输出终态与
`auto_apply=started|skipped_busy|none`；低分操作保留在变更单中。
`apply` / `undo` 执行并轮询到终态；部分失败时分别返回 `partially_applied`。

单条目扫描可通过 API：`POST /api/items/{id}/scan`。
条目便利操作：`POST /api/items/{id}/ignore|restore|rescrape|apply|undo|rename`，
条目历史：`GET /api/items/{id}/history`；重命名与单条目应用 / 撤销仍写入变更单审计。
计划 / 应用 / 撤销 API：`POST /api/changesets`、`POST /api/changesets/{id}/apply`、
`POST /api/changesets/{id}/undo`；模板设置：`GET /api/settings`、`PUT /api/settings/templates`；
Provider 设置：`PUT /api/settings/providers`；
Emby 设置：`PUT /api/settings/emby`（API Key 加密，空串不修改、null 清除）；
Emby / 通知测试：`POST /api/settings/emby/test`、`POST /api/settings/notifications/test`；
Webhook 设置：`PUT /api/settings/notifications`；
失败重试：`POST /api/runs/{id}/retry`、`POST /api/changesets/{id}/retry`；
STRM 播放重定向：`GET /api/stream/{token}`（签名过期返回 410）。

## 测试与静态检查

```bash
cd backend
uv run ruff check .
uv run mypy app
uv run pytest
```

测试覆盖：

- 解析黄金语料：`tests/golden/filenames/*.yml`；
- Provider / OpenList 契约（respx）：`tests/contracts/`；
- 真实 OpenList smoke：`tests/live/`（需 `MEDIASPIDER_LIVE_OPENLIST_URL/TOKEN`）；
- 扫描 / 对账 / 落库 / Runner / 计划 / 执行 / 撤销 / OpenList 流程 / CLI / M1a–M6 验收：`tests/integration/`；
- API 与 OpenAPI 快照：`tests/api/`、`tests/contracts/openapi.json`。

新增解析规则必须补黄金语料；新增 API 必须更新 OpenAPI 快照。

## Docker

```bash
docker compose up --build
```

Docker 构建上下文为仓库根目录；镜像先用 `node:22-alpine` 构建
`frontend/dist`，再把它复制到运行阶段的 `/app/static`。
默认挂载 `./data:/data` 与 `/mnt/media:/media`，见根目录 `docker-compose.yml`。
容器内以非 root 用户运行，健康检查调用 `/api/health`。

挂载媒体目录的写入权限由 `PUID` / `PGID` 控制（默认 `1000` / `1000`），需与宿主机
媒体所有者一致：

```bash
id -u   # 例如 1000
id -g   # 例如 1000
PUID=1000 PGID=1000 docker compose up -d
```

入口脚本会在启动时把容器内 `app` 用户映射为这组 uid/gid，再降权运行；`/data`
会被自动 chown，`/media` 的属主保持宿主机原样。媒体目录若通过共享组授权，可在
compose 中用 `group_add` 把容器用户加入该组。

## 主要环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `MEDIASPIDER_DATA_DIR` | `/data` | SQLite、备份、密钥、日志 |
| `MEDIASPIDER_SECRET_KEY` | — | 未设置时生成 `/data/secret.key`（0600） |
| `MEDIASPIDER_ADMIN_USER` | `admin` | 首次启动管理员 |
| `MEDIASPIDER_ADMIN_PASSWORD` | — | 设置后启动时自动创建管理员 |
| `MEDIASPIDER_SESSION_DAYS` | `7` | 会话绝对有效期 |
| `MEDIASPIDER_MAX_CONCURRENT_RUNS` | `1` | MVP 全局串行 |
| `MEDIASPIDER_PROVIDER_CONCURRENCY` | `4` | Provider 并发上限（当前按 Provider 预设限流） |
| `MEDIASPIDER_LOG_LEVEL` | `INFO` | `DEBUG/INFO/WARN/ERROR` |
| `MEDIASPIDER_TZ` | `Asia/Shanghai` | 展示时区 |
| `MEDIASPIDER_PUBLIC_BASE_URL` | — | 对外访问地址（如 `https://media.example`）；配置后 STRM 写入绝对 `/api/stream/{token}` URL |
| `MEDIASPIDER_SCHEDULER_ENABLED` | `true` | 是否启动每库 interval / cron 调度器 |

## 目录

```
app/
  api/          FastAPI 路由、DTO、SSE
  core/         配置、日志、错误、加密、路径、ID
  db/           SQLAlchemy 模型、会话、Alembic
  domain/       枚举、值对象、打分
  domain/       枚举、值对象、打分、命名模板
  pipeline/     scanner / reconciler / parser / scraper / planner / executor
  providers/    TMDB / Bangumi / 缓存 / 限流
  services/     认证、端点、媒体库、运行、扫描、命名模板、变更单、备份
  workers/      Runner、ApplyManager 与 SSE 事件总线
tests/          unit / api / contracts / integration / golden
```

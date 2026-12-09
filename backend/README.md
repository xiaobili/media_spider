# MediaSpider Backend（P0 + M1a + M1b）

OpenList / 本地媒体库的识别后端：扫描 → 解析 → 刮削 → SQLite → API / SSE / CLI。
设计与契约以 `../docs/backend-design.md` 为准。

当前实现范围：

- **P0**：配置、JSON 日志、SQLite + Alembic、认证 / 会话 / CSRF、健康检查、任务执行器骨架。
- **M1a**：本地端点扫描（增量 / 全量 / 单条目）、文件名解析（电影 / 剧集 / 动漫）、
  TMDB / Bangumi 刮削、候选打分、运行日志 / SSE、Runs / Items / Match API、CLI。
- **M1b**：Jinja2 命名模板与模板设置、目标态计算、变更单（`change_sets` / `change_ops`）、
  单部 / 多部选择、空操作剔除、冲突后缀、计划时预检、Changesets API 与 `mediaspider plan`。
- **未实现**：OpenList 端点（M3）、变更单应用 / 撤销（M2）、NFO / 海报 / STRM / Emby（M4）、
  自动应用阈值（M5）、定时任务（M6）。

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

## CLI 流程（本地库）

```bash
export MEDIASPIDER_DATA_DIR="$PWD/data"
export MEDIASPIDER_SECRET_KEY="请替换为随机密钥"

uv run mediaspider endpoint-add --name local --base-url /media --kind local
uv run mediaspider library-add --name TV --endpoint ep_xxx --root-path /TV --media-type tv
uv run mediaspider provider-set --provider tmdb --api-key "$TMDB_API_KEY"
uv run mediaspider run --library lib_xxx --scan-mode incremental
uv run mediaspider run --library lib_xxx --scan-mode full
uv run mediaspider plan --library lib_xxx
uv run mediaspider plan --library lib_xxx --items item_aaa,item_bbb
```

`run` 会输出最终状态与统计 JSON；无 Provider 密钥时不会崩溃，条目会进入 `needs_review`。
`plan` 按当前条目快照生成变更单并输出操作列表摘要；全部已是目标态时返回 `NO_CHANGES`。

单条目扫描可通过 API：`POST /api/items/{id}/scan`。
计划 API：`POST /api/changesets`、`GET /api/changesets`；模板设置：`GET /api/settings`、
`PUT /api/settings/templates`。

## 测试与静态检查

```bash
cd backend
uv run ruff check .
uv run mypy app
uv run pytest
```

测试覆盖：

- 解析黄金语料：`tests/golden/filenames/*.yml`；
- Provider 契约（respx 录制响应）：`tests/contracts/`；
- 扫描 / 对账 / 落库 / Runner / 计划 / CLI / M1a / M1b 验收：`tests/integration/`；
- API 与 OpenAPI 快照：`tests/api/`、`tests/contracts/openapi.json`。

新增解析规则必须补黄金语料；新增 API 必须更新 OpenAPI 快照。

## Docker

```bash
docker compose up --build
```

默认挂载 `./data:/data` 与 `/mnt/media:/media`，见根目录 `docker-compose.yml`。
容器内以非 root 用户运行，健康检查调用 `/api/health`。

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

## 目录

```
app/
  api/          FastAPI 路由、DTO、SSE
  core/         配置、日志、错误、加密、路径、ID
  db/           SQLAlchemy 模型、会话、Alembic
  domain/       枚举、值对象、打分
  domain/       枚举、值对象、打分、命名模板
  pipeline/     scanner / reconciler / parser / scraper / planner
  providers/    TMDB / Bangumi / 缓存 / 限流
  services/     认证、端点、媒体库、运行、扫描、命名模板、变更单
  workers/      Runner 与 SSE 事件总线
tests/          unit / api / contracts / integration / golden
```

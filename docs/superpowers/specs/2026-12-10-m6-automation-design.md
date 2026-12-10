# M6 自动化设计

日期：2026-12-10
状态：待批准
上位文档：`docs/design.md` §2.2 / §8.2 / §13、`docs/backend-design.md` §11.4 / §18

## 1. 意图

M6 把 M5 的“手动生成变更单并自动应用”扩展为闭环自动化：每个媒体库可配置 cron 或 interval 计划，调度器按计划触发增量识别；`apply_policy=auto` 的库在识别成功后自动生成并应用变更单。失败运行与失败变更单可显式重试，终态事件通过 Webhook 通知。

成功标准：本地库配置 1 分钟间隔后，新文件在下一轮被识别、自动整理；失败运行/变更单有查询与重试入口；Webhook 能收到终态事件且发送失败不影响业务。

## 2. 目标与非目标

**目标**

- `libraries.schedule_json` + Alembic 迁移，随 Library DTO / PATCH 暴露。
- APScheduler `AsyncIOScheduler` 在应用生命周期内运行；启动时按库重建任务，库变更时同步。
- 计划任务：创建增量运行 → 等待终态 → auto 库在成功后生成变更单并应用 auto 子集。
- 失败重试：`POST /api/runs/{id}/retry`、`POST /api/changesets/{id}/retry`；失败列表复用现有 `status` 查询。
- 通知：全局 Webhook（settings 表），终态事件 best-effort 发送，失败只记日志。
- API、CLI（可选的 schedule/retry 辅助）、验收测试与文档。

**非目标**

- 不使用 inotify / 文件系统 watcher；轮询即 interval 调度（网络挂载更可靠）。
- 不引入 Celery / Redis / 外部队列。
- 不做持久化失败队列与自动退避；重试由用户/调度下一次触发。
- 不做邮件、IM 多通道通知；仅 Webhook。
- 不改 M5 门控规则。

**反目标**

- 调度器不得绕过现有单运行/单库互斥约束。
- Webhook 失败不得改变运行或变更单状态。
- 重试不得自动重放已成功的操作或产生重复写入。

## 3. 约束

- 单进程 asyncio；APScheduler 使用 MemoryJobStore，任务在启动时从 DB 重建。
- 全局同时最多 1 个识别运行（`max_concurrent_runs`）；同一库运行与应用互斥。
- 迁移：现有 `0001_initial` 用 `Base.metadata.create_all`，新迁移必须检查列是否存在，兼容新建/既有 DB。
- 新配置字段/API 字段遵循 §7.11：新增 DTO 字段必须可选，OpenAPI 快照同步。
- Webhook URL 由管理员配置，视为可信；不发送凭据或 Provider 原始数据。

## 4. 候选方案

**调度执行**

| 方案 | 行为 | 取舍 |
|---|---|---|
| A. 调度任务编排整个链路（已选） | APScheduler job：创建运行 → 轮询终态 → auto 链式计划+应用 | 无新增 run 字段；job 长驻，但 `max_instances=1`/`coalesce` 足够单机场景 |
| B. Runner 终态回调链式 | 调度只建 run；Runner 完成后回调 | 更短 job，但需要 `runs.trigger` 与回调接线，改动更大 |
| C. 外部 cron 调 API | 不内置调度器 | 不满足每库配置与 UI 需求 |

选 A：改动面最小，复用现有 Runner/ApplyManager；重启丢失的中间链路由下一轮调度自然恢复。

**失败重试**

选“查询 + 显式重试接口”：运行重试创建新 run；变更单把 failed 操作重置为 pending 后应用。拒绝持久失败队列（YAGNI）与仅运行重试（不满足“失败可重试”）。

**通知**

选“settings 表全局 Webhook + best-effort”：拒绝通知历史表与多通道（非目标）。

## 5. 详细设计

### 5.1 调度配置

`libraries.schedule_json`：

```json
{
  "enabled": false,
  "mode": "interval",
  "interval_minutes": 60,
  "cron": null
}
```

- `mode`：`interval` | `cron`；默认 `interval`。
- `interval_minutes`：1..10080（7 天）。
- `cron`：5 段 crontab（分 时 日 月 周），`mode=cron` 时必填且可解析。
- 默认 `enabled=false`；禁用库不注册任务。
- DTO：`LibraryScheduleDTO`；`LibraryDTO.schedule`、`LibraryCreateDTO.schedule`、`LibraryUpdateDTO.schedule`（可选，缺省不改）。
- 迁移 `0002_library_schedule`：`schedule_json` JSON、默认 `{}`；upgrade/downgrade 用 inspector 判重，兼容 0001 已建列的数据库。
- 校验集中在 Pydantic；APScheduler trigger 构建失败视为配置错误，记录 warning 并跳过该库。

### 5.2 调度器

新增 `app/workers/scheduler.py`：

- `SchedulerService(database, runner, apply_manager, settings, event_bus=None)`。
- 使用 APScheduler 3.x `AsyncIOScheduler(timezone=settings.tz)`，MemoryJobStore。
- `start()`：启动调度器，读取所有 `enabled=true` 且库 `enabled=true` 的记录，注册 job id `library:<id>`。
- `sync_library(library)`：启用且库启用 → `add_job`/`replace_existing`；否则 `remove_job`。
- `remove_library(library_id)`。
- `stop()`：`scheduler.shutdown(wait=False)`。
- 配置项：`MEDIASPIDER_SCHEDULER_ENABLED`（默认 `true`）；关闭时不启动调度器，直接运行 API 仍可用。
- 库创建/更新/删除的 API 路由在提交后调用 `sync_library`；CLI 不启动调度器，配置在下次启动生效。
- job 参数：`max_instances=1`、`coalesce=True`、`misfire_grace_time=60`。

**Job 链路** `automation_service.run_library_once(library_id)`：

1. 读取库；若库禁用则返回。
2. `run_service.create_run(scan_mode="incremental", max_concurrent_runs=...)`；`LIBRARY_BUSY`/`RUN_ACTIVE` 只记日志（下一轮再试），不创建失败记录。
3. `runner.wake()`。
4. 轮询运行状态直到终态（间隔 1s；无硬超时，跟随执行时长）。
5. 终态 `completed` 且本次 `stats.processed > 0` 且 `library.apply_policy == "auto"`：
   - 若该库已有开放变更单（`planned` / `applying` / `partially_applied`），跳过本轮自动链并记日志；避免每个周期重复生成同一批 review 操作/重复通知。
   - `create_changeset(public_base_url=settings.public_base_url)`；
   - 取 `gate=auto` 的 pending op；存在则 `begin_apply` + `apply_manager.start_apply`，并轮询变更单到终态；
   - `NO_CHANGES` / `LIBRARY_BUSY` / `PreflightError` / 其他 `AppError` 只记日志，视为本轮无自动动作。
6. 终态失败/取消不链式；`processed == 0` 不链式。运行失败本身可重试。
7. 手动 `run-retry` 创建的新运行不会进入自动链（M6 仅调度触发链式）；用户可照常手动 plan/apply。

调度 job 与手动运行共享现有互斥；调度器不额外持有库锁。意外异常（非 `AppError`）记录 exception 日志后结束本轮，不改变任何运行/变更单状态。

### 5.3 失败重试

**运行重试** `POST /api/runs/{run_id}/retry`：

- 允许状态：`failed`、`cancelled`、`interrupted`；否则 409 `RUN_STATE_INVALID`。
- 复用原库、`scan_mode`、`scope_item_id` 创建新 run（`create_run` 的互斥检查仍生效）。
- 返回 202 `RunAcceptedDTO`，并 `runner.wake()`。
- 失败列表：`GET /api/runs?status=failed`（现有查询）。

**变更单重试** `POST /api/changesets/{id}/retry`：

- 允许状态：`failed`、`partially_applied`；且存在 `status=failed` **且 `enabled` 不为 false** 的操作，否则 409。
- 失败操作重置：`status=pending`、`error=None`，保留 `payload.gate` 与 `enabled`；跳过 `enabled=false` 的操作。
- 变更单状态置回 `planned`，重算 stats；随后 `begin_apply(op_ids=重置的 id)` + `apply_manager.start_apply`，返回 202 `ChangeSetAckDTO`。
- 重试只应用被重置的失败操作，不触碰 pending review 队列；若仍有 review 操作，最终状态仍可能是 `partially_applied`，这是预期结果。
- 不重新运行 Planner/门控；执行器沿用逐操作重新校验（源指纹、目标冲突等）。
- 重置列表为空时绝不调用 `begin_apply`（空 `op_ids` 会被解释为全部 pending），直接 409。
- 失败列表：`GET /api/changesets?status=failed` / `partially_applied`（现有查询）。

### 5.4 Webhook 通知

- settings 键 `notifications`：`{"webhook_url": "https://...", "enabled": true}`。
- API：`PUT /api/settings/notifications`，body `{"webhook_url": str | null, "enabled": bool | null}`：
  - `webhook_url` 空字符串/null 清除；`enabled` 省略保持不变，显式 null 也保持不变（只接受 bool）。
  - 响应 `NotificationSettingsDTO {webhook_url, enabled, configured}`；`configured = bool(webhook_url and enabled)`。
  - GET `/api/settings` 增加 `notifications` 字段（可选 DTO，始终返回）。
- 事件：
  - `run.completed` / `run.failed`
  - `changeset.applied` / `changeset.partially_applied` / `changeset.failed` / `changeset.undone`
- 事件映射：按终态状态发送；`cancelled` / `interrupted` 运行不发事件；部分撤销最终状态为 `partially_applied`，发送 `changeset.partially_applied`（不伪造 `changeset.undone`）。
- 载荷：`{event, occurred_at, library_id, run_id|changeset_id, status, stats}`；不含路径、凭据或 Provider 数据。
- 发送：`httpx.POST`，5 秒超时；非 2xx/网络错误只记 warning；不重试、不持久化、不阻塞状态提交（在终态写库后触发，await 发送但异常吞掉）。
- 触发点：Runner 的完成/失败路径写库后调用 `notification_service.notify`；ApplyManager 在终态写库后调用。服务函数自行读取配置并打开会话。
- URL 校验：`http(s)`；默认关闭（无 URL 或 `enabled=false` 时不发送）。

### 5.5 生命周期与配置

- `app/main.py` lifespan：迁移与恢复后创建 SchedulerService，`runner.start()` 后 `scheduler.start()`；关闭时先 `scheduler.stop()`，再 `runner.stop()`、`apply_manager.stop()`。
- app.state.scheduler 供库路由同步；测试可传 `scheduler_enabled=false` 或替换 fake。
- 新依赖 `apscheduler>=3.10,<4`，更新 `uv.lock`。
- 新环境变量 `MEDIASPIDER_SCHEDULER_ENABLED`（默认 true）。

### 5.6 CLI

- `library-add` 增加 `--schedule-mode interval|cron`、`--interval-minutes`、`--cron`、`--schedule-enabled`，复用 DTO 校验。
- M6 不新增 `run-retry` / `changeset-retry` CLI 命令：重试是服务器运行时的显式 API 操作，避免 CLI 再启动一个 Runner/ApplyManager 与服务器争抢全局运行/库锁。需要时用 `curl`/前端调用 API。
- 调度器不在 CLI 进程启动；配置持久化，服务启动后生效。

## 6. 测试与验收

- 迁移：新建 DB 与“0001 后已有列”的兼容升级；列存在。
- DTO/API：schedule 创建/PATCH/校验；notifications PUT/GET/清除；CSRF。
- Scheduler：trigger 构建（interval/cron/非法 cron）；sync 注册/移除；`run_library_once` 在 auto 库完成“识别→变更单→应用”，在 review_all 库只识别；库忙跳过。
- Retry：运行重试创建新 run；非法状态 409；变更单重试重置 failed→pending 并应用；无失败操作 409。
- Webhook：respx 断言事件/载荷；500/超时不影响运行与变更单；未配置不发请求。
- 验收：新文件 → 调度触发 → 自动整理；失败运行重试成功；失败变更单重试成功；Webhook 收到终态。
- 全量 pytest / ruff / mypy / Docker healthy。

## 7. 留给实现者的决定

- SchedulerService 的内部方法名与 job 包装方式。
- automation_service 轮询间隔与日志措辞。
- Webhook 事件载荷的具体字段（保持最小集）。
- CLI 命令的参数命名与输出字段。
- 文档更新位置与措辞。

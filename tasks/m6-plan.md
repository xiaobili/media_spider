# MediaSpider M6 自动化 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为每个媒体库提供 interval/cron 调度，按计划执行增量识别并在 auto 库链式计划+应用；失败运行/变更单可显式重试；终态事件通过 Webhook 通知。

**Architecture:** `libraries.schedule_json`（迁移 0002）保存调度；APScheduler `AsyncIOScheduler` 在 FastAPI lifespan 中启动，启动时从 DB 重建 job，库变更时同步；`automation_service.run_library_once` 负责“建运行 → 等终态 → auto 链式计划/应用”；运行与变更单各有 retry API；`notification_service.notify` 在终态写库后 best-effort POST Webhook。

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2 async, SQLite/Alembic, APScheduler 3.x, httpx, pytest/respx, ruff, mypy.

**Spec:** `docs/superpowers/specs/2026-12-10-m6-automation-design.md`

## Global Constraints

- 迁移必须兼容新建 DB（0001 `create_all` 已含新列）与既有 DB；0002 用 inspector 判重。
- 调度默认关闭；`MEDIASPIDER_SCHEDULER_ENABLED` 控制调度器是否启动（默认 true）。
- 调度不得绕过单运行/单库互斥；库忙只记日志。
- 自动链仅在 `run.completed`、`stats.processed > 0`、`apply_policy=auto` 时执行；库已有开放变更单（planned/applying/partially_applied）则跳过。
- 重试只处理 failed 操作，不动 pending review 队列；空重置列表返回 409，禁止空 `op_ids`。
- Webhook best-effort：5 秒超时，失败只记 warning，不改变任何业务状态；载荷不含路径/凭据。
- 新 DTO 字段可选；OpenAPI 快照更新。
- 每个任务结束运行 Verify 并提交。

## Review Focus

1. **调度重叠与互斥**：同一库调度与手动运行/应用并发时不得双重写；库忙时静默跳过且下轮可继续。
2. **自动链幂等**：开放变更单存在时不重复生成；processed=0 不生成；review_all 库只识别。
3. **失败重试边界**：只重置 enabled 的 failed 操作；空列表/非法状态 409；部分重试后仍 `partially_applied` 是预期。
4. **Webhook 隔离**：未配置/禁用不发；500/超时不影响 run/changeset 状态；事件与终态正确映射。
5. **迁移兼容**：既有 DB 加列、全新 DB 不重复加列；`schedule_json` 默认 `{}`。

---

### Task 1: 调度字段、迁移与 Library API

**Files:**
- Modify: `backend/pyproject.toml`（新增 `apscheduler>=3.10,<4`）、`backend/uv.lock`
- Modify: `backend/app/db/models.py`
- Create: `backend/app/db/migrations/versions/0002_library_schedule.py`
- Modify: `backend/app/api/schemas.py`
- Modify: `backend/app/api/libraries.py`
- Test: `backend/tests/integration/test_migrations.py`
- Test: `backend/tests/api/test_library_schedule.py`

**Interfaces:**
- Produces:
  - `Library.schedule_json: Mapped[dict]`（默认 `{}`）
  - `LibraryScheduleDTO {enabled: bool = False, mode: Literal["interval","cron"] = "interval", interval_minutes: int = 60, cron: str | None = None}`，`mode=cron` 时用 APScheduler `CronTrigger.from_crontab` 校验；`interval_minutes` 1..10080
  - `LibraryDTO.schedule`、`LibraryCreateDTO.schedule`、`LibraryUpdateDTO.schedule: LibraryScheduleDTO | None = None`
  - `library_to_dto` 解析 `schedule_json`（非法时回退默认并保留原值）

- [ ] **Step 1: 写失败测试**

`tests/integration/test_migrations.py` 追加：

```python
def test_upgrade_adds_schedule_json_to_existing_libraries_table(tmp_path: Path) -> None:
    url = _sync_url(tmp_path)
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE libraries (id TEXT PRIMARY KEY, name TEXT NOT NULL)"
        ))
    engine.dispose()
    upgrade_to_head(url)
    engine = create_engine(url)
    with engine.connect() as connection:
        columns = {c["name"] for c in inspect(connection).get_columns("libraries")}
    engine.dispose()
    assert "schedule_json" in columns
```

`tests/api/test_library_schedule.py`：

```python
def test_library_schedule_roundtrip(client, auth_headers, media_root):
    endpoint = client.post("/api/endpoints", json={...}, headers=auth_headers)
    created = client.post("/api/libraries", json={
        ..., "schedule": {"enabled": True, "mode": "interval", "interval_minutes": 30}
    }, headers=auth_headers)
    assert created.status_code == 201
    assert created.json()["schedule"] == {
        "enabled": True, "mode": "interval", "interval_minutes": 30, "cron": None
    }
    patched = client.patch(f"/api/libraries/{id}", json={
        "schedule": {"enabled": True, "mode": "cron", "cron": "*/5 * * * *"}
    }, headers=auth_headers)
    assert patched.json()["schedule"]["cron"] == "*/5 * * * *"


def test_invalid_cron_and_interval_are_rejected(client, auth_headers, media_root):
    # cron "not a cron" → 422; interval_minutes 0 → 422
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/integration/test_migrations.py::test_upgrade_adds_schedule_json_to_existing_libraries_table tests/api/test_library_schedule.py -q`
Expected: FAIL — 无 `schedule_json` 列 / DTO 不接受 `schedule`。

- [ ] **Step 3: 实现**

1. `pyproject.toml` dependencies 增加 `"apscheduler>=3.10,<4"`；运行 `uv lock` 更新 `uv.lock`。
2. `Library` 增加 `schedule_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)`。
3. 0002 迁移：`op.get_bind()` + `sa.inspect` 检查 `libraries` 是否有 `schedule_json`；没有则 `op.add_column("libraries", sa.Column("schedule_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))`；downgrade 检查后 drop。`down_revision = "0001_initial"`。
4. `LibraryScheduleDTO` 校验：
   ```python
   @model_validator(mode="after")
   def _validate(self):
       if self.mode == "cron":
           if not self.cron: raise ValueError("cron required")
           CronTrigger.from_crontab(self.cron)  # ValueError -> 422
       return self
   ```
5. 三个 Library DTO 增加 `schedule`；`library_to_dto` 用 `LibraryScheduleDTO.model_validate`，失败回退默认；创建/更新写入 `schedule_json`。

- [ ] **Step 4: 验证**

Run: `cd backend && uv run pytest tests/integration/test_migrations.py tests/api/test_library_schedule.py tests/api/test_libraries.py tests/api/test_settings_templates.py -q && uv run ruff check . && uv run mypy app`
Expected: all pass。OpenAPI 快照按既有流程重新生成并纳入提交。

- [ ] **Step 5: Commit**

```bash
git add backend/pyproject.toml backend/uv.lock backend/app/db/models.py backend/app/db/migrations/versions/0002_library_schedule.py backend/app/api/schemas.py backend/app/api/libraries.py backend/tests/integration/test_migrations.py backend/tests/api/test_library_schedule.py backend/tests/contracts/openapi.json
git commit -m "feat(schedule): add per-library schedule config and migration"
```

---

### Task 2: SchedulerService 与生命周期

**Files:**
- Create: `backend/app/workers/scheduler.py`
- Modify: `backend/app/core/config.py`（`scheduler_enabled: bool = True`）
- Modify: `backend/app/main.py`
- Modify: `backend/app/api/libraries.py`（create/update/delete 后同步）
- Test: `backend/tests/unit/test_scheduler.py`

**Interfaces:**
- Consumes: Task 1 `Library.schedule_json`, `LibraryScheduleDTO`。
- Produces:
  - `build_trigger(schedule: dict[str, object], timezone: str) -> BaseTrigger | None` — 返回 `IntervalTrigger(minutes=...)` / `CronTrigger.from_crontab(cron, timezone=ZoneInfo(tz))`；`enabled=false` 或非法配置返回 `None`
  - `SchedulerService(database, runner, apply_manager, settings)`；方法 `start()`, `stop()`, `sync_library(library)`, `remove_library(library_id)`, 属性 `scheduler`
  - job id `library:<library_id>`，调用 `automation_service.run_library_once(...)`（Task 3 接口；本任务可先用本地导入并在 Task 3 落实现）

- [ ] **Step 1: 写失败测试**

```python
# tests/unit/test_scheduler.py
def test_build_trigger_interval_and_cron():
    trigger = build_trigger({"enabled": True, "mode": "interval", "interval_minutes": 15}, "UTC")
    assert trigger.interval.total_seconds() == 900
    cron = build_trigger({"enabled": True, "mode": "cron", "cron": "*/5 * * * *"}, "UTC")
    assert cron is not None
    assert build_trigger({"enabled": False}, "UTC") is None
    assert build_trigger({"enabled": True, "mode": "cron", "cron": "bad"}, "UTC") is None


async def test_sync_library_adds_and_removes_jobs(database, tmp_path):
    # seed endpoint + library with enabled interval schedule
    service = SchedulerService(database, runner=FakeRunner(), apply_manager=FakeManager(),
                               settings=Settings(data_dir=tmp_path, secret_key="s", log_level="ERROR"))
    service.start_for_test()  # 内部 AsyncIOScheduler 不 start，只用于 add_job
    service.sync_library(library)
    assert service.scheduler.get_job(f"library:{library.id}") is not None
    library.schedule_json = {"enabled": False}
    service.sync_library(library)
    assert service.scheduler.get_job(f"library:{library.id}") is None
    await service.stop()
```

- [ ] **Step 2: 确认失败**

Run: `cd backend && uv run pytest tests/unit/test_scheduler.py -q`
Expected: FAIL — 模块不存在。

- [ ] **Step 3: 实现**

- `build_trigger` 捕获 `ValueError`/`TypeError` 返回 `None`。
- `SchedulerService.start()`：`AsyncIOScheduler(timezone=ZoneInfo(settings.tz))`；若 `settings.scheduler_enabled` 为 false 直接返回；`scheduler.start()`；查询 `Library.enabled == True` 且 `schedule_json.enabled == True` 的行，逐库 `sync_library`。
- `sync_library`：构建 trigger；`add_job(run_library_once, "interval"/"cron" via trigger, args=[library.id], id=..., replace_existing=True, max_instances=1, coalesce=True, misfire_grace_time=60)`；trigger 为 None 时 `remove_job`（`JobLookupError` 忽略）。
- `stop()`：`scheduler.shutdown(wait=False)`。
- `main.py` lifespan：迁移/恢复后创建 `SchedulerService(app.state.database, runner, apply_manager, settings)`，runner.start 后 `scheduler.start()`；关闭时先 `await scheduler.stop()` 再 runner/apply_manager。
- `libraries.py` 三个写路由注入 `request: Request`，提交后 `scheduler = request.app.state.scheduler`，若非空则 `sync_library`/`remove_library`。

- [ ] **Step 4: 验证**

Run: `cd backend && uv run pytest tests/unit/test_scheduler.py tests/api/test_library_schedule.py tests/api/test_libraries.py tests/api/test_health.py -q && uv run ruff check . && uv run mypy app`
Expected: all pass；应用测试启动/关闭调度器无泄漏告警。

- [ ] **Step 5: Commit**

```bash
git add backend/app/workers/scheduler.py backend/app/core/config.py backend/app/main.py backend/app/api/libraries.py backend/tests/unit/test_scheduler.py
git commit -m "feat(scheduler): run per-library schedules in the app lifecycle"
```

---

### Task 3: 自动链 `automation_service.run_library_once`

**Files:**
- Create: `backend/app/services/automation_service.py`
- Test: `backend/tests/unit/test_automation.py`

**Interfaces:**
- Consumes: `run_service.create_run`, `changeset_service.create_changeset/auto_operation_ids/begin_apply/get_operations`, `Runner.wake`, `ApplyManager.start_apply`, `Settings`。
- Produces:
  - `async def run_library_once(database: Database, *, library_id: str, runner: Any, apply_manager: Any, settings: Settings) -> str | None` — 返回运行终态字符串或 None
  - `async def has_open_changeset(db: AsyncSession, library_id: str) -> bool`
  - `async def wait_for_run(database, run_id, *, poll_interval=1.0) -> Run`
  - `async def wait_for_changeset(database, changeset_id, *, poll_interval=0.2) -> ChangeSet`

- [ ] **Step 1: 写失败测试**

```python
# tests/unit/test_automation.py
async def test_auto_chain_runs_plan_and_apply(monkeypatch, database, tmp_path):
    # monkeypatch run_service.create_run -> SimpleNamespace(id="run_1")
    # monkeypatch wait_for_run -> SimpleNamespace(status="completed", stats_json={"processed": 1})
    # seed an auto library (apply_policy="auto")
    # monkeypatch create_changeset -> SimpleNamespace(id="cs_1"); get_operations -> [op gate auto]
    # monkeypatch begin_apply; FakeManager records start_apply(changeset_id, auto_ids)
    # monkeypatch wait_for_changeset -> SimpleNamespace(status="applied")
    status = await automation_service.run_library_once(database, library_id=..., ...)
    assert status == "completed"
    assert applied == [("cs_1", ["op_1"])]


async def test_auto_chain_skips_processed_zero_open_changeset_and_review_all(...):
    # three scenarios; assert create_changeset not called / begin not called


async def test_busy_library_logs_and_returns_none(monkeypatch, caplog, ...):
    # create_run raises AppError(LIBRARY_BUSY); no chain; warning logged
```

- [ ] **Step 2: 确认失败**

Run: `cd backend && uv run pytest tests/unit/test_automation.py -q`
Expected: FAIL — 模块不存在。

- [ ] **Step 3: 实现**

逻辑按设计 §5.2：加载库（禁用/缺失返回 None）→ `create_run`（`AppError` warning + None）→ `runner.wake()` → `wait_for_run` → `completed && processed>0 && policy=auto` → `has_open_changeset` 则 warning 返回 → `create_changeset`（`AppError` warning 返回）→ `auto_operation_ids`；空返回 → `begin_apply(op_ids)` + `apply_manager.start_apply` → `wait_for_changeset`。意外异常 `logger.exception` 后返回 None。所有日志带 `{"event": "automation.library", "library_id": ...}`。

- [ ] **Step 4: 验证**

Run: `cd backend && uv run pytest tests/unit/test_automation.py -q && uv run ruff check . && uv run mypy app`
Expected: all pass。

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/automation_service.py backend/tests/unit/test_automation.py
git commit -m "feat(automation): chain scheduled runs into auto plan and apply"
```

---

### Task 4: 运行与变更单重试 API

**Files:**
- Modify: `backend/app/core/errors.py`（`RUN_STATE_INVALID` 409）
- Modify: `backend/app/services/run_service.py`
- Modify: `backend/app/api/runs.py`
- Modify: `backend/app/services/changeset_service.py`
- Modify: `backend/app/api/changesets.py`
- Test: `backend/tests/api/test_retry.py`

**Interfaces:**
- Produces:
  - `run_service.retry_run(db, *, run_id: str, max_concurrent_runs: int) -> Run`
  - `changeset_service.reset_failed_operations(db, *, changeset_id: str) -> list[str]`
  - `POST /api/runs/{run_id}/retry` → 202 `RunAcceptedDTO`
  - `POST /api/changesets/{changeset_id}/retry` → 202 `ChangeSetAckDTO`

- [ ] **Step 1: 写失败测试**

```python
# tests/api/test_retry.py
def test_retry_failed_run_creates_new_run(client, auth_headers, settings, media_root, library):
    run_id = _insert_run(settings.db_path, library["library_id"], status="failed", scan_mode="incremental")
    response = client.post(f"/api/runs/{run_id}/retry", headers=auth_headers)
    assert response.status_code == 202
    new_id = response.json()["id"]
    assert new_id != run_id
    assert client.get(f"/api/runs/{new_id}").json()["status"] in {"queued", "running", "completed"}


def test_retry_completed_run_is_rejected(...):  # 409 RUN_STATE_INVALID


def test_retry_changeset_resets_failed_ops_and_applies(client, auth_headers, settings, media_root, library):
    # insert changeset failed + one failed op (enabled) + one pending review op
    response = client.post(f"/api/changesets/{cs}/retry", headers=auth_headers)
    assert response.status_code == 202
    final = _wait(client, cs, {"applied", "partially_applied", "failed"})
    failed_op = next(op for op in final["operations"] if op["id"] == failed_id)
    assert failed_op["status"] in {"applied", "failed"}


def test_retry_changeset_without_enabled_failed_ops_is_409(...): ...
```

- [ ] **Step 2: 确认失败**

Run: `cd backend && uv run pytest tests/api/test_retry.py -q`
Expected: FAIL — 404 路由不存在。

- [ ] **Step 3: 实现**

- `RUN_STATE_INVALID` 加 ErrorSpec 409 与默认文案。
- `retry_run`：读 run；状态不在 `{failed, cancelled, interrupted}` → AppError；调用 `create_run` 复用 `library_id/scan_mode/scope_item_id`；返回新 run。
- runs 路由：`POST /{run_id}/retry`，`runner.wake()`。
- `reset_failed_operations`：读 changeset；状态不在 `{failed, partially_applied}` → AppError；取 failed 且 `payload.enabled != False` 的 ops；空 → AppError 409；逐个 `status=pending,error=None`；changeset 状态回 `planned`；重算 `_stats`；commit；返回 ids。**不得**在 ids 为空时调用 begin_apply。
- changesets 路由：调用 reset，随后 `begin_apply(op_ids=ids)` + `apply_manager.start_apply`，返回 ack。

- [ ] **Step 4: 验证**

Run: `cd backend && uv run pytest tests/api/test_retry.py tests/api/test_apply.py tests/api/test_runs.py -q && uv run ruff check . && uv run mypy app`
Expected: all pass。

- [ ] **Step 5: Commit**

```bash
git add backend/app/core/errors.py backend/app/services/run_service.py backend/app/api/runs.py backend/app/services/changeset_service.py backend/app/api/changesets.py backend/tests/api/test_retry.py
git commit -m "feat(retry): retry failed runs and changeset operations"
```

---

### Task 5: Webhook 通知与设置

**Files:**
- Create: `backend/app/services/notification_service.py`
- Modify: `backend/app/api/schemas.py`（NotificationSettingsDTO/Update、SettingsDTO 增加可选 notifications）
- Modify: `backend/app/api/settings.py`
- Modify: `backend/app/workers/runner.py`
- Modify: `backend/app/workers/apply_manager.py`
- Test: `backend/tests/contracts/test_notifications.py`
- Test: `backend/tests/api/test_settings_notifications.py`

**Interfaces:**
- Produces:
  - `SETTING_KEY = "notifications"`；`NotificationConfig {webhook_url: str | None, enabled: bool = True}`
  - `load_config(db) -> NotificationConfig`、`save_config(db, config)`、`configured(config) -> bool`
  - `notify(database, event: str, payload: dict[str, Any]) -> None`（best-effort）
  - `NotificationSettingsDTO {webhook_url: str | None, enabled: bool, configured: bool}`；`NotificationSettingsUpdateDTO {webhook_url: str | None = None, enabled: bool | None = None}`

- [ ] **Step 1: 写失败测试**

```python
# tests/contracts/test_notifications.py (respx)
async def test_notify_posts_event_payload(database):
    # seed notifications setting {"webhook_url": "https://hook.local/x", "enabled": True}
    route = respx.post("https://hook.local/x").mock(return_value=httpx.Response(204))
    await notification_service.notify(database, "run.completed", {"run_id": "run_1", "status": "completed"})
    assert route.called
    assert json.loads(route.calls[0].request.content)["event"] == "run.completed"


async def test_notify_skips_when_disabled_and_swallows_failures(database, caplog):
    # enabled=false -> no request; 500 -> no raise, warning logged


# tests/api/test_settings_notifications.py
def test_put_notifications_roundtrip(client, auth_headers):
    response = client.put("/api/settings/notifications",
                          json={"webhook_url": "https://hook.local/x", "enabled": True},
                          headers=auth_headers)
    assert response.json() == {"webhook_url": "https://hook.local/x", "enabled": True, "configured": True}
    assert client.get("/api/settings").json()["notifications"]["configured"] is True
    # enabled=false retains URL but configured false; null URL clears


def test_notifications_require_csrf(client): ...
```

- [ ] **Step 2: 确认失败**

Run: `cd backend && uv run pytest tests/contracts/test_notifications.py tests/api/test_settings_notifications.py -q`
Expected: FAIL — 模块/路由不存在。

- [ ] **Step 3: 实现**

- `notification_service`：settings 表读配置；`notify` 在 url 且 enabled 时 POST `{"event": event, "occurred_at": utc_now_iso(), **payload}`，`httpx.AsyncClient(timeout=5.0)`；`except Exception: logger.warning(..., exc_info=True)`。
- settings 路由 `PUT /notifications`：`exclude_unset` 语义；URL 校验 http(s)；空串/null 清除；`enabled` 缺省不变；返回 DTO。GET settings 填充 `notifications`。
- `SettingsDTO.notifications: NotificationSettingsDTO | None = None`，路由始终返回。
- Runner：完成路径（inline `RunStatus.COMPLETED` 后）与 `_finish`/`_fail` 的 `failed` 写库后调用 notify（`run.completed`/`run.failed`）；`cancelled`/`interrupted` 不发。
- ApplyManager：`_run` 正常返回后读取 changeset 终态并 notify（applied/partially_applied/undone 映射）；`_fail` 写库后按终态发 `changeset.failed` 或 `changeset.partially_applied`。

- [ ] **Step 4: 验证**

Run: `cd backend && uv run pytest tests/contracts/test_notifications.py tests/api/test_settings_notifications.py tests/integration/test_runner.py tests/unit/test_apply_manager.py -q && uv run ruff check . && uv run mypy app`
Expected: all pass；OpenAPI 快照重新生成。

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/notification_service.py backend/app/api/schemas.py backend/app/api/settings.py backend/app/workers/runner.py backend/app/workers/apply_manager.py backend/tests/contracts/test_notifications.py backend/tests/api/test_settings_notifications.py backend/tests/contracts/openapi.json
git commit -m "feat(notify): send best-effort webhook events for terminal states"
```

---

### Task 6: CLI 调度配置

**Files:**
- Modify: `backend/app/cli.py`
- Test: `backend/tests/integration/test_cli_library_schedule.py`

**Interfaces:**
- Produces: `library-add` 支持 `--schedule-enabled/--schedule-mode/--interval-minutes/--cron`，写入 `schedule_json`；输出包含 `schedule`。

- [ ] **Step 1: 写失败测试**

```python
def test_cli_library_add_schedule(tmp_path, monkeypatch):
    # endpoint-add; library-add --schedule-enabled --schedule-mode interval --interval-minutes 15
    assert payload["schedule"] == {"enabled": True, "mode": "interval", "interval_minutes": 15, "cron": None}


def test_cli_library_add_invalid_schedule_fails(tmp_path, monkeypatch):
    # --schedule-mode cron without --cron -> exit 1, error mentions cron
```

- [ ] **Step 2: 确认失败**

Run: `cd backend && uv run pytest tests/integration/test_cli_library_schedule.py -q`
Expected: FAIL — unknown options。

- [ ] **Step 3: 实现**

在 `library_add`/`_library_add` 增加参数；用 `LibraryScheduleDTO` 校验并 `model_dump()` 写入；输出 `schedule`。CLI 不启动调度器。

- [ ] **Step 4: 验证**

Run: `cd backend && uv run pytest tests/integration/test_cli_library_schedule.py tests/integration/test_cli_plan.py -q && uv run ruff check . && uv run mypy app`
Expected: all pass。

- [ ] **Step 5: Commit**

```bash
git add backend/app/cli.py backend/tests/integration/test_cli_library_schedule.py
git commit -m "feat(cli): configure library schedules"
```

---

### Task 7: M6 验收、文档与全量验证

**Files:**
- Create: `backend/tests/integration/test_m6_acceptance.py`
- Modify: `docs/backend-design.md`
- Modify: `backend/README.md`
- Modify: `tasks/m6-plan.md`, `tasks/m6-todo.md`

**Interfaces:** consumes all prior tasks.

- [ ] **Step 1: 写验收测试**

使用 `test_runner.py` 的 `FakeProvider` 模式，在 `auto` 本地库里：

```python
async def test_m6_new_file_is_automatically_organized(database, tmp_path):
    # local library apply_policy=auto, interval schedule; one new movie file
    # Runner(provider_factory=fake tmdb) + ApplyManager
    # await automation_service.run_library_once(...)
    # assert run completed, changeset applied, renamed file exists


async def test_m6_retry_and_webhook(database, tmp_path):
    # seed notifications webhook (respx); failed run -> retry creates new run
    # failed changeset op -> retry applies; webhook receives run.completed/failed
    # and changeset.* events
```

- [ ] **Step 2: 运行验收**

Run: `cd backend && uv run pytest tests/integration/test_m6_acceptance.py -q`
Expected: PASS；失败则修实现，不放宽断言。

- [ ] **Step 3: 文档**

- `docs/backend-design.md` 状态行加入 M6；§11.4 改为已实现并记录 schedule/retry/webhook 语义；DTO 快照补 schedule/notifications。
- `backend/README.md` 范围、CLI 调度参数、retry API、Webhook 设置、测试 M1a–M6。
- 勾选 `tasks/m6-plan.md` / `tasks/m6-todo.md`。

- [ ] **Step 4: 全量验证**

```bash
cd backend && uv run ruff check . && uv run mypy app && uv run pytest
cd .. && docker compose up -d --build
docker inspect --format '{{.State.Health.Status}}' media_spider-mediaspider-1
```
Expected: ruff/mypy clean；全量 pytest 绿；容器 healthy。

- [ ] **Step 5: Commit**

```bash
git add backend/tests/integration/test_m6_acceptance.py docs/backend-design.md backend/README.md tasks/m6-plan.md tasks/m6-todo.md
git commit -m "test(m6): add acceptance coverage and close out M6 docs"
```

---

## Self-Review Notes

- Spec coverage: §5.1→Task 1; §5.2→Tasks 2/3; §5.3→Task 4; §5.4→Task 5; §5.6→Task 6; §6→Task 7.
- Type consistency: `schedule_json`/`LibraryScheduleDTO`, `run_library_once`, `retry_run`, `reset_failed_operations`, `notify`, `NOTIFICATIONS` setting key used throughout.
- Review Focus tests: overlap/busy (Tasks 2/3), chain idempotence (Task 3), retry edges (Task 4), webhook isolation (Task 5), migration (Task 1).
- No scope creep: no persistent failure table, no CLI retry, no inotify, no external queue.

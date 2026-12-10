# MediaSpider M6 — Task List

> 计划详情见 `tasks/m6-plan.md`；设计见 `docs/superpowers/specs/2026-12-10-m6-automation-design.md`。

## Phase 1: 调度基础

- [ ] Task 1: 调度字段、迁移与 Library API
  - Verify: `cd backend && uv run pytest tests/integration/test_migrations.py tests/api/test_library_schedule.py`
- [ ] Task 2: SchedulerService 与生命周期
  - Verify: `uv run pytest tests/unit/test_scheduler.py tests/api/test_library_schedule.py`

### Checkpoint: 调度基础
- [ ] schedule_json 迁移兼容、DTO/API、APScheduler 生命周期与库同步全绿

## Phase 2: 自动链与重试

- [ ] Task 3: 自动链 `automation_service.run_library_once`
  - Verify: `uv run pytest tests/unit/test_automation.py`
- [ ] Task 4: 运行与变更单重试 API
  - Verify: `uv run pytest tests/api/test_retry.py`

### Checkpoint: 自动链
- [ ] 新文件自动识别/整理、开放变更单跳过、失败运行与操作可重试

## Phase 3: 通知与 CLI

- [ ] Task 5: Webhook 通知与设置
  - Verify: `uv run pytest tests/contracts/test_notifications.py tests/api/test_settings_notifications.py`
- [ ] Task 6: CLI 调度配置
  - Verify: `uv run pytest tests/integration/test_cli_library_schedule.py`

### Checkpoint: 通知与 CLI
- [ ] Webhook 事件隔离、通知设置掩码与清除、CLI 调度参数全绿

## Phase 4: 验收与收尾

- [ ] Task 7: M6 验收、文档与全量验证
  - Verify: `uv run pytest tests/integration/test_m6_acceptance.py`；ruff/mypy/pytest；容器 healthy

### Checkpoint: M6
- [ ] 设计 §11.4 验收有自动化证据
- [ ] 工作区可提交

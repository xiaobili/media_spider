# MediaSpider M1b — Task List

> 计划详情见 `tasks/m1b-plan.md`。完成任务并在验证命令通过后勾选。

## Phase 1: 命名模板

- [x] Task 1: 命名模板渲染与清洗
  - Verify: `cd backend && uv run pytest tests/unit/test_naming.py`
- [x] Task 2: 模板落库、默认模板初始化与设置 API
  - Verify: `uv run pytest tests/api/test_settings_templates.py`

### Checkpoint: 模板
- [x] 命名模板单测 + 设置 API 全绿

## Phase 2: 计划与预检

- [x] Task 3: 目标态与操作生成
  - Verify: `uv run pytest tests/integration/test_planner.py`
- [x] Task 4: 预检与变更单落库
  - Verify: `uv run pytest tests/integration/test_changeset_service.py`

### Checkpoint: 计划
- [x] 计划 / 预检 / 落库集成测试全绿

## Phase 3: API 与 CLI

- [x] Task 5: 变更单 API 与操作编辑
  - Verify: `uv run pytest tests/api/test_changesets.py`
- [x] Task 6: CLI plan 与 OpenAPI 快照
  - Verify: `uv run pytest tests/integration/test_cli_plan.py tests/contracts/test_openapi_snapshot.py`

### Checkpoint: API/CLI
- [x] API 与 CLI 契约测试全绿，快照一致

## Phase 4: 验收与收尾

- [x] Task 7: M1b 验收测试
  - Verify: `uv run pytest tests/integration/test_m1b_acceptance.py`
- [x] Task 8: 文档与全量验证
  - Verify: `uv run ruff check . && uv run mypy app && uv run pytest`

### Checkpoint: M1b
- [x] 设计文档 8.5 / 7.8 的 M1b 验收全部有自动化证据
- [x] 工作区可提交（M1b：321 tests、ruff/mypy 通过、OpenAPI 26 paths）

# MediaSpider M2 — Task List

> 计划详情见 `tasks/m2-plan.md`。

## Phase 1: 基础设施

- [x] Task 1: 适配器 rmdir 与备份存储
  - Verify: `cd backend && uv run pytest tests/integration/test_local_adapter.py tests/unit/test_backup_store.py`

## Phase 2: 执行器

- [x] Task 2: 操作执行与幂等
  - Verify: `uv run pytest tests/integration/test_executor_apply.py`
- [x] Task 3: 变更单编排、并发与恢复
  - Verify: `uv run pytest tests/integration/test_executor_apply.py tests/unit/test_apply_manager.py`
- [x] Task 4: 撤销执行
  - Verify: `uv run pytest tests/integration/test_executor_undo.py`

### Checkpoint: 执行器
- [x] 应用 / 撤销 / 幂等 / 恢复集成测试全绿

## Phase 3: API 与 CLI

- [x] Task 5: Apply / Undo API 与后台管理器
  - Verify: `uv run pytest tests/api/test_apply.py`
- [x] Task 6: CLI apply/undo 与 OpenAPI 快照
  - Verify: `uv run pytest tests/integration/test_cli_apply.py tests/contracts/test_openapi_snapshot.py`

### Checkpoint: API/CLI
- [x] API/CLI 契约全绿，OpenAPI 快照一致

## Phase 4: 验收与收尾

- [x] Task 7: M2 验收与文档
  - Verify: `uv run pytest tests/integration/test_m2_acceptance.py`；全量 ruff/mypy/pytest

### Checkpoint: M2
- [x] 设计文档 8.6 / 7.8 的 M2 验收全部有自动化证据
- [x] Docker 健康检查通过（351 tests、ruff/mypy 通过、OpenAPI 28 paths、容器 healthy）

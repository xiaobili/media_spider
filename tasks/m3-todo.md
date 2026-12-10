# MediaSpider M3 — Task List

> 计划详情见 `tasks/m3-plan.md`。

## Phase 1: 适配器

- [x] Task 1: 认证、能力探测、读操作
  - Verify: `cd backend && uv run pytest tests/contracts/test_openlist_adapter.py`
- [x] Task 2: 写操作、编码探测与一致性
  - Verify: `uv run pytest tests/contracts/test_openlist_adapter.py`

### Checkpoint: 适配器
- [x] 读/写/编码/一致性契约测试全绿

## Phase 2: 接线

- [x] Task 3: 端点构建、凭据解密与端点 API
  - Verify: `uv run pytest tests/api/test_endpoints.py tests/contracts/test_openlist_adapter.py`

## Phase 3: 端到端

- [x] Task 4: 内存 OpenList 后端集成 + live smoke
  - Verify: `uv run pytest tests/integration/test_openlist_flow.py`

## Phase 4: 收尾

- [x] Task 5: 文档、OpenAPI、Docker 与全量验证
  - Verify: `uv run ruff check . && uv run mypy app && uv run pytest`

### Checkpoint: M3
- [x] 设计文档 9.3 / 8.6.3 的验收有自动化证据
- [x] 工作区可提交（377 passed、1 live skipped、ruff/mypy、OpenAPI 28 paths、容器 healthy）

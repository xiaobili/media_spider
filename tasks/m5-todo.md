# MediaSpider M5 — Task List

> 计划详情见 `tasks/m5-plan.md`；设计见 `docs/superpowers/specs/2026-12-10-m5-confidence-gating-design.md`。

## Phase 1: 门控基础

- [ ] Task 1: 门控分类纯函数
  - Verify: `cd backend && uv run pytest tests/unit/test_gating.py`
- [ ] Task 2: Planner 传播置信度与硬规则
  - Verify: `uv run pytest tests/integration/test_gating_planning.py tests/integration/test_metadata_planning.py`

### Checkpoint: 门控基础
- [ ] 分类规则、阈值边界、硬规则、基础设施折叠全绿

## Phase 2: 变更单与执行

- [ ] Task 3: 变更单分类、统计、gate DTO 与队列编辑
  - Verify: `uv run pytest tests/integration/test_changeset_gating.py tests/api/test_changesets_gate.py`
- [ ] Task 4: API 自动应用与失败语义
  - Verify: `uv run pytest tests/api/test_auto_apply.py tests/unit/test_apply_manager.py`
- [ ] Task 5: CLI 自动模式
  - Verify: `uv run pytest tests/integration/test_cli_plan_auto.py`

### Checkpoint: 自动应用
- [ ] auto 库高分自动应用、低分进队列、硬规则拦截、库忙与失败可恢复全绿

## Phase 3: 验收与收尾

- [ ] Task 6: M5 验收、文档与全量验证
  - Verify: `uv run pytest tests/integration/test_m5_acceptance.py`；ruff/mypy/pytest；容器 healthy

### Checkpoint: M5
- [ ] 设计文档 §2.1 / §7.8 / A.5 验收有自动化证据
- [ ] 工作区可提交

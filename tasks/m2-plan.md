# Implementation Plan: MediaSpider M2 应用与撤销（本地）

Source spec: `docs/backend-design.md` §8.6、§7.8、§9.3/9.4/9.5；`docs/design.md` §9
前置计划：`tasks/plan.md`（P0+M1a）、`tasks/m1b-plan.md`（M1b）

## Overview

**状态：M2 已交付（2026-12-10）。**

把 M1b 生成的变更单真正落到本地媒体库：按条目并发、执行 `mkdir/rename/move`
（执行器同时预留 `write_text/upload` + 备份），逐操作短事务与 CAS，成功后写
`inverse_json` 并同步 DB 路径；支持部分失败、进程重启恢复与撤销。

## Assumptions

1. 仅本地端点；OpenList 执行归 M3。
2. M2 生成的变更单只包含 `mkdir / rename / move`；`write_text / upload` 执行与备份能力先实现，M4 复用。
3. 应用/撤销异步：API 返回 202 + `applying`/`undoing`，前端轮询详情。
4. 同库识别运行与应用互斥；不同库可并发，端点级写信号量跨库共享。
5. 不实现条目组内自动回滚（backend-design 8.6 以逐操作部分失败为准）；失败操作进入 `failed`。

## Architecture Decisions

- `pipeline/executor.py`：变更单执行器，按条目分组、条目内保序、条目间受库/端点信号量限制。
- `services/backup_service.py`：覆盖写前备份到 `/data/backups/files`，`backups` 表记录。
- `workers/apply_manager.py`：后台 asyncio 任务 + 端点/库写信号量协调器，生命周期由 app 管理。
- `changeset_service`：状态机入口（begin_apply / begin_undo / recover）与库忙碌检查。
- 执行后同步 `media_files.path`、叶子条目 `source_path`；撤销反向恢复。

## Task List

### Phase 1: 基础设施

- [x] Task 1: 适配器 rmdir 与备份存储
  - Acceptance: 空目录可删除、非空失败；备份写入 `/data/backups/files` 并可恢复字节
  - Verify: `uv run pytest tests/integration/test_local_adapter.py tests/unit/test_backup_store.py`
  - Deps: None

### Phase 2: 执行器

- [x] Task 2: 操作执行与幂等
  - Acceptance: mkdir/rename/move 应用；目标存在源不存在视为完成；inverse_json/applied_at 落库；DB 路径同步
  - Verify: `uv run pytest tests/integration/test_executor_apply.py`
  - Deps: 1
- [x] Task 3: 变更单编排、并发与恢复
  - Acceptance: 条目间 `write_concurrency` 并发、条目内保序；部分失败 → partially_applied；启动恢复 running→pending、applying→partially_applied
  - Verify: `uv run pytest tests/integration/test_executor_apply.py tests/unit/test_apply_manager.py`
  - Deps: 2
- [x] Task 4: 撤销执行
  - Acceptance: 条目内逆序；move 反向、mkdir rmdir、备份恢复/删除；操作回到 pending；结果 undone/partially_applied
  - Verify: `uv run pytest tests/integration/test_executor_undo.py`
  - Deps: 3

#### Checkpoint: 执行器
- [x] 应用 / 撤销 / 幂等 / 恢复集成测试全绿

### Phase 3: API 与 CLI

- [x] Task 5: Apply / Undo API 与后台管理器
  - Acceptance: 202 + ack；状态校验 409；同库运行/应用 409 LIBRARY_BUSY；轮询到终态
  - Verify: `uv run pytest tests/api/test_apply.py`
  - Deps: 4
- [x] Task 6: CLI apply/undo 与 OpenAPI 快照
  - Acceptance: `mediaspider apply|undo --changeset ...` 可执行并输出终态
  - Verify: `uv run pytest tests/integration/test_cli_apply.py tests/contracts/test_openapi_snapshot.py`
  - Deps: 5

#### Checkpoint: API/CLI
- [x] API/CLI 契约全绿，OpenAPI 快照一致

### Phase 4: 验收与收尾

- [x] Task 7: M2 验收与文档
  - Acceptance: 本地库完整「识别 → 计划 → 审核 → 应用 → 撤销」；部分失败、撤销失败、恢复均有证据
  - Verify: `uv run pytest tests/integration/test_m2_acceptance.py`；`ruff/mypy/pytest`
  - Deps: 6

#### Checkpoint: M2
- [x] 设计文档 8.6 / 7.8 的 M2 验收全部有自动化证据
- [x] Docker 健康检查通过（351 tests、ruff/mypy 通过、OpenAPI 28 paths、容器 healthy）

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| 并发写 SQLite 竞争 | High | 每操作独立短事务 + 同库单信号量 + 端点共享信号量 |
| 中断后重复执行 | High | 逐操作 CAS + 幂等判定 + 启动恢复 |
| DB 路径与磁盘不一致 | High | 操作成功事务内同步 file/item 路径；撤销反向恢复 |
| 撤销失败丢失审计 | Med | 保持 applied + error，变更单 partially_applied |
| 覆盖写无备份 | High | M4 前实现 BackupStore；write_text/upload 强制先备份 |

## Open Questions

- 条目组内自动回滚（design.md 9.3）未纳入 M2；若需要可在 M2.1 按组补偿实现。
- 备份清理（30 天 / 2 GB）留到运维任务，当前只写入不清理。

# 变更单重写 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 重写变更单生成、应用与撤销链路：分层 Planner、显式目标产物状态表、批量快照与预检、路径依赖调度、强类型 inverse 与幂等撤销。

**Architecture:** 新增 `pipeline/planning/` 分包把规划拆为输入快照、目录快照、目标命名、元数据、目标台账与预检；新增 `pipeline/execution/` 分包承载路径依赖图与终态判定，`executor.py` 只做执行。`target_artifacts` 表成为去重与撤销归属判断的唯一事实来源；payload/inverse 全部经 Pydantic 判别联合校验。旧变更单/操作/备份数据由迁移清空。

**Tech Stack:** Python 3.12、FastAPI、SQLAlchemy 2 async、SQLite、Alembic、Pydantic v2、pytest-asyncio；前端 Vue 3 + TypeScript + openapi-typescript。

**Spec:** `docs/superpowers/specs/2026-12-16-changeset-rewrite-design.md`

## Global Constraints

- Python `>=3.12,<3.13`；后端命令在 `backend/` 下用 `uv run ...` 执行。
- 端点访问必须经 `MediaEndpoint` 协议，不绕过适配器直接操作文件系统。
- 生成、预检、撤销不得为了校验而下载/读取目标文件内容；仅覆盖已存在目标前的备份允许读取，上限 `BACKUP_LIMIT_BYTES = 20 * 1024 * 1024`。
- 路径与目标上下文统一用 `TargetContext(endpoint_id, root_path)` / `TargetKey(endpoint_id, target_root, path)`，缺省 target 等价于库 endpoint + 库 root。
- 数据库迁移必须兼容已有库上执行且可重复升级；迁移 `0005_changeset_rewrite` 清空旧 `change_ops`、`change_sets`、`backups`。
- 现有并发语义保持：条目间受 `libraries.write_concurrency` 与 `endpoint.concurrency_limit` 限制，同库只允许一个 apply/undo 任务。
- 操作状态新增 `undone`；`ChangeSetStatus` 不变。OpenAPI 快照 `backend/tests/contracts/openapi.json` 与 `frontend/src/api/schema.d.ts` 必须同步。
- 所有验证命令用真实输出确认后再声称通过；提交信息用 `feat:` / `refactor:` / `test:` 前缀。

## Review Focus

- 目录列举返回“不存在”与“不可用”必须区分：不可用时相关操作失败，不能当作空目录继续规划。
- 撤销删除时目标文件被外部修改（size 或 mtime 变化）必须拒绝；mtime 缺失时仍按既有规则安全判断。
- 文件系统动作成功但数据库提交中断时，重试必须幂等且不能覆盖 `target_artifacts` 的归属。
- 跨端点 target 上下文与链式 rename/move（含成环）必须按路径依赖执行/撤销，不能依赖数组顺序。
- 上传来源下载失败、来源或目标超过上限时必须失败且不触碰目标，不能按大小相同误跳过。

---

### Task 1: 数据模型、迁移、内容哈希与产物服务

**Files:**
- Create: `backend/app/domain/digests.py`
- Create: `backend/app/domain/target.py`
- Create: `backend/app/services/artifact_service.py`
- Create: `backend/app/db/migrations/versions/0005_changeset_rewrite.py`
- Modify: `backend/app/db/models.py`
- Modify: `backend/app/domain/enums.py`
- Modify: `backend/app/pipeline/nfo.py`（`same_written_content` 委托新哈希函数）
- Modify: `backend/app/services/backup_service.py`（增加孤儿清理）
- Modify: `backend/tests/integration/test_migrations.py`
- Test: `backend/tests/unit/test_artifact_service.py`, `backend/tests/unit/test_digests.py`, `backend/tests/unit/test_backup_store.py`

**Interfaces:**
- Consumes: 无
- Produces:
  - `app.domain.digests.canonical_text(content: str) -> str`
  - `app.domain.digests.canonical_text_digest(content: str) -> str`
  - `app.domain.digests.text_content_matches(existing: bytes, content: str) -> bool`
  - `app.domain.target.TargetContext`（frozen dataclass：`endpoint_id: str`, `root_path: str`）
  - `app.domain.target.TargetKey`（frozen dataclass：`endpoint_id: str`, `target_root: str`, `path: str`；类方法 `build(context: TargetContext, logical_path: str) -> TargetKey`）
  - `app.domain.target.normalize_target_context(raw: Any, default: TargetContext) -> TargetContext`
  - `app.domain.target.target_key_for(operation: Any, default: TargetContext) -> TargetKey | None`
  - `app.services.artifact_service.load_artifacts(db, keys: Sequence[TargetKey]) -> dict[TargetKey, TargetArtifact]`
  - `app.services.artifact_service.record_artifact(db, *, key: TargetKey, content_sha256: str, source_url: str | None, size: int | None, mtime_ms: int | None, op_id: str, changeset_id: str) -> None`
  - `app.services.artifact_service.delete_artifact(db, key: TargetKey) -> None`
  - `app.services.artifact_service.move_artifact(db, source: TargetKey, target: TargetKey) -> None`
  - `app.services.backup_service.BackupStore.cleanup_orphans() -> int`
  - ORM `TargetArtifact`，`ChangeOp.content_sha256: Mapped[str | None]`，`OpStatus.UNDONE = "undone"`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/unit/test_digests.py
def test_canonical_digest_ignores_dateadded_only():
    a = "<movie><dateadded>2026-01-01</dateadded><title>X</title></movie>"
    b = "<movie><dateadded>2026-02-02</dateadded><title>X</title></movie>"
    assert canonical_text_digest(a) == canonical_text_digest(b)
    assert canonical_text_digest(a) != canonical_text_digest("<movie><title>Y</title></movie>")
    assert text_content_matches(a.encode(), b)
```

```python
# backend/tests/unit/test_artifact_service.py —— 断言 load 按 TargetKey 命中、record 覆盖更新同一主键、move 迁移记录、delete 删除记录
async def test_record_load_and_move(database):
    key = TargetKey.build(TargetContext("ep1", "/TV"), "/A/a.nfo")
    target = TargetKey.build(TargetContext("ep1", "/TV"), "/B/a.nfo")
    async with database.session_factory() as db:
        await record_artifact(db, key=key, content_sha256="h1", source_url=None,
                              size=10, mtime_ms=100, op_id="op1", changeset_id="cs1")
        await db.commit()
        assert (await load_artifacts(db, [key]))[key].last_op_id == "op1"
        await move_artifact(db, key, target)
        await db.commit()
        assert key not in await load_artifacts(db, [key])
        assert (await load_artifacts(db, [target]))[target].path == "/B/a.nfo"
```

Migration 测试：`test_migrations.py` 增加 `test_0005_clears_legacy_changesets_and_creates_artifacts`——先用 Alembic 升级到 `0004_change_op_history_index`，插入一条 `change_sets`、`change_ops`、`backups` 记录，再升级到 head，断言三表为空、`target_artifacts` 存在、`change_ops.content_sha256` 存在、`ck_change_ops_status` 接受 `undone`。`EXPECTED_TABLES` 加入 `"target_artifacts"`。

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/unit/test_digests.py tests/unit/test_artifact_service.py tests/integration/test_migrations.py -q`
Expected: FAIL（模块/表/列/枚举不存在）。

- [ ] **Step 3: 实现**

- `digests.py`：复用 `nfo.py` 现有 `_DATEADDED` 正则（移动到 `digests.py` 或等价常量）规范化；UTF-8 编码后 sha256。`nfo.same_written_content` 改为委托 `text_content_matches`。
- `models.py` 新增 `TargetArtifact`：

| 列 | 定义 |
|---|---|
| `endpoint_id` / `target_root` / `path` | 联合主键 `Text` |
| `content_sha256` | `Text` NOT NULL |
| `source_url` | `Text` nullable |
| `size` / `mtime_ms` | `Integer` nullable |
| `last_op_id` / `last_changeset_id` | `Text` nullable |
| `updated_at` | `Text` NOT NULL，default `utc_now_iso`，`onupdate` |

  加索引 `idx_artifacts_endpoint_root(endpoint_id, target_root)`；`ChangeOp` 加 `content_sha256`；`OpStatus` 增加 `UNDONE = "undone"`。
- 迁移 `0005_changeset_rewrite.py`（`down_revision = "0004_change_op_history_index"`）：以 `sa.inspect(bind)` 检查后建表/加列（因 `0001` 用 `Base.metadata.create_all`，全新库已含新结构，必须幂等）；用 `op.batch_alter_table("change_ops")` 重建状态 CHECK 包含 `pending,running,applied,failed,skipped,undone`；按 `change_ops → change_sets → backups` 顺序 `DELETE FROM`；`downgrade` 删除 `target_artifacts`、移除 `content_sha256`、恢复旧 CHECK（不清数据）。
- `artifact_service.py` 四个函数在调用方事务内执行 `flush`，不自行 `commit`；`load_artifacts` 用 `or_/and_` 按复合主键批量查询（空 keys 返回 `{}`）；`move_artifact` 若 source 记录不存在则无动作，目标已存在则覆盖。
- `BackupStore.cleanup_orphans()`：扫描 `self.backup_dir` 中 `bak_*.bin`，删除数据库 `backups` 表不存在的文件，返回删除数量。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/unit/test_digests.py tests/unit/test_artifact_service.py tests/integration/test_migrations.py tests/unit/test_backup_store.py -q`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/domain/digests.py backend/app/domain/target.py backend/app/services/artifact_service.py backend/app/db/models.py backend/app/domain/enums.py backend/app/db/migrations/versions/0005_changeset_rewrite.py backend/app/pipeline/nfo.py backend/app/services/backup_service.py backend/tests/unit/test_digests.py backend/tests/unit/test_artifact_service.py backend/tests/unit/test_backup_store.py backend/tests/integration/test_migrations.py
git commit -m "refactor: add target artifact state and canonical content digests"
```

---

### Task 2: 强类型 payload / inverse 模型

**Files:**
- Create: `backend/app/domain/changeset.py`
- Test: `backend/tests/unit/test_changeset_schema.py`

**Interfaces:**
- Consumes: `canonical_text_digest`
- Produces:
  - `TargetRef(BaseModel)`: `endpoint_id: str`, `root_path: str`
  - `TargetLocation(BaseModel)`: `endpoint_id: str`, `root_path: str`, `path: str`
  - `MkdirPayload`, `MovePayload`, `WriteTextPayload`, `UploadPayload`（均 `ConfigDict(extra="allow")`，公共字段 `reason: str | None`, `enabled: bool = True`, `gate: Literal["auto","review","suspect"] | None`, `target: TargetRef`；`MovePayload` 另有 `source: TargetRef | None`、`source_size: int | None`、`source_mtime_ms: int | None`；`WriteTextPayload` 另有 `content: str`、`content_sha256: str`、`url_strategy: str | None`、`content_template: str | None`、`playback_endpoint_id: str | None`、`playback_path: str | None`；`UploadPayload` 另有 `source_url: str | None`、`local_path: str | None`）
  - `parse_payload(kind: str, raw: Mapping[str, Any]) -> PayloadUnion`
  - `MoveInverse(kind="move", original_source: TargetLocation, original_target: TargetLocation)`
  - `DeleteInverse(kind="delete", target: TargetLocation, size: int | None, mtime_ms: int | None)`
  - `RestoreBackupInverse(kind="restore_backup", target: TargetLocation, backup_id: str, backup_sha256: str)`
  - `RmdirInverse(kind="rmdir", directory: TargetLocation)`
  - `NoneInverse(kind="none")`
  - `Inverse = MoveInverse | DeleteInverse | RestoreBackupInverse | RmdirInverse | NoneInverse`
  - `parse_inverse(raw: Mapping[str, Any] | None) -> Inverse`（畸形/未知 kind 抛 `InvalidInverseError(ValueError)`）
  - `inverse_to_dict(inverse: Inverse) -> dict[str, Any]`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/unit/test_changeset_schema.py
def test_write_text_payload_roundtrip_and_validation():
    payload = parse_payload("write_text", {
        "target": {"endpoint_id": "ep", "root_path": "/TV"},
        "content": "<x/>", "content_sha256": canonical_text_digest("<x/>"), "reason": "生成 NFO",
    })
    assert isinstance(payload, WriteTextPayload)
    assert parse_payload("write_text", dict(payload.model_dump())) == payload
    with pytest.raises(ValidationError):
        parse_payload("write_text", {"target": {"endpoint_id": "ep", "root_path": "/TV"}})

def test_inverse_requires_location_and_rejects_unknown():
    d = parse_inverse({"kind": "delete", "target": {"endpoint_id": "ep", "root_path": "/TV", "path": "/a"},
                       "size": 5, "mtime_ms": None})
    assert isinstance(d, DeleteInverse) and d.target.path == "/a"
    with pytest.raises(InvalidInverseError):
        parse_inverse({"kind": "future"})
    with pytest.raises(InvalidInverseError):
        parse_inverse(None)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/unit/test_changeset_schema.py -q`
Expected: FAIL（模块不存在）。

- [ ] **Step 3: 实现**

按 Interfaces 定义 Pydantic v2 模型，`kind` 用 `Literal` 判别、`extra="allow"` 保留未知既有 payload 字段；`parse_payload` 按 `kind` 选模型并要求 `kind in {"mkdir","rename","move","write_text","upload"}`；`parse_inverse` 用 `TypeAdapter` 或按 `kind` 映射校验并把 Pydantic 异常包装为 `InvalidInverseError`；`inverse_to_dict` 输出 `model_dump(mode="json")`。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/unit/test_changeset_schema.py -q`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/domain/changeset.py backend/tests/unit/test_changeset_schema.py
git commit -m "refactor: add typed changeset payload and inverse models"
```

---

### Task 3: 规划基础原语（端点解析、目录快照、目标台账）

**Files:**
- Create: `backend/app/pipeline/planning/__init__.py`
- Create: `backend/app/pipeline/planning/endpoints.py`
- Create: `backend/app/pipeline/planning/snapshot.py`
- Create: `backend/app/pipeline/planning/ledger.py`
- Create: `backend/app/pipeline/planning/models.py`
- Test: `backend/tests/unit/test_planning_primitives.py`

**Interfaces:**
- Consumes: `TargetContext`, `TargetKey`, `normalize_target_context`
- Produces:
  - `app.pipeline.planning.models.OperationDraft`、`PlanDraft`（从原 `pipeline/planner.py` 迁移，字段不变；`OperationDraft` 增加 `content_sha256: str | None = None`）
  - `EndpointResolver(db, default_endpoint: Endpoint, default_adapter: MediaEndpoint)`：
    - `async def resolve(self, context: TargetContext) -> tuple[MediaEndpoint, Endpoint, EndpointCapabilities]`
    - `def adapter_path(self, context: TargetContext, logical_path: str) -> str`
    - `def context_for(self, endpoint: Endpoint, root_path: str) -> TargetContext`
    - `async def close(self) -> None`
  - `DirectorySnapshot`：
    - `@classmethod async def preload(cls, resolver: EndpointResolver, dirs_by_context: Mapping[TargetContext, set[str]], *, concurrency: int = 8) -> DirectorySnapshot`
    - `def entries(self, context: TargetContext, directory: str) -> tuple[FileInfo, ...] | None`
    - `def exists(self, context: TargetContext, path: str) -> bool | None`（`None` 表示目录不可用）
    - `def info(self, context: TargetContext, path: str) -> FileInfo | None`
  - `TargetLedger`：
    - `def reserve(self, key: TargetKey) -> None`（已保留则抛 `TargetConflictError(key)`）
    - `def add(self, operation: OperationDraft) -> None`
    - `@property def skipped_noop(self) -> int`
    - `def warnings(self) -> list[str]`
    - `def operations(self) -> list[OperationDraft]`
  - `TargetConflictError(Exception)`，属性 `key: TargetKey`, `existing_item_id: str | None`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/unit/test_planning_primitives.py
class CountingAdapter:  # 记录 list_dir/stat 调用，可配置某目录抛错
    ...

async def test_snapshot_lists_each_directory_once_and_marks_unavailable():
    snap = await DirectorySnapshot.preload(resolver, {ctx: {"/TV/A", "/TV/A/"}})
    assert adapter.list_calls == [("/TV/A", 1)]
    assert snap.exists(ctx, "/TV/A/new.mkv") is False
    assert adapter_unavailable.list_calls == 1
    assert snap.exists(unavail_ctx, "/X/a") is None  # 不可用 != 不存在

async def test_ledger_merges_same_content_and_rejects_different():
    ledger = TargetLedger()
    ledger.add(write_op(key, content="<a/>"))  # role episode_nfo, item A
    ledger.add(write_op(key, content="<a/>"))  # item B，规范化哈希相同
    assert len(ledger.operations()) == 1 and ledger.skipped_noop == 1
    with pytest.raises(TargetConflictError):
        ledger.add(write_op(key, content="<b/>"))
    with pytest.raises(TargetConflictError):
        ledger.reserve(key)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/unit/test_planning_primitives.py -q`
Expected: FAIL。

- [ ] **Step 3: 实现**

- `endpoints.py`：`default_context = TargetContext(default_endpoint.id, normalize_logical_path(default_root))`；resolve 时同 id 走默认 adapter，其他 id 从 DB 取 `Endpoint`，不存在/disabled 抛 `ValidationError`，adapter 与 capabilities 按 endpoint 缓存且 `capabilities(refresh=False)` 每端点只调一次；`adapter_path` 用 `build_endpoint_path(endpoint.root_path, context.root_path, logical_path)`；`close()` 关闭所有非默认 adapter。
- `snapshot.py`：按 `(context, normalized_directory)` 去重；每个目录并发（`asyncio.Semaphore(concurrency)`）分页 `list_dir` 到 `total`；`FileNotFoundError` 或 `_looks_missing` 记为空目录可用；其他 `AppError`/`OSError` 记为不可用；`exists` 对不可用目录返回 `None`，对可用目录查直接子项名；`info` 从 entries 匹配 exact path（目录路径本身不查）。
- `ledger.py`：键为 `TargetKey`。`OperationDraft` 走 ledger 前由调用方设置 `payload["target"]`；台账用 `canonical_text_digest` 比较 `write_text`，用 `source_url` 比较 `upload`；同 key 同内容合并（保留首个 op，`skipped_noop += 1`）；同 key 不同内容、write/upload 与 rename/move 占用同一 key 抛 `TargetConflictError`；`reserve` 用于 rename/move 目标与已存在路径占位。
- `models.py`：迁移原 `OperationDraft`、`PlanDraft`；`OperationDraft` 增加 `content_sha256: str | None = None`。原 `pipeline/planner.py` 暂时保持现状直到 Task 5。
- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/unit/test_planning_primitives.py -q`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/pipeline/planning/ backend/tests/unit/test_planning_primitives.py
git commit -m "refactor: add directory snapshot and target ledger planning primitives"
```

---

### Task 4: 路径依赖图、选择闭包与终态判定

**Files:**
- Create: `backend/app/pipeline/execution/__init__.py`
- Create: `backend/app/pipeline/execution/scheduler.py`
- Create: `backend/app/pipeline/execution/status.py`
- Test: `backend/tests/unit/test_scheduler.py`, `backend/tests/unit/test_changeset_status.py`

**Interfaces:**
- Consumes: `TargetKey`, `TargetContext`, `normalize_target_context`, `OpKind`
- Produces:
  - `@dataclass(frozen=True, slots=True) Node`: `id: str`, `kind: str`, `item_id: str | None`, `source: TargetKey | None`, `target: TargetKey | None`, `order: int`
  - `dependency_node(operation: Any, index: int, default_context: TargetContext) -> Node`（兼容 `ChangeOp` 与 `OperationDraft`；`Node.id` 取 `operation.id`，缺失时用 `f"op:{index}"`；`source_key` 对 rename/move 取 `payload.source` 或 `payload.target` 上下文 + `source_path`，`target_key` 对 mkdir/write/upload/rename/move 取 `payload.target` 或 `payload.source` 上下文 + `target_path`）
  - `build_operation_graph(nodes: Sequence[Node]) -> OperationGraph`
  - `OperationGraph`：`dependencies: Mapping[str, frozenset[str]]`；`def layers(self, *, reverse: bool = False) -> list[list[str]]`；`def dependents(self, op_id: str) -> frozenset[str]`；`def expand_selection(self, selected_ids: Iterable[str], *, action: Literal["apply", "undo"]) -> list[str]`
  - `DependencyError(Exception)`（环或缺失依赖；属性 `operation_ids: tuple[str, ...]`）
  - `changeset_status_after_apply(operations: Sequence[Any]) -> str`
  - `changeset_status_after_undo(operations: Sequence[Any]) -> str`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/unit/test_scheduler.py
def test_chain_moves_and_mkdir_order():
    graph = build_operation_graph([
        node("mkdir", kind="mkdir", target="/A/B"),
        node("m1", kind="rename", source="/A/x", target="/A/y"),
        node("m2", kind="rename", source="/A/y", target="/A/z"),
        node("w", kind="write_text", target="/A/B/n.nfo"),
    ])
    order = [op for layer in graph.layers() for op in layer]
    assert order.index("mkdir") < order.index("w")
    # 链式 m1: x→y, m2: y→z：必须先释放 y (m2) 再占用 y (m1)
    assert order.index("m2") < order.index("m1")
    reverse = [op for layer in graph.layers(reverse=True) for op in layer]
    assert reverse.index("m1") < reverse.index("m2")

def test_cycle_raises_dependency_error():
    with pytest.raises(DependencyError):
        build_operation_graph([node("a", kind="rename", source="/A/a", target="/A/b"),
                               node("b", kind="rename", source="/A/b", target="/A/a")])

def test_selection_expands_dependency_closure():
    assert set(graph.expand_selection(["w"], action="apply")) >= {"mkdir", "w"}
    assert set(graph.expand_selection(["m2"], action="undo")) >= {"m1", "m2"}
```

```python
# backend/tests/unit/test_changeset_status.py —— 用简单对象构造状态计数
def test_apply_and_undo_terminal_rules():
    assert changeset_status_after_apply([op("applied"), op("skipped")]) == "applied"
    assert changeset_status_after_apply([op("applied"), op("failed")]) == "partially_applied"
    assert changeset_status_after_apply([op("failed")]) == "failed"
    assert changeset_status_after_apply([op("applied"), op("pending")]) == "partially_applied"
    assert changeset_status_after_apply([op("applied"), op("undone")]) == "partially_applied"
    assert changeset_status_after_apply([op("undone")]) == "undone"
    assert changeset_status_after_undo([op("undone"), op("failed")]) == "partially_applied"
    assert changeset_status_after_undo([op("undone"), op("skipped")]) == "undone"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/unit/test_scheduler.py tests/unit/test_changeset_status.py -q`
Expected: FAIL。

- [ ] **Step 3: 实现**

调度边规则：
1. `mkdir` 节点的 `target.path` 是其他节点 `target.path` 的祖先目录（同一 `endpoint_id` 与 `target_root`，`path == dir` 或 `path.startswith(dir.rstrip("/") + "/")`）→ mkdir 先于该节点。
2. 释放路径节点（rename/move 的 `source`）→ 占用相同 `TargetKey` 作为 `target` 的任何节点。
3. 同一 `TargetKey` 上的占用操作按 `order` 串行（前提为前一个占用释放或无释放则不应该共存，由台账避免；调度器仍加序保证稳定）。
4. 同 `item_id` 且 `item_id is not None` 的操作按 `order` 连边。
用 Kahn 拓扑分层；剩余节点非空抛 `DependencyError(sorted(remaining))`。`reverse=True` 翻转所有边后分层。`expand_selection`：apply 沿 `dependencies` 向上取闭包，undo 沿 dependents 向下取闭包，返回按拓扑序（undo 用反向层序）排列的列表。

`status.py` 严格按设计 7.6 的计数规则实现（操作对象只需有 `.status` 属性）。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/unit/test_scheduler.py tests/unit/test_changeset_status.py -q`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/pipeline/execution/ backend/tests/unit/test_scheduler.py backend/tests/unit/test_changeset_status.py
git commit -m "refactor: add path dependency scheduler and changeset status rules"
```

---

### Task 5: Planner 拆分为命名、元数据、目录与编排阶段

**Files:**
- Create: `backend/app/pipeline/planning/naming.py`
- Create: `backend/app/pipeline/planning/metadata.py`
- Create: `backend/app/pipeline/planning/directories.py`
- Create: `backend/app/pipeline/planning/planner.py`
- Modify: `backend/app/pipeline/planner.py`（改为薄再导出：`Planner`, `OperationDraft`, `PlanDraft`）
- Modify: `backend/app/services/gating_service.py`（import 改到 `app.pipeline.planning.models`）
- Test: `backend/tests/unit/test_planning_stages.py`，并保持 `backend/tests/integration/test_planner.py` 通过（调整必要的导入）

**Interfaces:**
- Consumes: `DirectorySnapshot`, `TargetLedger`, `EndpointResolver`, `OperationDraft`
- Produces:
  - `@dataclass(slots=True) PlanInputs`: `library: Library`、`endpoint: Endpoint`、`template: str`、`public_base_url: str | None`、`items: list[MediaItem]`、`files_by_item: dict[str, list[MediaFile]]`、`by_id: dict[str, MediaItem]`、`by_parent: dict[str, list[MediaItem]]`
  - `@dataclass(slots=True) NamedPlan`: `operations: list[OperationDraft]`、`leaf_records: list[tuple[MediaItem, MediaItem, str]]`、`top_item_ids: list[str]`、`leaf_item_ids: list[str]`、`target_dirs: dict[str, str]`、`dir_owner: dict[TargetKey, str]`、`warnings: list[str]`、`skipped_noop: int`
  - `naming.plan_named_operations(inputs: PlanInputs, snapshot: DirectorySnapshot, ledger: TargetLedger, default_context: TargetContext) -> NamedPlan`
  - `metadata.plan_metadata_operations(inputs: PlanInputs, named: NamedPlan, ledger: TargetLedger, default_context: TargetContext) -> tuple[list[OperationDraft], dict[TargetKey, str], list[str]]`（返回元数据/STRM 操作、需创建的外部目录 owner 映射、警告）
  - `directories.plan_directory_operations(operations: Sequence[OperationDraft], snapshot: DirectorySnapshot, default_context: TargetContext, dir_owner: Mapping[TargetKey, str]) -> tuple[list[OperationDraft], int]`（返回 mkdir 操作与因已存在而 skip 的数量）
  - `Planner(db, library, endpoint, adapter, template, *, public_base_url=None)`
  - `Planner.async_plan(item_ids: Sequence[str] | None) -> tuple[PlanDraft, DirectorySnapshot, EndpointResolver]`（调用方负责在 finally 中 `resolver.close()`）
  - `Planner.plan(item_ids: Sequence[str] | None) -> PlanDraft`（内部调用 `async_plan` 并保证关闭 resolver）

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/unit/test_planning_stages.py
async def test_two_items_same_target_dir_list_directory_once(database, tmp_path, counting_openlist_factory):
    # 两个同 show 条目共享目标目录
    planner = Planner(...)
    draft = await planner.plan(None)
    assert adapter.list_calls.count(("/TV/Show", 1)) == 1
    assert all(op.target_path is not None for op in draft.operations)

async def test_metadata_shared_targets_are_merged_by_ledger(...):
    # 同一 tvshow.nfo / folder.jpg 目标只产生一条操作
    kinds = Counter((op.kind, op.target_path) for op in draft.operations)
    assert max(kinds.values()) == 1
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/unit/test_planning_stages.py tests/integration/test_planner.py -q`
Expected: 新测试 FAIL；旧 planner 测试仍应通过作为行为基线。

- [ ] **Step 3: 实现**

- 从原 `Planner` 按职责搬移代码：命名（`_select_tops`、`_leaves`、`_context`、`_show_dir`、`_companion_target`、视频/伴随/非叶文件操作、目标冲突 `_with_suffix`）进 `naming.py`；NFO/图片/STRM 生成进 `metadata.py`；mkdir 推导进 `directories.py`。
- 目标冲突解决改为同步：开局渲染所有目标父目录 + 源目录 + 元数据/STRM 目标目录，收集 `dirs_by_context` 后一次 `DirectorySnapshot.preload`；`reserved` 集合用 `TargetKey`，`_resolve_target` 查 `snapshot.exists`，返回 `None` 表示无变化。目录不可用（`exists` 为 `None`）时把相关操作标记 `failed`（错误“目录不可用”），不得当作空目录。
- 所有由命名/元数据产生的操作在加入 ledger 前设置 payload `target`（及 rename/move 的 `source`），并让 `write_text` payload 带 `content_sha256 = canonical_text_digest(content)`；上传无需预计算哈希。台账冲突：把冲突操作状态置 `failed`、错误写明目标路径冲突，不进入待执行列表。
- 元数据重复目标（如多集共享同一 `tvshow.nfo`/`folder.jpg`）经 ledger 合并，`leader` 归属首个条目。
- `directories.py` 从最终操作目标路径推导所需父目录（包含每级祖先目录链，不只是直接父目录），按 `TargetKey` 去重；拍平 `mkdir` 顺序按路径深度升序；快照中已存在计入 skipped；仅在目录下仍有 pending/非 mkdir 操作时保留 mkdir；不在根目录生成 mkdir。
- 原 `pipeline/planner.py` 仅保留再导出（`Planner`、`OperationDraft`、`PlanDraft`）以平滑迁移；`gating_service` 导入改到 `app.pipeline.planning.models`。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/unit/test_planning_stages.py tests/integration/test_planner.py tests/integration/test_metadata_planning.py tests/unit/test_gating.py -q`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/pipeline/planning/ backend/app/pipeline/planner.py backend/app/services/gating_service.py backend/tests/unit/test_planning_stages.py backend/tests/integration/test_planner.py
git commit -m "refactor: split planner into naming, metadata, directory stages"
```

---

### Task 6: 预检重写与变更单落库（去重、级联失败、编辑冲突）

**Files:**
- Create: `backend/app/pipeline/planning/preflight.py`
- Modify: `backend/app/services/changeset_service.py`
- Modify: `backend/app/api/changesets.py`（若签名变化）
- Modify: `backend/app/services/item_service.py`（仅移除旧 mkdir 特判前的兼容处理在 Task 9 完成；本任务先保持调用兼容）
- Test: `backend/tests/unit/test_preflight.py`、`backend/tests/integration/test_changeset_service.py`（更新/新增）、`backend/tests/api/test_changesets.py`（更新/新增）

**Interfaces:**
- Consumes: `Planner.async_plan`, `EndpointResolver`, `DirectorySnapshot`, `artifact_service.load_artifacts`, `parse_payload`, `build_operation_graph`, `dependency_node`, `changeset_status_*`
- Produces:
  - `PreflightService(db, library, endpoint, resolver, snapshot)`：`async def preflight(self, operations: Sequence[OperationDraft]) -> list[OperationDraft]`
  - `changeset_service.create_changeset(...) -> ChangeSet`：使用新预检；把合并/跳过计入 `stats.skipped_noop`；持久化 `ChangeOp.content_sha256`；payload 通过 `parse_payload` 校验后落库。
  - `changeset_service.update_operation(...)`：同变更单路径冲突（目标或源路径相同，含同内容目标）时抛 `AppError(code=ErrorCode.PATH_CONFLICT, message=...)`，不修改任何操作；否则调用单操作 `PreflightService.preflight`。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/unit/test_preflight.py
async def test_write_text_skips_when_artifact_matches_and_mtime_missing(...):
    # artifact content_sha256 等于计划内容，目标 size 相同，mtime_ms 双侧为 None
    result = await service.preflight([write_op])
    assert result[0].status == "skipped"

async def test_write_text_rewrites_when_artifact_stat_differs(...):
    # 目标 size 变化或双侧 mtime 不同 → pending
    assert result[0].status == "pending"

async def test_upload_not_skipped_by_size_only(...):
    # 目标存在且 size == 来源 size，但无 artifact/source_url 记录 → pending
    assert result[0].status == "pending"

async def test_mkdir_failure_cascades_to_descendant(...):
    # 不支持的 mkdir → 该 mkdir failed，目标在其下的 write_text 也 failed 且 error 含“依赖操作未就绪”
    assert result[0].status == "failed" and result[1].status == "failed"

async def test_overwrite_target_over_backup_limit_fails(...):
    # snapshot info 目标 size > 20 MiB → failed，错误含“备份上限”
```

集成测试：`test_generated_plan_reuses_artifacts_across_changesets`（第一次 apply 后第二次生成同内容为 skipped，不产生 pending 写入）；`test_patch_rejects_conflicting_target_in_same_changeset`（409 `PATH_CONFLICT` 且原操作未变）；`test_target_missing_new_write_pending`。

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/unit/test_preflight.py tests/integration/test_changeset_service.py tests/api/test_changesets.py -q`
Expected: 新测试 FAIL。

- [ ] **Step 3: 实现**

- `PreflightService.preflight`：
  1. 收集操作 `TargetKey` 后一次 `load_artifacts`；用 `resolver.resolve` 获取每个端点 capabilities（缓存已保证每端点一次）。
  2. 按设计 7.2 规则判定每项 `pending/skipped/failed`：mkdir 用快照存在性；write_text 用产物 `content_sha256` + `size` + 两侧存在时 `mtime_ms` 相等（mtime 缺失不阻止跳过）；STRM 已存在跳过；`url_strategy == "direct"` 保持 pending；upload 仅当产物 `source_url` 相同且 `size`（及可得时 `mtime_ms`）一致才 skip；rename/move 用快照源条目校验 size/mtime，目标存在 failed；快照信息不足时允许单次 `stat` 兜底。覆盖已存在目标且快照已知 size > `BACKUP_LIMIT_BYTES` 的 write/upload 直接 failed。
  3. 预检完成后用 `dependency_node` + `build_operation_graph` 对失败节点向下传播：依赖为 failed 的操作置 failed，错误 `依赖操作未就绪: <前驱 ID/路径>`；`skipped`（包括已存在 mkdir/无变化写入）视为已满足，不阻塞。
  4. 关闭临时 adapter 由 `EndpointResolver.close()` 负责（由调用方 finally 调用）。
- `create_changeset`：`draft, snapshot, resolver = await planner.async_plan(item_ids)`，在 `finally: await resolver.close()` 内共享 snapshot/resolver 执行 `PreflightService.preflight`（不得为预检再建 adapter）→ gate 分配 → 沿用原 409 `NO_CHANGES` / 422 `PREFLIGHT_FAILED` 规则 → 落库时填充 `ChangeOp.content_sha256`；`stats.skipped_noop = draft.skipped_noop + 预检 skipped 数 + ledger merged 数`（`PlanDraft.skipped_noop` 已含台账合并由 Task 5 传入）。
- `update_operation` 目标路径冲突检测：读取同 changeset 全部操作，使用 `build_operation_graph` 或直接比较目标/源 `TargetKey`；冲突返回 409 `PATH_CONFLICT` 并指明冲突 op ID；通过后构造 `PreflightService`（无完整目录快照时可预加载新目标目录）执行单操作预检；payload 经 `parse_payload` 校验。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/unit/test_preflight.py tests/integration/test_changeset_service.py tests/api/test_changesets.py tests/integration/test_changeset_gating.py -q`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/pipeline/planning/preflight.py backend/app/services/changeset_service.py backend/app/api/changesets.py backend/tests/unit/test_preflight.py backend/tests/integration/test_changeset_service.py backend/tests/api/test_changesets.py
git commit -m "refactor: batch preflight with artifact-based dedup and dependency cascades"
```

---

### Task 7: 执行器 apply 重写（DAG、幂等、强类型 inverse 与产物事务更新）

**Files:**
- Modify: `backend/app/pipeline/executor.py`
- Create: `backend/app/pipeline/execution/inverses.py`
- Test: `backend/tests/unit/test_executor_inverses.py`、更新 `backend/tests/integration/test_executor_apply.py`、`backend/tests/integration/test_metadata_apply.py`

**Interfaces:**
- Consumes: `build_operation_graph`, `dependency_node`, `parse_payload`, `parse_inverse`, `inverse_to_dict`, `artifact_service.*`, `BackupStore`, `changeset_status_after_apply`
- Produces:
  - `ApplyResult(inverse: dict[str, Any], content_sha256: str | None = None, source_url: str | None = None, written_size: int | None = None, written_mtime_ms: int | None = None, payload_updates: dict[str, Any] | None = None)`
  - `ChangesetExecutor.apply(changeset_id, op_ids=None)` 行为：加载 ops → 若传入 op_ids 用图过滤并使用拓扑层执行；每层并发受 `WriteCoordinator` 信号量；前驱 failed 的后继直接 failed 并写依赖错误；执行采用 CAS `running` → `_execute_apply` → 同事务 `_mark_applied`（更新 op + `target_artifacts`）→ 最后 `_finalize_apply` 使用 `changeset_status_after_apply`。
  - `execution/inverses.py`：`def build_delete_inverse(key: TargetLocation, info: FileInfo | None) -> DeleteInverse` 等辅助构造函数（薄封装，保证字段完整）。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/integration/test_executor_apply.py
async def test_apply_records_artifact_with_content_digest_and_stat(...):
    await executor.apply(changeset_id)
    async with database.session_factory() as db:
        artifact = await db.get(TargetArtifact, ("ep", "/TV", "/Show/Season 01/x.nfo"))
        assert artifact.content_sha256 == canonical_text_digest(expected_content)
        assert artifact.last_op_id == op_id and artifact.size is not None

async def test_upload_existing_same_size_different_content_is_overwritten(...):
    # 已有目标 size 与来源相同但字节不同 → 必须备份并覆盖，不能跳过
    assert stored.read_bytes() == source_bytes

async def test_upload_download_failure_leaves_target_unchanged(...):
    # 来源 500 / 超限 → op failed，原目标字节不变
    assert target.read_bytes() == b"original"

async def test_move_large_file_never_reads_content(...):
    # CountingAdapter.read_bytes_calls == []，仅 stat/rename
    assert adapter.read_bytes_calls == []

async def test_apply_dependency_failure_marks_dependents_failed(...):
    # mkdir 人工标记 failed 后 apply 目标目录下写入 → failed，error 含“依赖操作未就绪”
```

单元测试：`build_delete_inverse` 输出可被 `parse_inverse` 接受且字段来自写入后 `FileInfo`；`write_text` 覆盖已有目标生成 `RestoreBackupInverse` 且 `backup_sha256` 等于本地备份字节 sha256；新建写入生成 `DeleteInverse(size, mtime_ms)`。

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/unit/test_executor_inverses.py tests/integration/test_executor_apply.py tests/integration/test_metadata_apply.py -q`
Expected: 新断言 FAIL。

- [ ] **Step 3: 实现**

- 用 `build_operation_graph` 替换 `_group_operations` 与 `_run_mkdir_phase` 的固定阶段；层内用 `asyncio.gather` 在 `library_semaphore` + `endpoint_semaphore` 下并发；每层开始前检查每节点前驱状态：非 `applied/skipped` 则标记 failed（依赖错误）并传播到后续层。
- `_execute_apply` 按 `parse_payload(operation.kind, payload)` 分派：
  - `write_text`：`existing = adapter.stat`；存在时若 `size > BACKUP_LIMIT_BYTES` 直接 `ExecutionError("目标文件超过备份上限")`；读取字节 `same_written_content` 一致 → `NoneInverse` + 更新产物；否则创建本地备份（记录备份字节 sha256）、`write_text(overwrite=True)`、stat、返回 `RestoreBackupInverse`；不存在 → 写入、stat、返回 `DeleteInverse(target location, size, mtime_ms)`。STRM 已存在 → `NoneInverse` + 记录现有 stat（保持权威语义）；direct strm 执行时解析 URL。
  - `upload`：获取来源文件（`_download_image` 已有下载缓存/重试；`local_path` 计算 size），计算来源内容哈希；目标存在时若超过备份上限失败；读取目标字节计算哈希比较：相同 → `NoneInverse` + 更新产物；不同 → 备份、上传覆盖、stat、`RestoreBackupInverse`；目标不存在 → 上传、stat、`DeleteInverse(size, mtime_ms)`。**删除仅按 size 相等的跳过逻辑**。
  - `rename/move`：源/目标上下文分别用 `_resolve_location`（新增 helper，返回 adapter + adapter_path；同端点校验），仅 stat/存在性校验，不读取内容；返回 `MoveInverse(original_source=TargetLocation(...source), original_target=TargetLocation(...target))`。
  - `mkdir`：存在 → `NoneInverse`（不写产物）；不存在 → `mkdir`、返回 `RmdirInverse(directory=...)`。
- `_mark_applied` 同一事务内：置 `applied`、写 `inverse_json = inverse_to_dict(...)`、`content_sha256`、`applied_at`、payload_updates；按 kind 更新产物：
  - write_text/upload：`record_artifact(key, content_sha256, source_url, size, mtime_ms, op_id, changeset_id)`；
  - rename/move：`move_artifact(source_key, target_key)`；
  - mkdir：无产物动作。
- `_finalize_apply` 使用 `changeset_status_after_apply`；`stats.selected` 仍统计 pending 数；`applied_at` 仍写入。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/unit/test_executor_inverses.py tests/integration/test_executor_apply.py tests/integration/test_metadata_apply.py tests/integration/test_m2_acceptance.py -q`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/pipeline/executor.py backend/app/pipeline/execution/inverses.py backend/tests/unit/test_executor_inverses.py backend/tests/integration/test_executor_apply.py backend/tests/integration/test_metadata_apply.py
git commit -m "refactor: rewrite apply executor with path DAG and artifact state"
```

---

### Task 8: 撤销重写（stat 校验、`undone` 状态、反向依赖与错误传播）

**Files:**
- Modify: `backend/app/pipeline/executor.py`
- Test: `backend/tests/unit/test_executor_inverses.py`（补充）、`backend/tests/integration/test_executor_undo.py`（重写/补充）

**Interfaces:**
- Consumes: `parse_inverse`, `build_operation_graph`（`reverse=True`）, `artifact_service`, `changeset_status_after_undo`
- Produces:
  - `ChangesetExecutor.undo(changeset_id, op_ids=None)` 使用反向拓扑层；`_execute_inverse(operation: ChangeOp) -> None`：
    - `MoveInverse`：按 `original_source` / `original_target` 的 `TargetLocation` 解析各自 adapter；`original_source` 已存在且 `original_target` 不存在 → 成功；`original_source` 不存在且 `original_target` 存在 → 已撤销成功；两者都存在 → 冲突失败；使用正确 adapter 移动回去。
    - `DeleteInverse`：stat 目标（不读取字节）；不存在 → 成功；存在时要求 `target_artifacts` 记录存在且 `last_op_id == operation.id`、`size` 等于 inverse `size`、双方可得时 `mtime_ms` 相等；任一不满足抛 `ExecutionError("文件已变化或已被其他操作覆盖")`；通过后 `adapter.delete`。
    - `RestoreBackupInverse`：读取本地备份文件校验 sha256 == `backup_sha256`；不存在/不符失败；直接 `adapter.upload(backup, target, overwrite=True)`，不读取目标。
    - `RmdirInverse`：stat 不存在 → 成功；非空/失败由 adapter 错误呈现。
    - `NoneInverse`：成功。
  - 成功：操作置 `undone`、清空 `inverse_json`/`applied_at`、`payload` 去 `action`，同事务更新产物（delete 删记录；move 迁回；restore 按原操作 kind 计算恢复内容的哈希——`write_text` 用规范化文本哈希、`upload` 用字节哈希——并记录恢复后 stat；none 不动）；沿依赖向上传播：前驱若依赖此操作（子操作）撤销失败则前驱不执行并标记该反向操作仍 `applied` + error `依赖操作撤销失败`。
  - 失败：保持 `applied`，`error = "撤销失败: ..."`；`_finalize_undo` 使用 `changeset_status_after_undo`。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/integration/test_executor_undo.py
async def test_undo_sets_undone_and_removes_artifact(...):
    await executor.apply(changeset_id); await executor.undo(changeset_id)
    assert all(op.status == "undone" and op.inverse_json is None for op in ops)
    assert artifact_count == 0

async def test_undo_delete_refuses_when_target_stat_changed(...):
    # apply 后修改目标 size 或 mtime（不同内容）
    await executor.undo(changeset_id)
    assert target.exists() and ops[write].status == "applied"
    assert "已变化" in ops[write].error

async def test_undo_delete_allows_when_recorded_mtime_is_none(...):
    # 写入后 stat mtime 为 None，size 一致且 artifact 归属本 op → 删除成功
    assert not target.exists() and op.status == "undone"

async def test_undo_delete_refuses_when_artifact_owned_by_other_op(...):
    # 后续 changeset 覆盖同一路径，旧变更单撤销不删除新文件
    assert new_file.exists() and "已被其他操作覆盖" in error

async def test_undo_restores_backup_without_reading_target(...):
    # CountingAdapter.read_bytes 调用记录在 undo 阶段为空
    assert adapter.read_bytes_calls_since_marker == []

async def test_undo_move_uses_foreign_endpoint_context(...):
    # 目标在镜像端点上下文，反向移动解析到正确 adapter

async def test_undo_chain_executes_reverse_order(...):
    # m1 A→B, m2 B→C 正向顺序 m2 先、m1 后：撤销顺序 m1 先于 m2，最终 A 存在 C 不存在

async def test_child_undo_failure_blocks_parent_rmdir(...):
    # 子写入删除失败（stat 变化）→ rmdir 不执行并记录依赖错误
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/integration/test_executor_undo.py tests/unit/test_executor_inverses.py -q`
Expected: 新断言 FAIL。

- [ ] **Step 3: 实现**

- 复用 Task 7 的 DAG：`undo` 选择 `applied` 操作，按 `layers(reverse=True)` 从后往前执行；执行前检查反向依赖（在反向图中被依赖节点若失败，本节点不执行并保留 `applied` + `依赖操作撤销失败`）。
- `_execute_inverse` 用 `parse_inverse` 解析，畸形 inverse 抛 `ExecutionError("撤销记录无效")`（操作保持 `applied` + error）。
- `_mark_undone` 单事务：状态 `undone`、清空 inverse/applied_at、产物更新（通过 `artifact_service`），不修改 payload 以外内容；`_mark_undo_failed` 保持 `applied` 并记录错误；`_finalize_undo` 使用 `changeset_status_after_undo`，写入 `undone_at`，`stats.selected` 统计 pending。
- Undo 过程中不调用任何目标 `read_bytes`/`hash_file`。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/integration/test_executor_undo.py tests/unit/test_executor_inverses.py tests/integration/test_m2_acceptance.py -q`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/pipeline/executor.py backend/tests/unit/test_executor_inverses.py backend/tests/integration/test_executor_undo.py
git commit -m "refactor: rewrite undo with stat-based verification and undone state"
```

---

### Task 9: 生命周期、依赖闭合选择、恢复与备份清理

**Files:**
- Modify: `backend/app/services/changeset_service.py`
- Modify: `backend/app/services/item_service.py`
- Modify: `backend/app/api/changesets.py`、`backend/app/api/items.py`
- Modify: `backend/app/workers/apply_manager.py`
- Modify: `backend/app/main.py`
- Test: `backend/tests/integration/test_changeset_lifecycle.py`、更新 `backend/tests/integration/test_item_service.py`、`backend/tests/api/test_apply.py`、`backend/tests/api/test_retry.py`、`backend/tests/api/test_item_actions.py`

**Interfaces:**
- Consumes: `build_operation_graph`, `dependency_node`, `expand_selection`, `changeset_status_*`, `BackupStore.cleanup_orphans`
- Produces:
  - `changeset_service.begin_apply(db, *, changeset_id, op_ids) -> tuple[ChangeSet, list[str]]`
  - `changeset_service.begin_undo(db, *, changeset_id, op_ids) -> tuple[ChangeSet, list[str]]`（返回值第二位为闭包展开后的有效 op_ids）
  - `changeset_service.recover_interrupted_changesets(db) -> int`：`running` 且 `payload.action == "undo"` → 回到 `applied` 并写“撤销被中断，可重试”；其余 `running` → `pending` 清 error；`applying` changeset → `partially_applied`。
  - `changeset_service.retry_changeset` 保持现有返回 `(ChangeSet, list[str])`，只重置 `failed` 且启用操作，不触碰 `undone`。
  - `item_service._select_subtree_ops` 删除 `_include_required_mkdir`，仅返回条目对应状态的 op IDs；闭包统一由 `begin_apply/begin_undo` 执行。
  - API 路由使用 `begin_apply/begin_undo` 返回的有效 `op_ids` 启动 manager；`ApplyManager.start_apply/start_undo` 签名不变。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/integration/test_changeset_lifecycle.py
async def test_begin_apply_expands_shared_mkdir_prerequisite(...):
    changeset, effective = await begin_apply(db, changeset_id=cs, op_ids=[write_op_id])
    assert mkdir_op_id in effective and write_op_id in effective

async def test_begin_apply_rejects_when_prerequisite_failed(...):
    with pytest.raises(AppError) as exc:
        await begin_apply(db, changeset_id=cs, op_ids=[write_op_id])
    assert exc.value.code == ErrorCode.CHANGESET_STATE_INVALID

async def test_begin_undo_expands_dependent_chain(...):
    # m1 A→B, m2 B→C（正向 m2 先 m1 后）均已 apply，仅选 m2 撤销 → effective 包含被依赖的 m1

async def test_recover_running_undo_returns_to_applied(...):
    # 运行中 undo 操作恢复为 applied 且 error 含“撤销被中断”

async def test_retry_ignores_undone_operations(...):
    # 部分撤销后 retry 不把 undone 变回 pending
```

API 测试：`item apply/undo/rename` 在闭包展开后仍启动成功；`test_apply_blocked_by_active_run` 等既有行为不变；启动时 `cleanup_orphans` 删除无主备份文件（可用 unit 调用验证并在 `main.py` 调用）。

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/integration/test_changeset_lifecycle.py tests/integration/test_item_service.py tests/api/test_apply.py tests/api/test_retry.py tests/api/test_item_actions.py -q`
Expected: 新测试 FAIL。

- [ ] **Step 3: 实现**

- `begin_apply`：在库锁内加载同 changeset 全部 ops，构造图并 `expand_selection(selected, action="apply")`；闭包内未选中的 pending 前驱自动纳入；若闭包需要但状态为 failed/undone（或 `skipped` 且 `enabled == false` 从而不可执行）则抛 `CHANGESET_STATE_INVALID` 并指明 op ID；返回展开后的 ids。`skipped` 且 `enabled == true` 的依赖视为无需动作，不纳入启动列表但允许通过校验。
- `begin_undo`：同理按 `action="undo"` 补齐已应用后继；若后继仍为 pending/failed/undone 等非 applied 状态导致无法整体撤销，抛 `CHANGESET_STATE_INVALID`；返回展开后 ids。
- `changeset_service` 更新 create/retry/update 等使用 `changeset_status_*` 计算 stats；`begin_apply` 不重复做旧 `_library_lock` 外的状态校验。
- `_select_subtree_ops` 返回原始选中；移除 `_include_required_mkdir`。`api/changesets.py` 与 `api/items.py` 使用返回的 effective ids 传给 `manager.start_apply/start_undo`。
- `main.py` lifespan 在 `recover_interrupted_changesets` 后调用 `BackupStore(...).cleanup_orphans()`（异步/线程按实现，best-effort 日志吞异常不影响启动）。
- `ApplyManager._fail` 保持把 running 置 failed 的逻辑。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/integration/test_changeset_lifecycle.py tests/integration/test_item_service.py tests/api/test_apply.py tests/api/test_retry.py tests/api/test_item_actions.py tests/api/test_auto_apply.py tests/integration/test_automation.py -q`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/changeset_service.py backend/app/services/item_service.py backend/app/api/changesets.py backend/app/api/items.py backend/app/workers/apply_manager.py backend/app/main.py backend/tests/integration/test_changeset_lifecycle.py backend/tests/integration/test_item_service.py backend/tests/api/test_apply.py backend/tests/api/test_retry.py backend/tests/api/test_item_actions.py
git commit -m "refactor: enforce dependency-closed selection and lifecycle recovery"
```

---

### Task 10: API 契约与前端 `undone` 状态

**Files:**
- Modify: `backend/app/api/schemas.py`（`ChangeOpStatusLiteral` 增加 `"undone"`）
- Modify: `backend/tests/contracts/openapi.json`
- Modify: `frontend/src/api/schema.d.ts`（`make gen-api` 生成）
- Modify: `frontend/src/lib/format.ts`（`undone` 已有 `已撤销` 文案，确认保留）
- Modify: `frontend/src/components/ChangesetDrawer.vue` / `frontend/src/components/ItemHistoryList.vue`（如需要禁用 undone 操作显示）
- Test: `backend/tests/api/test_changesets.py`（或新 `test_undone_status.py`）、现有前端测试

**Interfaces:**
- Consumes: `OpStatus.UNDONE`
- Produces: OpenAPI `ChangeOpDTO.status` 允许 `"undone"`；前端类型同步。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/api/test_changesets.py
def test_undone_operation_status_is_served(client, auth_headers):
    # 构造/完成 apply 后 undo 的变更单，GET /api/changesets/{id}
    # 断言操作 status == "undone" 且 schema 校验通过
```

前端测试（`frontend/src/lib/format.test.ts` 若存在则补充；否则在 `frontend/src/lib/__tests__` 按现有测试布局新增）断言 `statusLabel('undone') === '已撤销'` 且 `ChangesetDrawer` 渲染 `undone` 操作不误显示为待应用。

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/contracts/test_openapi_snapshot.py tests/api/test_changesets.py -q`
Expected: OpenAPI 快照/响应校验 FAIL。

- [ ] **Step 3: 实现**

- 更新 `ChangeOpStatusLiteral`；重新生成 OpenAPI 快照（用创建 app 后 `json.dumps(app.openapi(), ensure_ascii=False, indent=2, sort_keys=True)` 覆盖 `backend/tests/contracts/openapi.json`，保持现有格式）；运行 `make gen-api` 生成 `schema.d.ts`。
- 检查前端操作列表：`undone` 行显示已撤销并按现有 `STATUS_META` 展示；确认 `OpCard`/`ReviewPage` 不把 `undone` 当作可选待应用操作（相关按钮条件仅针对 pending）。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/contracts/test_openapi_snapshot.py tests/api/test_changesets.py -q && cd ../frontend && npm run typecheck && npm run test:run`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/api/schemas.py backend/tests/contracts/openapi.json frontend/src/api/schema.d.ts frontend/src/components/ChangesetDrawer.vue frontend/src/components/ItemHistoryList.vue frontend/src/lib/format.ts
git commit -m "feat: expose undone operation status in API and frontend"
```

---

### Task 11: 端到端验收测试、性能断言与旧代码清理

**Files:**
- Create: `backend/tests/integration/test_changeset_rewrite_acceptance.py`
- Modify: `backend/tests/integration/test_openlist_flow.py`（更新/补充 OpenList 无 hash 流程）
- Modify: `backend/tests/integration/test_m4_acceptance.py` / `test_m5_acceptance.py` / `test_m6_acceptance.py`（按新语义调整断言）
- Delete/Trim: `backend/app/pipeline/planner.py` 仅保留薄再导出；清理 `executor.py` 中不再使用的旧辅助（`_show_dir`、`_written_target_state` 等）
- Test: full suite

**Interfaces:**
- Consumes: 前序所有 Tasks 的公开接口
- Produces: 无新接口；完成规格 10 的验证清单。

- [ ] **Step 1: 写验收测试**

```python
# backend/tests/integration/test_changeset_rewrite_acceptance.py
async def test_plan_listing_calls_scale_with_directories_not_items(...):
    # 500 条目、约 20 个目标目录，CountingEndpoint 记录：
    # 每个 (dir, page) list_dir 最多一次；无按条目/候选的重复 stat；总 list_dir 次数 <= 目录数
    assert duplicates == [] and list_calls <= expected_dirs

async def test_same_content_not_rewritten_across_changesets_when_mtime_missing(...):
    # 第一次 apply 记录 artifact（mtime None），第二次生成同内容 → skipped / NO_CHANGES
    # 断言目标内容写入次数(CountingLocalEndpoint.write_text_calls) == 1

async def test_undo_never_downloads_target_on_openlist_like_endpoint(...):
    # OpenList 风格能力 hash=False，CountingAdapter.read_bytes 在 undo 阶段零调用

async def test_openlist_no_hash_full_plan_apply_undo_flow(...):
    # 使用 fake openlist 适配器的完整 plan→apply→undo，rename/move 大文件不读内容
```

- [ ] **Step 2: 运行验收测试确认失败/缺实现**

Run: `cd backend && uv run pytest tests/integration/test_changeset_rewrite_acceptance.py -q`
Expected: 在当前增量实现上逐个跑通；若失败修实现而非放宽断言。

- [ ] **Step 3: 清理与兼容**

- 删除 `pipeline/planner.py` 中残留的旧实现，保留 `from app.pipeline.planning.planner import Planner` 等再导出；移除 `executor.py` 中无引用的旧 helper；检查全仓 `rg "app.pipeline.planner|OperationDraft|_include_required_mkdir|written_mtime_ms"` 确保没有遗留旧路径。
- 更新受新语义影响的旧测试（如撤销后状态由 pending 改 undone、上传同大小跳过改为重新上传等），不删除有效回归用例。

- [ ] **Step 4: 运行完整验证**

Run:
```bash
cd backend && uv run ruff check . && uv run mypy app && uv run pytest
cd frontend && npm run typecheck && npm run test:run && npm run build
```
Expected: 全部 PASS，无新增 warning。

- [ ] **Step 5: Commit**

```bash
git add backend/app/pipeline backend/tests frontend/src
git commit -m "test: add changeset rewrite acceptance and remove legacy planner code"
```

---

## 自审记录

- 规格 7.1 数据模型/迁移/强类型模型 → Task 1、2；7.2 规划与预检 → Task 3、5、6；7.3 执行撤销 → Task 4、7、8；7.4 服务与 API → Task 9、10；7.5 迁移清理 → Task 1、9；7.6 边界语义（依赖失败、选择闭包、大文件与 OpenList 无 hash、终态矩阵、编辑冲突）→ Task 4、6、7、8、9。
- 类型一致性：`TargetKey`/`TargetContext` 在 Task 1 定义并贯穿 3-8；`PreflightService` 在 Task 6 定义、Task 7/8 不直接依赖；`ChangesetExecutor` 保持 `apply/undo` 既有签名，仅 `changeset_service.begin_*` 返回 effective ids 并在 Task 9 统一更新 API 调用点。
- 评审补充的六个边界问题均落到测试：依赖级联（Task 4/6/7/8）、选中闭包（Task 4/9）、备份上限与读取限制（Task 6/7/8）、终态矩阵（Task 4）、规范化 vs 原始哈希边界（Task 1/8）、编辑冲突（Task 6）。

# MediaSpider M5 置信度门控 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 `apply_policy=auto` 的媒体库中，创建变更单时按置信度门控立即自动应用 `auto` 操作，其余 pending 操作构成可编辑、可应用的例外队列。

**Architecture:** Planner 为每个操作写入顶层条目置信度、匹配状态与硬规则标记；`gating_service` 纯函数按库阈值分类；`create_changeset` 持久化 `payload.gate` 与 `stats.auto/review`；API/CLI 在创建后取 `gate=auto` 的操作子集交给现有 `ApplyManager`/执行器。低分操作留在同一变更单，`partially_applied` 下仍可 PATCH 和应用。

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2 async, SQLite, pytest, respx, ruff, mypy.

**Spec:** `docs/superpowers/specs/2026-12-10-m5-confidence-gating-design.md`

## Global Constraints

- 不新增数据库表或迁移；门控信息写入现有 `change_ops.payload_json`。
- 阈值取值范围 `0..100`，且 `auto_threshold >= review_threshold`；默认 `review_all / 90 / 60`。
- 只有 `libraries.apply_policy == "auto"` 才允许自动应用；`review_all` 行为必须与 M4 完全一致。
- `gate_status` 只允许 `matched`、`planned`、`applied` 自动；`needs_review`/`failed`/`parsed`/`discovered` 等一律 review。
- 年份差 > 2 的硬规则绝对优先，降低阈值也不得自动。
- 单个操作失败不阻塞其他操作；后台整体异常时若仍有 pending 操作，变更单为 `partially_applied`。
- 新 DTO 字段必须可选；OpenAPI 快照同步更新。
- 每个任务结束运行其 Verify 命令并提交。

## Review Focus

1. **混合置信度库**：高分操作被自动应用，低分操作保持 pending 且可编辑/再次应用 —— 不能出现低分被自动应用或队列被锁死。
2. **硬规则**：年份差 > 2 或 `needs_review` 条目即使 confidence=100 也不自动。
3. **库忙**：自动应用被跳过时变更单保持 `planned`，之后仍可应用全部操作。
4. **后台整体失败**：仍有 pending 操作时变更单不能变成不可操作的 `failed`。
5. **统计/契约**：auto 操作应用后 `stats.auto` 不归零；`ChangeOpDTO.gate` 正确标识队列；编辑操作不重置分类快照。

---

### Task 1: 门控分类纯函数

**Files:**
- Create: `backend/app/services/gating_service.py`
- Test: `backend/tests/unit/test_gating.py`

**Interfaces:**
- Consumes: `app.pipeline.planner.OperationDraft`（字段 `kind: str`, `confidence: int | None`, `payload: dict`, `status: str`）。
- Produces:
  - `GATE_AUTO = "auto"`, `GATE_REVIEW = "review"`, `GATE_SUSPECT = "suspect"`
  - `AUTO_ELIGIBLE_STATUSES = frozenset({"matched", "planned", "applied"})`
  - `classify(*, confidence: int | None, gate_status: str | None, hard_rule_blocked: bool, auto_threshold: int, review_threshold: int) -> str`
  - `assign_gates(operations: Sequence[OperationDraft], *, apply_policy: str, auto_threshold: int, review_threshold: int) -> list[str | None]`

- [ ] **Step 1: Write the failing tests**

```python
# backend/tests/unit/test_gating.py
from app.pipeline.planner import OperationDraft
from app.services.gating_service import assign_gates, classify


def test_threshold_boundaries() -> None:
    def gate(confidence: int) -> str:
        return classify(
            confidence=confidence,
            gate_status="matched",
            hard_rule_blocked=False,
            auto_threshold=90,
            review_threshold=60,
        )

    assert gate(90) == "auto"
    assert gate(89) == "review"
    assert gate(60) == "review"
    assert gate(59) == "suspect"


def test_none_confidence_and_hard_rules_never_auto() -> None:
    assert classify(confidence=None, gate_status="matched", hard_rule_blocked=False,
                    auto_threshold=90, review_threshold=60) == "review"
    assert classify(confidence=100, gate_status="matched", hard_rule_blocked=True,
                    auto_threshold=10, review_threshold=0) == "review"
    assert classify(confidence=100, gate_status="needs_review", hard_rule_blocked=False,
                    auto_threshold=10, review_threshold=0) == "review"


def _draft(kind: str = "move", confidence: int | None = 95,
           gate_status: str | None = "matched", status: str = "pending") -> OperationDraft:
    payload = {"gate_status": gate_status} if gate_status is not None else {}
    return OperationDraft(kind=kind, item_id="item_1", role=None,
                          source_path="/a.mkv", target_path="/b.mkv",
                          payload=payload, confidence=confidence, status=status)


def test_mkdir_folds_into_auto_subset_when_user_ops_are_auto() -> None:
    ops = [_draft(kind="mkdir", confidence=None, gate_status=None), _draft()]
    gates = assign_gates(ops, apply_policy="auto", auto_threshold=90, review_threshold=60)
    assert gates == ["auto", "auto"]


def test_mkdir_is_review_without_auto_ops() -> None:
    ops = [_draft(kind="mkdir", confidence=None, gate_status=None),
           _draft(confidence=70)]
    gates = assign_gates(ops, apply_policy="auto", auto_threshold=90, review_threshold=60)
    assert gates == ["review", "review"]


def test_review_all_never_auto_and_non_pending_has_no_gate() -> None:
    ops = [_draft(), _draft(confidence=95, status="skipped")]
    gates = assign_gates(ops, apply_policy="review_all", auto_threshold=90, review_threshold=60)
    assert gates == ["review", None]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/unit/test_gating.py -q`
Expected: FAIL/collection error — `ModuleNotFoundError: app.services.gating_service`.

- [ ] **Step 3: Implement the classifier**

Rules: non-`auto` policy → pending ops `review`; pending `mkdir` → temporary `"infra"`; other pending ops use `classify`; if any user op is `auto`, fold `"infra"` to `auto`, else `review`; non-pending returns `None`. `classify` returns `review` for blocked status/hard rule/None confidence, `auto` at `>= auto_threshold`, `review` at `>= review_threshold`, else `suspect`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && uv run pytest tests/unit/test_gating.py -q && uv run ruff check app/services/gating_service.py tests/unit/test_gating.py && uv run mypy app`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/gating_service.py backend/tests/unit/test_gating.py
git commit -m "feat(gating): add confidence gate classifier"
```

---

### Task 2: Planner 传播置信度与硬规则

**Files:**
- Modify: `backend/app/pipeline/planner.py`
- Test: `backend/tests/integration/test_gating_planning.py`

**Interfaces:**
- Consumes: Task 1 concepts only (no import needed in planner).
- Produces: every generated `OperationDraft` payload includes, for non-mkdir ops:
  - `gate_status: str` — top-level item status
  - `gate_hard_rule: bool` — only present/true when local year vs selected metadata year differs > 2
  - `confidence: int | None` — top-level item confidence on video/subtitle/NFO/poster/STRM ops; mkdir stays `None`

- [ ] **Step 1: Write the failing tests**

```python
# backend/tests/integration/test_gating_planning.py
# Reuse the database/seed/add_item/add_file/write helpers style from
# tests/integration/test_metadata_planning.py (copy the minimal versions).

async def test_movie_ops_inherit_top_confidence_and_status(database, tmp_path):
    media = tmp_path / "media"; write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie",
        strm_options={"metadata_target": "source"},
    )
    item_id = await add_item(
        database, library_id, kind="movie", path="/A", title="A", year=2020,
        metadata={"title": "A", "year": 2020}, confidence=95,
    )
    await add_file(database, item_id, "/A/old.mkv")
    plan = await run_plan(database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE])

    user_ops = [op for op in plan.operations if op.kind != "mkdir"]
    assert user_ops
    assert {op.confidence for op in user_ops} == {95}
    assert all(op.payload["gate_status"] == "matched" for op in user_ops)
    assert all(op.payload.get("gate_hard_rule") is not True for op in user_ops)


async def test_year_mismatch_marks_hard_rule(database, tmp_path):
    # same setup, item year=2020, metadata year=2010
    ...
    assert all(op.payload["gate_hard_rule"] is True for op in user_ops)


async def test_tv_episode_ops_use_top_status_and_confidence(database, tmp_path):
    # top tv status="needs_review", confidence=100; episode + file under Season 01
    # assert every non-mkdir op has confidence 100 and gate_status "needs_review"
    ...
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/integration/test_gating_planning.py -q`
Expected: FAIL — `KeyError: 'gate_status'` / assertions on confidence.

- [ ] **Step 3: Implement propagation**

Add `gate_status` and `gate_hard_rule` parameters to `_payload` and `_metadata_payload`; compute per top item:

```python
def _gate_fields(self, top: MediaItem) -> dict[str, object]:
    metadata = top.metadata_json or {}
    metadata_year = metadata.get("year")
    hard_rule = (
        isinstance(top.year, int)
        and isinstance(metadata_year, int)
        and abs(top.year - metadata_year) > 2
    )
    fields = {"gate_status": top.status}
    if hard_rule:
        fields["gate_hard_rule"] = True
    return fields
```

Pass `**self._gate_fields(top)` for video/companion/non-leaf/metadata ops; set `confidence=top.confidence` on metadata emit. Do not add these fields to mkdir/foreign-mkdir ops.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && uv run pytest tests/integration/test_gating_planning.py tests/integration/test_metadata_planning.py -q && uv run ruff check . && uv run mypy app`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add backend/app/pipeline/planner.py backend/tests/integration/test_gating_planning.py
git commit -m "feat(planner): propagate gate confidence and hard-rule flags"
```

---

### Task 3: 变更单分类、统计、gate DTO 与队列编辑

**Files:**
- Modify: `backend/app/services/changeset_service.py`
- Modify: `backend/app/api/schemas.py`
- Modify: `backend/app/api/mappers.py`
- Test: `backend/tests/integration/test_changeset_gating.py`
- Test: `backend/tests/api/test_changesets_gate.py`

**Interfaces:**
- Consumes: `gating_service.assign_gates`, `assign_gates` return values from Task 1.
- Produces:
  - `changeset_service._stats()` keeps `selected/items/ops/skipped_noop` and computes `auto`/`review` from persisted `payload.gate` (auto applied ops keep their gate).
  - `changeset_service.auto_operation_ids(operations: Sequence[ChangeOp]) -> list[str]` — pending ops whose `payload_json["gate"] == "auto"`.
  - `ChangeOpDTO.gate: Literal["auto","review","suspect"] | None = None`.

- [ ] **Step 1: Write the failing tests**

```python
# backend/tests/integration/test_changeset_gating.py
async def test_auto_library_classifies_ops_and_stats(database, tmp_path):
    # library apply_policy="auto", auto_threshold=90, review_threshold=60
    # two movies: confidence 95 and 70, matching years
    first = await create_changeset(db, library_id=library_id)
    ops = await get_operations(db, first.id)
    gates = {op.id: (op.payload_json or {}).get("gate") for op in ops if op.status == "pending"}
    high_video = next(op for op in ops if op.kind == "move" and op.confidence == 95)
    low_video = next(op for op in ops if op.kind == "move" and op.confidence == 70)
    assert gates[high_video.id] == "auto"
    assert gates[low_video.id] == "review"
    assert first.stats_json["auto"] >= 1
    assert first.stats_json["review"] >= 1


async def test_review_all_never_auto(database, tmp_path):
    # default library
    changeset = await create_changeset(db, library_id=library_id)
    assert changeset.stats_json["auto"] == 0
    assert all((op.payload_json or {}).get("gate") == "review"
               for op in await get_operations(db, changeset.id) if op.status == "pending")


async def test_stats_keep_classification_after_apply(database, tmp_path):
    # set a changeset's auto op status="applied" in DB, call update_operation on a pending op
    # assert stats.auto is unchanged (snapshot, not live pending count)


async def test_edit_pending_op_on_partially_applied_changeset(database, tmp_path):
    # changeset.status = "partially_applied"; pending review op exists
    updated = await update_operation(db, changeset_id=..., operation_id=..., target_path="/X/new.mkv")
    assert updated.status in {"pending", "failed"}  # re-preflighted, not state-invalid
```

```python
# backend/tests/api/test_changesets_gate.py
def test_change_op_dto_exposes_gate(client, auth_headers, settings, media_root, library):
    # insert a movie with confidence 95 via sqlite helper, apply_policy auto on library
    body = client.get(f"/api/changesets/{changeset_id}").json()
    assert {op["gate"] for op in body["operations"]} <= {"auto", "review", "suspect", None}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/integration/test_changeset_gating.py tests/api/test_changesets_gate.py -q`
Expected: FAIL — gates missing, stats auto=0, DTO has no `gate`, partially applied edit rejected.

- [ ] **Step 3: Implement**

- In `create_changeset`, after the mkdir dedupe/filter and before `_stats`: `gates = assign_gates(operations, apply_policy=library.apply_policy, auto_threshold=library.auto_threshold, review_threshold=library.review_threshold)`; for pending ops with a gate, set `payload["gate"] = gate` before persisting.
- Extend `_stats` to read `payload`/`payload_json` gate and count `auto` and `review+suspect`; keep counts for applied/failed ops that retain gate.
- `update_operation`: allow `changeset.status in {planned, partially_applied}`; only pending ops are editable; when enabling an op with no gate, call `classify` via `assign_gates([draft], ...)`; recompute stats.
- Add `gate` to `ChangeOpDTO` and `change_op_to_dto` (optional default `None`).
- Add `auto_operation_ids`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && uv run pytest tests/integration/test_changeset_gating.py tests/api/test_changesets_gate.py tests/integration/test_changeset_service.py tests/api/test_changesets.py -q && uv run ruff check . && uv run mypy app`
Expected: all pass; OpenAPI snapshot test may fail — regenerate with the existing M4 procedure and include the diff in the commit.

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/changeset_service.py backend/app/api/schemas.py backend/app/api/mappers.py backend/tests/integration/test_changeset_gating.py backend/tests/api/test_changesets_gate.py backend/tests/contracts/openapi.json
git commit -m "feat(changesets): classify operations and expose review gate"
```

---

### Task 4: API 自动应用与失败语义

**Files:**
- Modify: `backend/app/api/changesets.py`
- Modify: `backend/app/workers/apply_manager.py`
- Test: `backend/tests/api/test_auto_apply.py`
- Test: `backend/tests/unit/test_apply_manager.py` (append)

**Interfaces:**
- Consumes: `changeset_service.auto_operation_ids`, `begin_apply`, Task 3 gates.
- Produces: `POST /api/changesets` auto-starts `auto` ops for `policy=auto`; `_fail` ends in `partially_applied` when pending ops remain.

- [ ] **Step 1: Write the failing tests**

Use the `_wait` polling pattern from `tests/api/test_apply.py`. Tests:

```python
def test_auto_library_applies_high_confidence_ops(client, auth_headers, settings, media_root, library):
    # library apply_policy auto, thresholds 90/60; movie confidence 95
    response = client.post("/api/changesets", json={"library_id": lib_id}, headers=auth_headers)
    assert response.status_code == 201
    body = response.json()
    assert body["policy"] == "auto" and body["stats"]["auto"] >= 1
    final = _wait(client, body["id"], {"applied", "partially_applied", "failed"})
    assert final["status"] == "applied"
    assert (media_root / "Movies" / "泥面人 (2026)" / "泥面人 (2026).mkv").exists()


def test_mixed_confidence_leaves_review_queue_and_can_apply_rest(...):
    # high 95 + low 70; final partially_applied; low file still old path;
    # pending op has gate "review"; POST /apply then wait applied; low file moved


def test_needs_review_item_is_not_auto_applied(...):
    # status needs_review, confidence 100; response status "planned"; stats.auto == 0


def test_auto_apply_skipped_when_library_busy(...):
    # insert another applying changeset for the library (sqlite helper)
    # POST returns 201 status "planned", stats.auto > 0; no file moved
```

```python
# append to backend/tests/unit/test_apply_manager.py
async def test_fail_with_pending_ops_marks_partially_applied(database):
    # changeset status "applying", one pending review op
    await ApplyManager(database, settings)._fail(changeset_id, RuntimeError("boom"))
    assert changeset.status == "partially_applied"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/api/test_auto_apply.py tests/unit/test_apply_manager.py -q`
Expected: FAIL — high-confidence op not applied automatically; `_fail` yields `failed`.

- [ ] **Step 3: Implement**

In the API create route, after fetching operations: if `changeset.policy == "auto"` and manager exists, compute `auto_ids`; if any, `try: await begin_apply(db, changeset_id=..., op_ids=auto_ids)` then `manager.start_apply(...)`; catch `AppError` and leave `planned`.
In `ApplyManager._fail`: count pending ops before setting status; use `partially_applied` when `pending > 0`, else `failed`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && uv run pytest tests/api/test_auto_apply.py tests/unit/test_apply_manager.py tests/api/test_apply.py tests/api/test_changesets.py -q && uv run ruff check . && uv run mypy app`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add backend/app/api/changesets.py backend/app/workers/apply_manager.py backend/tests/api/test_auto_apply.py backend/tests/unit/test_apply_manager.py
git commit -m "feat(api): auto-apply gated operations and keep review queue actionable"
```

---

### Task 5: CLI 自动模式

**Files:**
- Modify: `backend/app/cli.py`
- Test: `backend/tests/integration/test_cli_plan_auto.py`

**Interfaces:**
- Consumes: Task 4 behavior; `changeset_service.auto_operation_ids`; `ApplyManager`.
- Produces:
  - `library-add` options `--apply-policy review_all|auto`, `--auto-threshold INT`, `--review-threshold INT` with `auto >= review` validation.
  - `plan` output adds `auto_apply: "started" | "skipped_busy" | "none"`; auto mode applies and polls to terminal status before printing; final `status`/`stats` reflect the apply.

- [ ] **Step 1: Write the failing tests**

```python
# backend/tests/integration/test_cli_plan_auto.py
def test_cli_plan_auto_applies_high_confidence(tmp_path, monkeypatch):
    # library-add ... --apply-policy auto --auto-threshold 90 --review-threshold 60
    # run scan, then plan
    assert payload["auto_apply"] == "started"
    assert payload["status"] in {"applied", "partially_applied"}
    assert (media / "Movies" / "泥面人 (2026)" / "泥面人 (2026).mkv").exists()


def test_cli_plan_review_all_unchanged(...):
    assert payload["status"] == "planned" and payload["auto_apply"] == "none"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/integration/test_cli_plan_auto.py -q`
Expected: FAIL — unknown option `--apply-policy`; no `auto_apply` key.

- [ ] **Step 3: Implement**

Add CLI options and validation to `library-add`/`_library_add`. In `_plan_command`, after create + operations: compute auto ids; if none → `auto_apply="none"`; else `begin_apply` + `ApplyManager.start_apply` + poll (`await asyncio.sleep(0.05)`) until status not in `{applying}`; on `AppError` from `begin_apply` → `auto_apply="skipped_busy"`. Return final `status`, `stats`, `operations`, `auto_apply`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && uv run pytest tests/integration/test_cli_plan_auto.py tests/integration/test_cli_plan.py tests/integration/test_cli_apply.py -q && uv run ruff check . && uv run mypy app`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add backend/app/cli.py backend/tests/integration/test_cli_plan_auto.py
git commit -m "feat(cli): support auto-gated plan and apply"
```

---

### Task 6: M5 验收、文档与全量验证

**Files:**
- Create: `backend/tests/integration/test_m5_acceptance.py`
- Modify: `docs/backend-design.md`
- Modify: `backend/README.md`
- Modify: `tasks/m5-plan.md`, `tasks/m5-todo.md`

**Interfaces:**
- Consumes: all prior tasks.
- Produces: automated evidence for design §2.1 / backend §7.8 / A.5.

- [ ] **Step 1: Write the acceptance test**

```python
# backend/tests/integration/test_m5_acceptance.py
async def test_m5_auto_gating_end_to_end(database, tmp_path):
    # auto library 90/60 with two movies: A confidence 95, B confidence 70
    # create changeset -> ApplyManager._run auto subset like the API does
    # assert A moved, B untouched, changeset partially_applied,
    # A's ops gate auto/applied, B's ops gate review/pending
    # apply remaining ids -> B moved, changeset applied, stats.auto unchanged


async def test_m5_hard_rule_blocks_auto(database, tmp_path):
    # auto library, year mismatch > 2, confidence 100
    # all gates review, stats.auto == 0, no file moved
```

- [ ] **Step 2: Run acceptance test**

Run: `cd backend && uv run pytest tests/integration/test_m5_acceptance.py -q`
Expected: PASS (if any assertion fails, fix the owning task; do not weaken the test).

- [ ] **Step 3: Update docs**

- `docs/backend-design.md` 顶部实现状态加入 M5，并在 §7.8/§8.5 或新小节记录 gate 字段、`stats.auto/review` 快照语义、自动应用与队列编辑。
- `backend/README.md` 更新范围、CLI 说明（`--apply-policy` 等）、测试覆盖 M1a–M5。
- 勾选 `tasks/m5-plan.md` / `tasks/m5-todo.md` 的任务与 checkpoint。

- [ ] **Step 4: Full verification**

Run:
```bash
cd backend && uv run ruff check . && uv run mypy app && uv run pytest
cd .. && docker compose up -d --build
docker inspect --format '{{.State.Health.Status}}' media_spider-mediaspider-1
```
Expected: ruff/mypy clean；pytest 全绿（live 测试可 skip）；容器 `healthy`。

- [ ] **Step 5: Commit**

```bash
git add backend/tests/integration/test_m5_acceptance.py docs/backend-design.md backend/README.md tasks/m5-plan.md tasks/m5-todo.md
git commit -m "test(m5): add acceptance coverage and close out M5 docs"
```

---

## Self-Review Notes

- Spec §5.1/5.2 → Tasks 2/1; §5.3 → Tasks 4/5; §5.4 → Task 3; §6 → Task 6. No gaps.
- Interfaces use the same names across tasks: `assign_gates`, `auto_operation_ids`, `payload["gate"]`, `payload["gate_status"]`, `payload["gate_hard_rule"]`.
- Review Focus items map to: mixed (Task 4/6), hard rule (Tasks 1/2/6), busy (Task 4), failure (Task 4), stats/DTO (Task 3/6).
- No DB migration and no new routes; only optional DTO field `gate`.

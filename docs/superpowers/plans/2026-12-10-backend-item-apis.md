# Backend Item Convenience APIs Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the DTO enrichments and convenience endpoints the frontend needs (ignore/restore, rescrape, item apply/undo/rename/history, provider settings, Emby/notification tests, static hosting) without bypassing the existing changeset audit model.

**Architecture:** Extend the existing FastAPI/SQLAlchemy service layer. Item-level actions live in a new `app/services/item_service.py`; routes stay thin in `app/api/items.py` and `app/api/settings.py`. Rename synthesizes `mkdir` + `rename`/`move` `ChangeOp`s and reuses `changeset_service` + `ApplyManager`. Add one Alembic revision for `media_items.status_before_ignore`.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0 async, SQLite, Alembic, pytest, respx.

**Spec:** `docs/superpowers/specs/2026-12-10-frontend-implementation-design.md`

## Global Constraints

- Every route declares a Pydantic `response_model`; write endpoints require `Depends(require_csrf)`.
- All file mutations go through `ChangeSet` / `ChangeOp` and `ApplyManager`; never call adapters directly for rename.
- `ItemKind` remains `movie | tv | season | episode`; UI maps `tv` to “series”.
- Paths are normalized with `normalize_logical_path` and must pass `ensure_path_within_root(library.root_path, target)`.
- Keep existing DTO field names; only add fields.
- Run `uv run ruff check .`, `uv run mypy app`, `uv run pytest` before claiming a task done.
- Update `backend/tests/contracts/openapi.json` whenever a route or schema changes.
- Migrations live in `backend/app/db/migrations/versions/`; next revision is `0003_item_ignore_state`, down revision `0002_library_schedule`.

## Review Focus

- **Metadata-poor items:** list cards must still render title/year/kind and gradient art when `metadata_json` is empty.
- **TV subtrees:** ignore/restore/apply/undo/history must include season and episode descendants, not only the top item.
- **Applied-item rename:** rename must work after the item already matches the template and must create missing parent directories.
- **Changeset grouping:** `ChangeSetDTO.items` must include every ancestor needed to group episode ops under their show.
- **Multiple/zero video files:** rename must return a clear 409 instead of guessing.
- **CSRF/auth:** every new write route must reject missing CSRF and unauthenticated callers.

---

### Task 1: Enrich item summaries and search

**Files:**
- Modify: `backend/app/api/schemas.py` (`ItemSummaryDTO`, around line 455)
- Modify: `backend/app/api/items.py` (`_summary`, `list_items`, new helpers)
- Test: `backend/tests/api/test_items.py`

**Interfaces:**
- Produces `ItemSummaryDTO` fields: `poster_url: str | None`, `matched_title: str | None`, `original_title: str | None`, `genres: list[str]`, `rating: float | None`, `runtime_minutes: int | None`, `season_count: int | None`, `episode_count: int | None`.
- Produces `_metadata_fields(item: MediaItem) -> dict[str, Any]`.
- Produces `async def _counts_for_tops(db: AsyncSession, tops: list[MediaItem]) -> dict[str, tuple[int | None, int | None]]` returning `{tv_item_id: (season_count, episode_count)}`.
- `_summary(item, library, counts=None)` keeps its existing call sites working.

- [ ] **Step 1: Write failing tests**

Add to `backend/tests/api/test_items.py`:

```python
def test_summary_includes_metadata_and_tv_counts(client, auth_headers, library):
    # seed one movie with metadata_json={"title": ..., "original_title": ...,
    #   "poster_url": ..., "genres": ["科幻"], "rating": 8.5, "runtime_minutes": 120}
    # and one tv with metadata_json plus one season child and two episode children.
    response = client.get(f"/api/items?library_id={library['library_id']}", headers=auth_headers)
    body = {item["id"]: item for item in response.json()["items"]}
    assert body["item_movie"]["poster_url"] == "https://img/poster.jpg"
    assert body["item_movie"]["matched_title"] == "沙丘：第二部"
    assert body["item_movie"]["original_title"] == "Dune: Part Two"
    assert body["item_tv"]["season_count"] == 1
    assert body["item_tv"]["episode_count"] == 2
```

```python
def test_search_matches_metadata_title_original_and_alias(client, auth_headers, library):
    # seed movie parsed_title="dune.2024" with metadata title="沙丘：第二部",
    # original_title="Dune: Part Two", aliases=["Dune 2"]
    for q in ("沙丘", "Dune: Part Two", "Dune 2"):
        response = client.get(
            f"/api/items?library_id={library['library_id']}&q={q}", headers=auth_headers
        )
        assert [item["id"] for item in response.json()["items"]] == ["item_movie"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/api/test_items.py -k "metadata_and_tv_counts or metadata_title" -v`
Expected: FAIL because the DTO fields are missing / `q` does not match metadata.

- [ ] **Step 3: Implement the DTO and query changes**

In `schemas.py`, add the eight fields to `ItemSummaryDTO`. In `items.py`:

- `_metadata_fields` reads `item.metadata_json or {}` and returns defaults `{"poster_url": None, "matched_title": item.parsed_title, "original_title": None, "genres": [], "rating": None, "runtime_minutes": None}`.
- `_counts_for_tops` loads direct children of the page’s tv items in one query and, for those with `kind == "season"`, loads their episode children in a second query. Return `(season_count, episode_count)`; flat episodes use distinct `season` values.
- `_summary` merges counts for `kind == "tv"` and metadata fields for all kinds.
- `list_items` calls `_counts_for_tops` once per page before building summaries.
- Extend the `q` condition with `func.json_extract(MediaItem.metadata_json, "$.title")`, `"$.original_title"`, and an `EXISTS`/`json_each` clause for `"$.aliases"`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && uv run pytest tests/api/test_items.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/api/schemas.py backend/app/api/items.py backend/tests/api/test_items.py
git commit -m "feat(api): enrich item summaries and search"
```

---

### Task 2: Add ignore / restore

**Files:**
- Modify: `backend/app/db/models.py` (`MediaItem`)
- Create: `backend/app/db/migrations/versions/0003_item_ignore_state.py`
- Create: `backend/app/services/item_service.py`
- Modify: `backend/app/api/items.py`
- Test: `backend/tests/api/test_item_actions.py` (new)
- Test: `backend/tests/integration/test_migrations.py`

**Interfaces:**
- `async def collect_subtree(db, item_id: str) -> list[MediaItem]` — item first, then descendants by `parent_id`.
- `async def top_item(db, item: MediaItem) -> MediaItem` — walk `parent_id` to the movie/tv root.
- `async def ignore_item(db, item_id: str) -> MediaItem`
- `async def restore_item(db, item_id: str) -> MediaItem`
- Routes `POST /api/items/{item_id}/ignore` and `/restore` return `ItemDetailDTO`.

- [ ] **Step 1: Write failing migration and API tests**

In `test_migrations.py`, assert `media_items` has `status_before_ignore` after `upgrade_to_head`.

In `backend/tests/api/test_item_actions.py`, add:

```python
def test_ignore_restore_movie_preserves_path_and_status(client, auth_headers, library):
    # seed movie status="needs_review", source_path="/TV/movie.mkv"
    ignored = client.post(f"/api/items/{ITEM}/ignore", headers=auth_headers)
    assert ignored.status_code == 200
    assert ignored.json()["status"] == "ignored"
    assert ignored.json()["source_path"] == "/TV/movie.mkv"
    restored = client.post(f"/api/items/{ITEM}/restore", headers=auth_headers)
    assert restored.json()["status"] == "needs_review"
```

```python
def test_ignore_tv_cascades_and_restore_restores_children(...):
    # tv -> season -> episode; ignore tv, assert all three ignored;
    # restore tv, assert each returns its previous status.
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/integration/test_migrations.py tests/api/test_item_actions.py -v`
Expected: FAIL because the column/routes do not exist.

- [ ] **Step 3: Implement**

- Add `status_before_ignore: Mapped[str | None] = mapped_column(Text, nullable=True)` to `MediaItem`.
- Create `0003_item_ignore_state.py` following `0002_library_schedule.py`: inspect columns, `op.add_column` / `op.drop_column` only if missing, `revision = "0003_item_ignore_state"`, `down_revision = "0002_library_schedule"`.
- In `item_service.py`, implement subtree/top helpers and ignore/restore:
  - ignore: for each subtree item with `status != "ignored"`, set `status_before_ignore = status`, then `status = "ignored"`.
  - restore: for each `ignored` item, `status = status_before_ignore or "parsed"`, clear the saved value.
  - commit once; return the target item.
- Add the two routes in `items.py` with `require_csrf` and `_detail` response.

- [ ] **Step 4: Run tests**

Run: `cd backend && uv run pytest tests/integration/test_migrations.py tests/api/test_item_actions.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/db/models.py backend/app/db/migrations/versions/0003_item_ignore_state.py backend/app/services/item_service.py backend/app/api/items.py backend/tests/api/test_item_actions.py backend/tests/integration/test_migrations.py
git commit -m "feat(items): add ignore and restore"
```

---

### Task 3: Add rescrape run and provider cache bypass

**Files:**
- Modify: `backend/app/domain/enums.py` (`RunKind`)
- Modify: `backend/app/api/schemas.py` (`RunKindLiteral`, `RunAcceptedDTO`)
- Modify: `backend/app/api/mappers.py` (`run_accepted`)
- Modify: `backend/app/services/run_service.py`
- Modify: `backend/app/workers/runner.py`
- Modify: `backend/app/providers/cache.py`
- Modify: `backend/app/providers/registry.py`
- Modify: `backend/app/api/items.py`
- Test: `backend/tests/unit/test_provider_cache.py`
- Test: `backend/tests/integration/test_runner.py`
- Test: `backend/tests/api/test_item_actions.py`

**Interfaces:**
- `RunKind.RESCRAPE = "rescrape"`.
- `RunAcceptedDTO` adds `kind: RunKindLiteral`.
- `ProviderCache.__init__(..., force_refresh: bool = False)`; `get` returns `None` when forced.
- `build_providers(db, cipher, *, force_refresh: bool = False)`.
- `create_run(..., kind: str = RunKind.IDENTIFY.value)`; `retry_run` preserves `run.kind`.
- Route `POST /api/items/{item_id}/rescrape` resolves the top movie/tv and returns `RunAcceptedDTO`.

- [ ] **Step 1: Write failing tests**

- `test_provider_cache.py`: put a payload, construct `ProviderCache(db, force_refresh=True)`, assert `get` returns `None`.
- `test_runner.py`: seed a movie with an existing provider cache row; create a `rescrape` run; assert `ScanService.execute` is not called (use a fake/monkeypatch) and the provider search is invoked once.
- `test_item_actions.py`: `POST /api/items/{episode_id}/rescrape` returns 202 and the run has `kind="rescrape"`, `scope_item_id` equal to the show id.

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/unit/test_provider_cache.py tests/integration/test_runner.py tests/api/test_item_actions.py -k rescrape -v`
Expected: FAIL (unknown enum / route / cache arg).

- [ ] **Step 3: Implement**

- Add enum member and schema literal; add `kind` to `RunAcceptedDTO` and `run_accepted`.
- Thread `kind` through `create_run`/`_create_run`; `retry_run` passes `run.kind`.
- `Runner._build_providers(db, force_refresh=...)`; add the `RESCRAPE` branch in `_execute`:
  - set stage `scrape`, resolve `run.scope_item_id` to a movie/tv `MediaItem`, build providers with `force_refresh=True`, call `Scraper.scrape_item` once, update stats (`processed=1`, matched/needs_review/rejected), log, publish progress/done.
  - skip `ScanService`.
- Add `POST /api/items/{item_id}/rescrape` that resolves top ancestor, creates the run, calls `runner.wake()`, returns accepted DTO.

- [ ] **Step 4: Run tests**

Run: `cd backend && uv run pytest tests/unit/test_provider_cache.py tests/integration/test_runner.py tests/api/test_item_actions.py -k rescrape -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/domain/enums.py backend/app/api/schemas.py backend/app/services/run_service.py backend/app/workers/runner.py backend/app/providers/cache.py backend/app/providers/registry.py backend/app/api/items.py backend/tests/unit/test_provider_cache.py backend/tests/integration/test_runner.py backend/tests/api/test_item_actions.py
git commit -m "feat(items): add scoped force rescrape runs"
```

---

### Task 4: Add item-level apply / undo

**Files:**
- Modify: `backend/app/services/item_service.py`
- Modify: `backend/app/api/items.py`
- Test: `backend/tests/integration/test_item_service.py` (new)
- Test: `backend/tests/api/test_item_actions.py`

**Interfaces:**
- `async def apply_item(db, item_id: str) -> tuple[ChangeSet, list[str]]` — returns the latest eligible changeset and selected op ids.
- `async def undo_item(db, item_id: str) -> tuple[ChangeSet, list[str]]`.
- Helper `_select_subtree_ops(db, library_id, item_ids, status) -> tuple[ChangeSet, list[ChangeOp]] | None`.
- Helper `_include_required_mkdir(selected_ops, changeset_ops, status) -> list[ChangeOp]`: keep `mkdir` ops with the matching status (`pending` for apply, `applied` for undo) whose `target_path` is a prefix of a selected op’s target parent.
- Routes `POST /api/items/{item_id}/apply` and `/undo` return `ChangeSetAckDTO`, call `begin_apply`/`begin_undo` and `ApplyManager.start_apply`/`start_undo`.

- [ ] **Step 1: Write failing tests**

`test_item_service.py`:
- Seed a movie with a planned changeset containing a video `move`, an NFO `write_text`, and a `mkdir`; `apply_item` returns only the movie subtree ops + required mkdir.
- Seed a tv + episode with pending ops on both; `apply_item(tv)` selects both.
- Seed no changeset; expect `AppError` with `ErrorCode.NO_CHANGES`.
- Seed an applied changeset; `undo_item` selects applied subtree ops.

`test_item_actions.py`:
- `POST /api/items/{id}/apply` returns 202 `{id, status: "applying"}` and marks the changeset applying.
- Missing CSRF -> 403; no pending ops -> 409.

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/integration/test_item_service.py tests/api/test_item_actions.py -k "apply or undo" -v`
Expected: FAIL (function/route missing).

- [ ] **Step 3: Implement**

Use `collect_subtree`; query `ChangeOp` joined to `ChangeSet` for the library, filtered by subtree `item_id` and status, ordered by `ChangeSet.created_at.desc()`, take the first changeset. Add required pending `mkdir` ops from that changeset. Return `(changeset, op_ids)`; routes call `begin_apply`/`begin_undo` and the manager. Use existing error codes (`NO_CHANGES`, `CHANGESET_STATE_INVALID`, `LIBRARY_BUSY`).

- [ ] **Step 4: Run tests**

Run: `cd backend && uv run pytest tests/integration/test_item_service.py tests/api/test_item_actions.py -k "apply or undo" -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/item_service.py backend/app/api/items.py backend/tests/integration/test_item_service.py backend/tests/api/test_item_actions.py
git commit -m "feat(items): add item-level apply and undo"
```

---

### Task 5: Add safe item rename

**Files:**
- Modify: `backend/app/services/item_service.py`
- Modify: `backend/app/api/items.py`
- Test: `backend/tests/integration/test_item_service.py`
- Test: `backend/tests/api/test_item_actions.py`

**Interfaces:**
- `async def rename_item(db, item_id: str, target_path: str) -> tuple[ChangeSet, list[str]]`.
- Route `POST /api/items/{item_id}/rename` with `ItemRenameDTO { target_path: str }` returns 202 `ChangeSetAckDTO`.

- [ ] **Step 1: Write failing tests**

- `test_rename_applied_movie_synthesizes_move_and_mkdir`: item already `applied`, one video file; rename to a new directory; assert a changeset with one `move` op and one pending `mkdir`, and applying both moves the file.
- `test_rename_same_directory_is_rename`: target in the same directory; assert `kind="rename"`, no mkdir.
- `test_rename_to_current_path_returns_409`: source and target normalize to the same path.
- `test_rename_rejects_tv_and_season`: 409.
- `test_rename_rejects_path_outside_root`: `..`/outside root -> 422/400.
- `test_rename_rejects_zero_or_multiple_video_files`: 409.
- API test: missing CSRF -> 403; happy path -> 202.

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/integration/test_item_service.py tests/api/test_item_actions.py -k rename -v`
Expected: FAIL (function/route missing).

- [ ] **Step 3: Implement**

- Reject non-movie/episode kinds.
- Load `MediaFile` rows for the item with `role="video"`; require exactly one.
- Normalize target; if no suffix, append the source suffix.
- Build `OperationDraft` objects:
  - `mkdir` when target parent differs from source parent and does not exist (preflight will skip if present).
  - `rename`/`move` with `item_id`, `role="video"`, `source_path=video.path`, `target_path=target`, confidence 100, reason “手动重命名”.
- Build payloads mirroring `Planner._payload`: `{source: {endpoint_id, root_path}, target: {endpoint_id, root_path}, backup: "if_exists", reason, source_file_id, source_size, source_mtime_ms, item_status, gate: "auto"}`.
- Run `Planner(...).preflight(drafts)`; if the video op fails, raise `ValidationError` with the preflight error; drop skipped mkdir ops.
- Persist a `ChangeSet` + `ChangeOp`s with statuses; commit.
- Route calls `begin_apply(changeset.id, op_ids)` and `manager.start_apply`.

- [ ] **Step 4: Run tests**

Run: `cd backend && uv run pytest tests/integration/test_item_service.py tests/api/test_item_actions.py -k rename -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/item_service.py backend/app/api/items.py backend/tests/integration/test_item_service.py backend/tests/api/test_item_actions.py
git commit -m "feat(items): add audited item rename"
```

---

### Task 6: Add item history

**Files:**
- Modify: `backend/app/api/schemas.py` (`ItemHistoryEntryDTO`, `ItemHistoryDTO`)
- Modify: `backend/app/services/item_service.py` (`item_history`)
- Modify: `backend/app/api/items.py` (`GET /api/items/{item_id}/history`)
- Test: `backend/tests/api/test_item_actions.py`

**Interfaces:**
- `ItemHistoryEntryDTO { changeset: ChangeSetSummaryDTO, operations: list[ChangeOpDTO] }`
- `ItemHistoryDTO { items: list[ItemSummaryDTO], entries: list[ItemHistoryEntryDTO] }`
- `GET /api/items/{item_id}/history?page=1&page_size=20` returns `ItemHistoryDTO`.

- [ ] **Step 1: Write failing tests**

Seed two changesets touching a tv and its episode; assert:
- entries are newest first;
- operations include both top and child ops;
- `items` includes the tv and episode summaries;
- pagination total/limit works.

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/api/test_item_actions.py -k history -v`
Expected: FAIL (route missing).

- [ ] **Step 3: Implement**

Query `ChangeOp` joined to `ChangeSet` for ops whose `item_id` is in the item subtree, group by changeset, order by `created_at desc`, paginate distinct changesets, then load summaries for referenced items + ancestors (reuse `_summary` and `collect_related_items`). Map to DTOs.

- [ ] **Step 4: Run tests**

Run: `cd backend && uv run pytest tests/api/test_item_actions.py -k history -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/api/schemas.py backend/app/services/item_service.py backend/app/api/items.py backend/tests/api/test_item_actions.py
git commit -m "feat(items): add item change history"
```

---

### Task 7: Add provider settings and Emby/notification tests

**Files:**
- Modify: `backend/app/api/schemas.py` (`ProviderConfigUpdateDTO`, `SettingsTestDTO`)
- Modify: `backend/app/api/settings.py`
- Modify: `backend/app/services/emby_service.py`
- Modify: `backend/app/services/notification_service.py`
- Test: `backend/tests/api/test_settings_providers.py` (new)
- Test: `backend/tests/api/test_settings_tests.py` (new)

**Interfaces:**
- `PUT /api/settings/providers` accepts `ProviderConfigUpdateDTO` and returns `ProviderConfigDTO`.
- `POST /api/settings/emby/test` and `POST /api/settings/notifications/test` return `SettingsTestDTO`.
- Credential normalization: TMDB keeps `api_key`/`access_token`; Bangumi maps `access_token` to `token`; empty string keeps, `null` clears.

- [ ] **Step 1: Write failing tests**

- Provider update: set TMDB `api_key`, assert `credentials_configured=true` and masked; send `""`, assert key unchanged; send `null`, assert cleared; set Bangumi `access_token="abc"`, decrypt DB JSON and assert key `token`.
- Emby test: respx mock `GET {base_url}/System/Info` -> 200; assert `ok=true`; 500 -> `ok=false` with message.
- Notification test: respx mock webhook -> 204; assert `ok=true`; unconfigured -> `ok=false`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/api/test_settings_providers.py tests/api/test_settings_tests.py -v`
Expected: FAIL (routes missing).

- [ ] **Step 3: Implement**

Add DTOs; update/create `ProviderConfig` row with encrypted JSON; mask using existing helper. Add emby/notification service test functions using `httpx.AsyncClient` with short timeouts; return `SettingsTestDTO`.

- [ ] **Step 4: Run tests**

Run: `cd backend && uv run pytest tests/api/test_settings_providers.py tests/api/test_settings_tests.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/api/schemas.py backend/app/api/settings.py backend/app/services/emby_service.py backend/app/services/notification_service.py backend/tests/api/test_settings_providers.py backend/tests/api/test_settings_tests.py
git commit -m "feat(settings): add provider updates and connection tests"
```

---

### Task 8: Include item summaries in changesets

**Files:**
- Modify: `backend/app/api/schemas.py` (`ChangeSetDTO`)
- Modify: `backend/app/api/mappers.py` (`changeset_to_dto`)
- Modify: `backend/app/api/changesets.py`
- Modify: `backend/app/services/item_service.py` (`collect_related_items`)
- Test: `backend/tests/api/test_changesets.py`

**Interfaces:**
- `ChangeSetDTO.items: list[ItemSummaryDTO]`.
- `async def collect_related_items(db, item_ids: Sequence[str]) -> list[MediaItem]` returns the referenced items plus all ancestors, deduped.
- `changeset_to_dto(changeset, operations, items=...)` accepts an optional summary list.

- [ ] **Step 1: Write failing test**

Seed a tv + season + episode change set with ops on the show and episode; `GET /api/changesets/{id}` must return `items` containing the tv, season, and episode summaries, and the episode must have `parent_id` pointing at the season (or tv).

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && uv run pytest tests/api/test_changesets.py -k item_summaries -v`
Expected: FAIL (`items` missing).

- [ ] **Step 3: Implement**

In `changesets.py`, load operations first, collect `item_id`s, call `collect_related_items`, build summaries with library counts/metadata, and pass them to `changeset_to_dto`. Keep `ChangeSetSummaryDTO` unchanged.

- [ ] **Step 4: Run test**

Run: `cd backend && uv run pytest tests/api/test_changesets.py -k item_summaries -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/api/schemas.py backend/app/api/mappers.py backend/app/api/changesets.py backend/app/services/item_service.py backend/tests/api/test_changesets.py
git commit -m "feat(changesets): include item summaries"
```

---

### Task 9: Static hosting, OpenAPI, docs

**Files:**
- Modify: `backend/app/main.py`
- Create: `backend/tests/api/test_static.py`
- Modify: `backend/README.md`
- Modify: `backend/tests/contracts/openapi.json`
- Modify: `backend/tests/contracts/test_openapi_snapshot.py`

**Interfaces:**
- If `settings.static_dir / "index.html"` exists, serve `/assets` via `StaticFiles` and return `index.html` for non-API GET paths.
- Unknown `/api/*` paths remain JSON 404.

- [ ] **Step 1: Write failing static test**

```python
def test_spa_fallback_serves_index_and_keeps_api_404(tmp_path):
    static = tmp_path / "static"; static.mkdir()
    (static / "index.html").write_text("<html>spa</html>")
    app = create_app(Settings(data_dir=tmp_path, static_dir=static, secret_key="x"))
    with TestClient(app) as client:
        assert client.get("/").text == "<html>spa</html>"
        assert client.get("/libraries/abc").text == "<html>spa</html>"
        response = client.get("/api/does-not-exist")
        assert response.status_code == 404
        assert response.headers["content-type"].startswith("application/json")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && uv run pytest tests/api/test_static.py -v`
Expected: FAIL (fallback not mounted).

- [ ] **Step 3: Implement static hosting and update artifacts**

- In `create_app`, after routers, mount `/assets` and add the fallback route when index exists.
- Regenerate `tests/contracts/openapi.json` with the same JSON settings as the snapshot test.
- Add the new paths to `test_expected_routes_exist`.
- Update README with frontend build / dev instructions and new endpoints.

- [ ] **Step 4: Run the full backend suite**

Run: `cd backend && uv run ruff check . && uv run mypy app && uv run pytest`
Expected: all green.

- [ ] **Step 5: Commit**

```bash
git add backend/app/main.py backend/tests/api/test_static.py backend/README.md backend/tests/contracts/openapi.json backend/tests/contracts/test_openapi_snapshot.py
git commit -m "feat(server): serve the SPA and document new APIs"
```

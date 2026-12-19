# 删除数据库缓存 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为媒体库和每个剧集 / 电影 / 动漫条目新增「删除数据库缓存」功能，清除本地扫描与匹配记录及人工匹配 override，并让下次识别重新扫描。

**Architecture:** 后端新增 `cache_service`：校验媒体库空闲后，硬删除 `media_items`（依赖 SQLite `ON DELETE CASCADE` 清理子条目、`media_files`、`candidates`）并按 scraper 指纹规则删除 `overrides`；API 暴露 `DELETE /api/libraries/{id}/cache` 与 `DELETE /api/items/{id}/cache`。前端在媒体库菜单、条目卡片菜单和条目详情页加入确认后调用入口。

**Tech Stack:** Python 3.12 / FastAPI / SQLAlchemy async / SQLite；Vue 3 + TypeScript / Pinia / TanStack Query / Vitest。

**Spec:** `docs/superpowers/specs/2026-12-19-db-cache-delete-design.md`

## Global Constraints

- 并发保护返回 `409`，错误码沿用 `LIBRARY_BUSY`（与 changeset service 一致，`message` 区分运行任务或变更单）。
- 两个 DELETE 接口都必须 `Depends(require_csrf)`，未带 CSRF 返回 `403 CSRF_INVALID`。
- 不清除 `provider_cache`、`runs` / `run_logs`、`change_sets` / `change_ops`、`target_artifacts`、`backups`、`settings`，也不触碰端点或磁盘文件。
- 新增路由后必须更新 `backend/tests/contracts/openapi.json`，再运行 `make gen-api`。
- 所有代码注释、界面文案、测试断言字符串使用项目现有的中文习惯；后端测试命令在 `backend/` 下用 `uv run pytest`，前端在 `frontend/` 下用 `npm run test:run`。

## Review Focus

- 同媒体库存在 `queued` / `running` 运行任务或 `applying` 变更单时，清除必须返回 409 且一个条目都不能删。
- `overrides` 指纹必须同时覆盖电影（含视频大小档位）与剧集 / 动漫（不含大小），并在 `parsed_title` 为空时使用 `original_title` / `aliases` / 路径名回退，避免删不到或误删其他作品的 override。
- 删除不得影响其他媒体库、`provider_cache`，也不得级联删除变更单历史；`change_ops.item_id` 与 `runs.scope_item_id` 应置空而不是删除行。
- 删除单集只应删该单集，不得删除所属剧集 / 季；删除顶层剧集删除整个子树。
- 未登录 / 缺 CSRF 的请求不能删除任何记录；不存在的媒体库 / 条目返回 404。

---

### Task 1: 后端清除服务、API 与契约

**Files:**
- Create: `backend/app/services/cache_service.py`
- Modify: `backend/app/api/schemas.py`
- Modify: `backend/app/api/libraries.py`
- Modify: `backend/app/api/items.py`
- Modify: `backend/tests/api/test_libraries.py`
- Modify: `backend/tests/api/test_item_actions.py`
- Modify: `backend/tests/contracts/test_openapi_snapshot.py`
- Regenerate: `backend/tests/contracts/openapi.json`
- Modify: `docs/superpowers/specs/2026-12-19-db-cache-delete-design.md`（把 409 错误码说明更新为 `LIBRARY_BUSY`）

**Interfaces:**
- Consumes: `item_service.collect_subtree(db, item_id)`、`scraper.override_fingerprint(library_id, media_type, title, year, size_bytes=None)`、`ErrorCode.LIBRARY_BUSY`、`ChangeSetStatus.APPLYING`、`RunStatus.QUEUED/RUNNING`。
- Produces:
  - `CacheDeletionResult(deleted_items: int, deleted_overrides: int)`（frozen dataclass）。
  - `async def clear_library_cache(db: AsyncSession, library_id: str) -> CacheDeletionResult`
  - `async def clear_item_cache(db: AsyncSession, item_id: str) -> CacheDeletionResult`
  - `CacheDeleteDTO { deleted_items: int; deleted_overrides: int }`
  - `DELETE /api/libraries/{library_id}/cache` → 200 `CacheDeleteDTO`
  - `DELETE /api/items/{item_id}/cache` → 200 `CacheDeleteDTO`

- [ ] **Step 1: 写失败的 API 测试**

在 `backend/tests/api/test_item_actions.py` 顶部补充导入与测试辅助：

```python
from app.domain.enums import MediaType
from app.pipeline.scraper import override_fingerprint
from tests.api.test_items import _insert_file, _insert_item


def _execute(db_path: Any, statement: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    connection = sqlite3.connect(db_path)
    try:
        cursor = connection.execute(statement, params)
        rows = cursor.fetchall()
        connection.commit()
        return rows
    finally:
        connection.close()


def _insert_candidate(db_path: Any, item_id: str, candidate_id: str = "cand_test") -> None:
    _execute(
        db_path,
        "INSERT INTO candidates (id, item_id, provider, provider_id, score, "
        "feature_json, raw_json, selected, created_at) VALUES (?, ?, 'tmdb', '1', 95, "
        "'{}', '{}', 1, '2026-12-10T00:00:00.000Z')",
        (candidate_id, item_id),
    )


def _insert_override(
    db_path: Any, library_id: str, fingerprint: str, override_id: str = "ovr_test"
) -> None:
    _execute(
        db_path,
        "INSERT INTO overrides (id, library_id, fingerprint, provider, provider_id, "
        "payload_json, created_at, updated_at) VALUES (?, ?, ?, 'tmdb', '1', '{}', "
        "'2026-12-10T00:00:00.000Z', '2026-12-10T00:00:00.000Z')",
        (override_id, library_id, fingerprint),
    )


def _insert_run(
    db_path: Any, library_id: str, *, run_id: str = "run_test",
    status: str = "queued", scope_item_id: str | None = None,
) -> None:
    _execute(
        db_path,
        "INSERT INTO runs (id, library_id, kind, scan_mode, scope_item_id, status, "
        "stats_json, created_at) VALUES (?, ?, 'identify', 'incremental', ?, ?, '{}', "
        "'2026-12-10T00:00:00.000Z')",
        (run_id, library_id, scope_item_id, status),
    )


def _insert_changeset(
    db_path: Any, library_id: str, *, changeset_id: str = "cs_action", status: str = "planned"
) -> None:
    _execute(
        db_path,
        "INSERT INTO change_sets (id, library_id, status, policy, stats_json, created_at) "
        "VALUES (?, ?, ?, 'review_all', '{}', '2026-12-10T00:00:00.000Z')",
        (changeset_id, library_id, status),
    )
```

新增测试：

```python
def test_clear_movie_cache_deletes_files_candidates_and_override(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    movie = _insert_item(
        settings.db_path, library["library_id"], kind="movie",
        path="/Movies/电影 (2024).mkv", title="电影", year=2024,
        status="matched", match_provider="tmdb", match_id="1",
    )
    _insert_file(settings.db_path, movie, "/Movies/电影 (2024).mkv")
    _insert_candidate(settings.db_path, movie)
    fingerprint = override_fingerprint(
        library["library_id"], MediaType.MOVIE, "电影", 2024, 100
    )
    _insert_override(settings.db_path, library["library_id"], fingerprint)
    _execute(
        settings.db_path,
        "INSERT INTO provider_cache (id, provider, cache_kind, query_hash, payload_json, "
        "fetched_at, expires_at) VALUES ('pc_test', 'tmdb', 'search_movie', 'h', '{}', "
        "'2026-12-10T00:00:00.000Z', '2099-01-01T00:00:00.000Z')",
    )

    response = client.delete(f"/api/items/{movie}/cache", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"deleted_items": 1, "deleted_overrides": 1}
    for table in ("media_items", "media_files", "candidates", "overrides"):
        assert _execute(settings.db_path, f"SELECT COUNT(*) FROM {table}")[0][0] == 0
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM provider_cache")[0][0] == 1


def test_clear_tv_cache_cascades_subtree_and_keeps_history_and_others(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    show = _insert_item(
        settings.db_path, library["library_id"], kind="tv",
        path="/Show", title="繁花", year=2023, status="matched",
        match_provider="tmdb", match_id="1",
    )
    season = _insert_item(
        settings.db_path, library["library_id"], kind="season",
        path="/Show/Season 01", parent_id=show, season=1, status="matched",
    )
    episode = _insert_item(
        settings.db_path, library["library_id"], kind="episode",
        path="/Show/Season 01/e01.mkv", parent_id=season, season=1, episode=1,
        status="matched",
    )
    other = _insert_item(
        settings.db_path, library["library_id"], kind="tv",
        path="/Other", title="其他", year=2024, status="matched",
    )
    _insert_file(settings.db_path, episode, "/Show/Season 01/e01.mkv")
    _insert_candidate(settings.db_path, show)
    fingerprint = override_fingerprint(
        library["library_id"], MediaType.TV, "繁花", 2023, None
    )
    other_fingerprint = override_fingerprint(
        library["library_id"], MediaType.TV, "其他", 2024, None
    )
    _insert_override(settings.db_path, library["library_id"], fingerprint, "ovr_show")
    _insert_override(
        settings.db_path, library["library_id"], other_fingerprint, "ovr_other"
    )
    _insert_changeset(settings.db_path, library["library_id"])
    _execute(
        settings.db_path,
        "INSERT INTO change_ops (id, changeset_id, item_id, kind, role, source_path, "
        "target_path, payload_json, status, created_at, updated_at) VALUES "
        "('op_test', 'cs_action', ?, 'move', 'video', '/src.mkv', '/Show', '{}', "
        "'pending', '2026-12-10T00:00:00.000Z', '2026-12-10T00:00:00.000Z')",
        (show,),
    )
    _insert_run(settings.db_path, library["library_id"], scope_item_id=show,
                status="completed")

    response = client.delete(f"/api/items/{show}/cache", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"deleted_items": 3, "deleted_overrides": 1}
    remaining = _execute(
        settings.db_path, "SELECT id FROM media_items ORDER BY id"
    )
    assert [row[0] for row in remaining] == [other]
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM media_files")[0][0] == 0
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM candidates")[0][0] == 0
    assert _execute(
        settings.db_path, "SELECT id FROM overrides ORDER BY id"
    ) == [("ovr_other",)]
    assert _execute(settings.db_path, "SELECT item_id FROM change_ops") == [(None,)]
    assert _execute(settings.db_path, "SELECT scope_item_id FROM runs") == [(None,)]


def test_clear_episode_cache_deletes_only_episode(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    show = _insert_item(
        settings.db_path, library["library_id"], kind="tv",
        path="/Show", title="剧集", status="matched",
    )
    season = _insert_item(
        settings.db_path, library["library_id"], kind="season",
        path="/Show/Season 01", parent_id=show, season=1, status="matched",
    )
    episode = _insert_item(
        settings.db_path, library["library_id"], kind="episode",
        path="/Show/Season 01/e01.mkv", parent_id=season, season=1, episode=1,
        status="matched",
    )

    response = client.delete(f"/api/items/{episode}/cache", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"deleted_items": 1, "deleted_overrides": 0}
    remaining = {row[0] for row in _execute(settings.db_path, "SELECT id FROM media_items")}
    assert remaining == {show, season}


def test_clear_item_cache_rejects_active_run_and_applying_changeset(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    item_id = _insert_item(
        settings.db_path, library["library_id"], kind="movie",
        path="/Movies/movie.mkv", title="电影", status="matched",
    )
    _insert_run(settings.db_path, library["library_id"], status="queued")

    blocked_run = client.delete(f"/api/items/{item_id}/cache", headers=auth_headers)

    assert blocked_run.status_code == 409
    assert blocked_run.json()["code"] == "LIBRARY_BUSY"
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM media_items")[0][0] == 1

    _execute(settings.db_path, "UPDATE runs SET status = 'completed'")
    _insert_changeset(
        settings.db_path, library["library_id"], status="applying"
    )

    blocked_apply = client.delete(f"/api/items/{item_id}/cache", headers=auth_headers)

    assert blocked_apply.status_code == 409
    assert blocked_apply.json()["code"] == "LIBRARY_BUSY"
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM media_items")[0][0] == 1


def test_clear_item_cache_requires_csrf_and_reports_missing(
    client: TestClient, auth_headers: dict[str, str], library: dict[str, str]
) -> None:
    no_csrf = client.delete("/api/items/item_missing/cache")
    assert no_csrf.status_code == 403
    assert no_csrf.json()["code"] == "CSRF_INVALID"

    missing = client.delete("/api/items/item_missing/cache", headers=auth_headers)
    assert missing.status_code == 404
    assert missing.json()["code"] == "NOT_FOUND"
```

在 `backend/tests/api/test_libraries.py` 顶部补充：

```python
import sqlite3

from tests.api.test_items import _insert_file, _insert_item
```

新增测试（使用已有 `_create_library` 与 `library` fixture）：

```python
def test_clear_library_cache_deletes_only_target_library(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    other = _create_library(
        client, auth_headers, library["endpoint_id"],
        name="电影库", root_path="/Movies", media_type="movie",
    )
    show = _insert_item(
        settings.db_path, library["library_id"], kind="tv",
        path="/Show", title="繁花", year=2023, status="matched",
        match_provider="tmdb", match_id="1",
    )
    episode = _insert_item(
        settings.db_path, library["library_id"], kind="episode",
        path="/Show/e01.mkv", parent_id=show, season=1, episode=1, status="matched",
    )
    other_item = _insert_item(
        settings.db_path, other["id"], kind="movie",
        path="/Movies/other.mkv", title="其他电影", status="matched",
    )
    _insert_file(settings.db_path, episode, "/Show/e01.mkv")
    connection = sqlite3.connect(settings.db_path)
    try:
        connection.executemany(
            "INSERT INTO overrides (id, library_id, fingerprint, provider, provider_id, "
            "payload_json, created_at, updated_at) VALUES (?, ?, ?, 'tmdb', '1', '{}', "
            "'2026-12-10T00:00:00.000Z', '2026-12-10T00:00:00.000Z')",
            [
                ("ovr_lib", library["library_id"], "fp_lib"),
                ("ovr_other", other["id"], "fp_other"),
            ],
        )
        connection.execute(
            "INSERT INTO provider_cache (id, provider, cache_kind, query_hash, "
            "payload_json, fetched_at, expires_at) VALUES ('pc_test', 'tmdb', "
            "'search_tv', 'h', '{}', '2026-12-10T00:00:00.000Z', "
            "'2099-01-01T00:00:00.000Z')"
        )
        connection.commit()
    finally:
        connection.close()

    response = client.delete(
        f"/api/libraries/{library['library_id']}/cache", headers=auth_headers
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"deleted_items": 2, "deleted_overrides": 1}
    assert client.get(f"/api/libraries/{library['library_id']}").status_code == 200
    connection = sqlite3.connect(settings.db_path)
    try:
        assert connection.execute(
            "SELECT id FROM media_items ORDER BY id"
        ).fetchall() == [(other_item,)]
        assert connection.execute(
            "SELECT id FROM media_files"
        ).fetchall() == []
        assert connection.execute(
            "SELECT id FROM overrides ORDER BY id"
        ).fetchall() == [("ovr_other",)]
        assert connection.execute(
            "SELECT COUNT(*) FROM provider_cache"
        ).fetchone() == (1,)
    finally:
        connection.close()


def test_clear_library_cache_rejects_busy_and_validates_request(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    item_id = _insert_item(
        settings.db_path, library["library_id"], kind="tv",
        path="/Show", title="剧集", status="matched",
    )
    no_csrf = client.delete(f"/api/libraries/{library['library_id']}/cache")
    assert no_csrf.status_code == 403
    assert no_csrf.json()["code"] == "CSRF_INVALID"

    missing = client.delete("/api/libraries/lib_missing/cache", headers=auth_headers)
    assert missing.status_code == 404

    connection = sqlite3.connect(settings.db_path)
    try:
        connection.execute(
            "INSERT INTO runs (id, library_id, kind, scan_mode, status, stats_json, "
            "created_at) VALUES ('run_test', ?, 'identify', 'incremental', 'running', "
            "'{}', '2026-12-10T00:00:00.000Z')",
            (library["library_id"],),
        )
        connection.commit()
        blocked_run = client.delete(
            f"/api/libraries/{library['library_id']}/cache", headers=auth_headers
        )
        assert blocked_run.status_code == 409
        assert blocked_run.json()["code"] == "LIBRARY_BUSY"

        connection.execute("UPDATE runs SET status = 'completed'")
        connection.execute(
            "INSERT INTO change_sets (id, library_id, status, policy, stats_json, "
            "created_at) VALUES ('cs_test', ?, 'applying', 'review_all', '{}', "
            "'2026-12-10T00:00:00.000Z')",
            (library["library_id"],),
        )
        connection.commit()
        blocked_apply = client.delete(
            f"/api/libraries/{library['library_id']}/cache", headers=auth_headers
        )
        assert blocked_apply.status_code == 409
        assert blocked_apply.json()["code"] == "LIBRARY_BUSY"
        assert connection.execute(
            "SELECT COUNT(*) FROM media_items WHERE id = ?", (item_id,)
        ).fetchone() == (1,)
    finally:
        connection.close()
```

- [ ] **Step 2: 运行新测试确认失败**

Run:
```bash
cd backend && uv run pytest tests/api/test_item_actions.py tests/api/test_libraries.py -k "clear_" -q
```
Expected: FAIL，接口返回 404 / 未定义。

- [ ] **Step 3: 实现 `cache_service` 与 schema**

创建 `backend/app/services/cache_service.py`：

```python
"""Delete local database scan/match records for a library or item subtree."""

from dataclasses import dataclass

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode, NotFoundError
from app.db.models import ChangeSet, Library, MediaFile, MediaItem, Override, Run
from app.domain.enums import ChangeSetStatus, ItemKind, MediaType, RunStatus
from app.pipeline.scraper import override_fingerprint
from app.services.item_service import collect_subtree


@dataclass(frozen=True, slots=True)
class CacheDeletionResult:
    deleted_items: int
    deleted_overrides: int


async def _ensure_library_idle(db: AsyncSession, library_id: str) -> None:
    active_run = await db.scalar(
        select(func.count())
        .select_from(Run)
        .where(
            Run.library_id == library_id,
            Run.status.in_([RunStatus.QUEUED.value, RunStatus.RUNNING.value]),
        )
    )
    if active_run:
        raise AppError(
            code=ErrorCode.LIBRARY_BUSY, message="同一媒体库有运行中的识别任务"
        )
    applying = await db.scalar(
        select(func.count())
        .select_from(ChangeSet)
        .where(
            ChangeSet.library_id == library_id,
            ChangeSet.status == ChangeSetStatus.APPLYING.value,
        )
    )
    if applying:
        raise AppError(
            code=ErrorCode.LIBRARY_BUSY, message="同一媒体库正在应用变更单"
        )


def _override_titles(item: MediaItem) -> list[str]:
    titles: list[str] = []
    if item.parsed_title:
        titles.append(item.parsed_title)
    metadata = item.metadata_json or {}
    original = metadata.get("original_title")
    if isinstance(original, str) and original:
        titles.append(original)
    aliases = metadata.get("aliases")
    if isinstance(aliases, list):
        titles.extend(alias for alias in aliases if isinstance(alias, str))
    if not titles:
        titles.append(item.source_path.rstrip("/").rsplit("/", 1)[-1])
    return list(dict.fromkeys(titles))


async def clear_library_cache(
    db: AsyncSession, library_id: str
) -> CacheDeletionResult:
    library = await db.get(Library, library_id)
    if library is None:
        raise NotFoundError("媒体库不存在")
    await _ensure_library_idle(db, library_id)
    item_count = await db.scalar(
        select(func.count())
        .select_from(MediaItem)
        .where(MediaItem.library_id == library_id)
    )
    overrides = await db.execute(
        delete(Override).where(Override.library_id == library_id)
    )
    await db.execute(delete(MediaItem).where(MediaItem.library_id == library_id))
    await db.commit()
    return CacheDeletionResult(
        deleted_items=int(item_count or 0),
        deleted_overrides=int(overrides.rowcount or 0),
    )


async def clear_item_cache(db: AsyncSession, item_id: str) -> CacheDeletionResult:
    item = await db.get(MediaItem, item_id)
    if item is None:
        raise NotFoundError("条目不存在")
    library = await db.get(Library, item.library_id)
    if library is None:
        raise NotFoundError("媒体库不存在")
    await _ensure_library_idle(db, library.id)

    subtree = await collect_subtree(db, item_id)
    deleted_overrides = 0
    if item.kind in (ItemKind.MOVIE.value, ItemKind.TV.value):
        media_type = (
            MediaType.MOVIE
            if item.kind == ItemKind.MOVIE.value
            else MediaType(library.media_type)
        )
        size_bytes: int | None = None
        if media_type == MediaType.MOVIE:
            size_bytes = await db.scalar(
                select(func.max(MediaFile.size)).where(
                    MediaFile.item_id == item.id, MediaFile.role == "video"
                )
            )
        fingerprints = {
            override_fingerprint(
                library.id, media_type, title, item.year, size_bytes
            )
            for title in _override_titles(item)
        }
        result = await db.execute(
            delete(Override).where(
                Override.library_id == library.id,
                Override.fingerprint.in_(fingerprints),
            )
        )
        deleted_overrides = int(result.rowcount or 0)

    await db.execute(
        delete(MediaItem).where(MediaItem.id.in_([entry.id for entry in subtree]))
    )
    await db.commit()
    return CacheDeletionResult(
        deleted_items=len(subtree),
        deleted_overrides=deleted_overrides,
    )
```

在 `backend/app/api/schemas.py` 的 `LibraryTestDTO` 后新增：

```python
class CacheDeleteDTO(BaseModel):
    deleted_items: int
    deleted_overrides: int
```

在 `backend/app/api/libraries.py` 中导入 `CacheDeleteDTO` 与 `cache_service`，新增路由：

```python
@router.delete("/{library_id}/cache", response_model=CacheDeleteDTO)
async def clear_library_cache(
    library_id: str,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> CacheDeleteDTO:
    result = await cache_service.clear_library_cache(db, library_id)
    return CacheDeleteDTO(
        deleted_items=result.deleted_items,
        deleted_overrides=result.deleted_overrides,
    )
```

在 `backend/app/api/items.py` 中导入 `CacheDeleteDTO` 与 `cache_service`，新增路由：

```python
@router.delete("/{item_id}/cache", response_model=CacheDeleteDTO)
async def clear_item_cache(
    item_id: str,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> CacheDeleteDTO:
    result = await cache_service.clear_item_cache(db, item_id)
    return CacheDeleteDTO(
        deleted_items=result.deleted_items,
        deleted_overrides=result.deleted_overrides,
    )
```

- [ ] **Step 4: 运行新测试确认通过**

Run:
```bash
cd backend && uv run pytest tests/api/test_item_actions.py tests/api/test_libraries.py -q
```
Expected: 全部 PASS（含新增与既有用例）。

- [ ] **Step 5: 更新 OpenAPI 快照与期望路由**

在 `backend/tests/contracts/test_openapi_snapshot.py` 的期望路由集合加入：
`"/api/libraries/{library_id}/cache"` 与 `"/api/items/{item_id}/cache"`。

重新生成快照：

```bash
cd backend && uv run python - <<'PY'
import json
import tempfile
from pathlib import Path

from app.core.config import Settings
from app.main import create_app

app = create_app(
    Settings(
        data_dir=Path(tempfile.mkdtemp()),
        secret_key="snapshot-secret",
        log_level="ERROR",
    )
)
current = json.loads(json.dumps(app.openapi(), ensure_ascii=False, sort_keys=True))
Path("tests/contracts/openapi.json").write_text(
    json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
)
PY
```

- [ ] **Step 6: 运行后端相关测试与 lint**

Run:
```bash
cd backend && uv run pytest tests/api/test_item_actions.py tests/api/test_libraries.py tests/contracts/test_openapi_snapshot.py -q && uv run ruff check . && uv run mypy app
```
Expected: 全部 PASS。

- [ ] **Step 7: 提交**

```bash
git add backend/app/services/cache_service.py backend/app/api/schemas.py \
  backend/app/api/libraries.py backend/app/api/items.py \
  backend/tests/api/test_item_actions.py backend/tests/api/test_libraries.py \
  backend/tests/contracts/test_openapi_snapshot.py backend/tests/contracts/openapi.json \
  docs/superpowers/specs/2026-12-19-db-cache-delete-design.md
git commit -m "feat(api): 新增媒体库与条目数据库缓存删除接口"
```

---

### Task 2: 前端类型、卡片菜单与媒体库 / 条目操作

**Files:**
- Generate: `frontend/src/api/schema.d.ts`（`make gen-api`）
- Modify: `frontend/src/api/types.ts`
- Modify: `frontend/src/components/PosterCard.vue`
- Modify: `frontend/src/components/PosterCard.test.ts`
- Modify: `frontend/src/components/LibraryHeader.vue`
- Modify: `frontend/src/pages/LibraryPage.vue`
- Modify: `frontend/src/pages/HomePage.vue`
- Modify: `frontend/src/pages/ItemPage.vue`

**Interfaces:**
- Consumes: Task 1 的 `CacheDeleteDTO`、`DELETE /api/libraries/{library_id}/cache`、`DELETE /api/items/{item_id}/cache`；`useUiStore.openConfirm`；`queryClient.invalidateQueries`。
- Produces:
  - `PosterCard` 菜单动作 `clearCache`（emit `{ type: 'clearCache', item }`）。
  - `LibraryHeader` emit `clearCache`（点击菜单触发）。
  - `CacheDeleteDTO` 类型别名。

- [ ] **Step 1: 生成类型并登记别名**

Run: `cd frontend && npm run gen:api`
Expected: `frontend/src/api/schema.d.ts` 出现 `CacheDeleteDTO`。

在 `frontend/src/api/types.ts` 的 `LibraryDTO` 行后新增：

```ts
export type CacheDeleteDTO = Schemas['CacheDeleteDTO']
```

- [ ] **Step 2: 写失败的 PosterCard 测试**

在 `frontend/src/components/PosterCard.test.ts` 追加：

```ts
describe('PosterCard actions', () => {
  it('emits clearCache from the more menu', async () => {
    const wrapper = mount(PosterCard, { props: { item: item() } })
    await wrapper.find('button[aria-label^="更多操作"]').trigger('click')
    const button = wrapper
      .findAll('button')
      .find((entry) => entry.text().includes('删除数据库缓存'))
    expect(button).toBeDefined()
    await button!.trigger('click')
    expect(wrapper.emitted('action')?.[0]?.[0]).toEqual({
      type: 'clearCache',
      item: expect.objectContaining({ id: 'item_1' }),
    })
  })
})
```

- [ ] **Step 3: 运行测试确认失败**

Run: `cd frontend && npm run test:run -- src/components/PosterCard.test.ts`
Expected: FAIL，找不到「删除数据库缓存」按钮。

- [ ] **Step 4: 更新卡片与媒体库入口组件**

在 `frontend/src/components/PosterCard.vue` 菜单的「生成变更单」按钮后、分隔线前新增：

```html
<button class="menu-row" type="button" @click="run('clearCache')">
  <Icon name="trash" :size="15" /> 删除数据库缓存
</button>
```

在 `frontend/src/components/LibraryHeader.vue` 的 `defineEmits` 中新增 `clearCache: []`，在「测试连接」按钮后、分隔线前新增：

```html
<button class="menu-row" type="button" @click="moreMenu = false; emit('clearCache')">
  <Icon name="trash" :size="15" /> 删除数据库缓存
</button>
```

- [ ] **Step 5: 接入页面动作与确认框**

在 `frontend/src/pages/LibraryPage.vue`：
- 从 `@/api/types` 导入 `CacheDeleteDTO`，从 `@/lib/item` 导入 `itemTitle`。
- 在 `deleteLibrary` 后新增：

```ts
function clearLibraryCache(): void {
  if (!library.value) return
  ui.openConfirm({
    title: '删除数据库缓存？',
    text: '将删除该媒体库在本地数据库中的条目、文件、匹配候选及人工匹配记录，不会删除端点或磁盘上的媒体文件；下次识别将重新扫描。',
    confirmLabel: '删除缓存',
    danger: true,
    onConfirm: () => {
      void (async () => {
        try {
          const result = await apiRequest<CacheDeleteDTO>(
            `/api/libraries/${libraryId.value}/cache`,
            { method: 'DELETE' },
          )
          await invalidateAll()
          await queryClient.invalidateQueries({ queryKey: ['home-items'] })
          clearSelection()
          ui.pushToast(`已删除 ${result.deleted_items} 个条目的数据库缓存`, 'success')
        } catch (error) {
          ui.pushToast(error instanceof Error ? error.message : '删除数据库缓存失败', 'danger')
        }
      })()
    },
  })
}

function clearItemCache(item: ItemSummaryDTO): void {
  ui.openConfirm({
    title: `删除「${itemTitle(item)}」的数据库缓存？`,
    text: '将删除该条目及其单集在本地数据库中的记录、匹配候选及人工匹配记录，不会删除端点或磁盘上的媒体文件；下次识别将重新扫描。',
    confirmLabel: '删除缓存',
    danger: true,
    onConfirm: () => {
      void (async () => {
        try {
          const result = await apiRequest<CacheDeleteDTO>(
            `/api/items/${item.id}/cache`,
            { method: 'DELETE' },
          )
          await invalidateAll()
          await queryClient.invalidateQueries({ queryKey: ['home-items'] })
          ui.pushToast(`已删除 ${result.deleted_items} 个条目的数据库缓存`, 'success')
        } catch (error) {
          ui.pushToast(error instanceof Error ? error.message : '删除数据库缓存失败', 'danger')
        }
      })()
    },
  })
}
```

- 在 `handleAction` 中加入 `else if (type === 'clearCache') clearItemCache(item)`。
- 模板中 `<LibraryHeader ... />` 增加 `@clear-cache="clearLibraryCache"`。

在 `frontend/src/pages/HomePage.vue`：
- 从 `@/api/types` 导入 `CacheDeleteDTO`。
- 新增与上面相同逻辑的 `clearItemCache(item)`（失效 `['items']`、`['libraries']`、`['home-items']`）。
- 在 `handleAction` 中加入 `else if (type === 'clearCache') clearItemCache(item)`。

在 `frontend/src/pages/ItemPage.vue`：
- 从 `@/api/types` 导入 `CacheDeleteDTO`。
- 在 `toggleIgnore` 后新增：

```ts
function clearItemCache(): void {
  const current = item.value
  if (!current) return
  ui.openConfirm({
    title: `删除「${itemTitle(current)}」的数据库缓存？`,
    text: '将删除该条目及其单集在本地数据库中的记录、匹配候选及人工匹配记录，不会删除端点或磁盘上的媒体文件；下次识别将重新扫描。',
    confirmLabel: '删除缓存',
    danger: true,
    onConfirm: () => {
      void (async () => {
        try {
          const result = await apiRequest<CacheDeleteDTO>(
            `/api/items/${current.id}/cache`,
            { method: 'DELETE' },
          )
          await invalidateItem()
          await queryClient.invalidateQueries({ queryKey: ['home-items'] })
          ui.pushToast(`已删除 ${result.deleted_items} 个条目的数据库缓存`, 'success')
          await router.push({
            name: 'library',
            params: { libraryId: current.library_id },
          })
        } catch (error) {
          ui.pushToast(error instanceof Error ? error.message : '删除数据库缓存失败', 'danger')
        }
      })()
    },
  })
}
```

- 在条目操作按钮区（忽略条目按钮后）新增：

```html
<button
  v-if="item.kind === 'movie' || item.kind === 'tv'"
  class="btn btn-outline btn-sm text-error"
  type="button"
  @click="clearItemCache"
>
  <Icon name="trash" :size="16" /> 删除数据库缓存
</button>
```

- [ ] **Step 6: 运行测试与类型检查**

Run:
```bash
cd frontend && npm run test:run -- src/components/PosterCard.test.ts && npm run typecheck
```
Expected: 测试 PASS，`vue-tsc` 无错误。

- [ ] **Step 7: 提交**

```bash
git add frontend/src/api/schema.d.ts frontend/src/api/types.ts \
  frontend/src/components/PosterCard.vue frontend/src/components/PosterCard.test.ts \
  frontend/src/components/LibraryHeader.vue frontend/src/pages/LibraryPage.vue \
  frontend/src/pages/HomePage.vue frontend/src/pages/ItemPage.vue
git commit -m "feat(ui): 媒体库与条目卡片支持删除数据库缓存"
```

---

### Task 3: 全量验证

**Files:** 无新增文件。

- [ ] **Step 1: 运行后端全量测试与 lint**

Run:
```bash
cd backend && uv run pytest -q && uv run ruff check . && uv run mypy app
```
Expected: 全部 PASS。

- [ ] **Step 2: 运行前端全量测试与类型检查**

Run:
```bash
cd frontend && npm run test:run && npm run typecheck
```
Expected: 全部 PASS。

- [ ] **Step 3: 检查工作区**

Run: `git status --short`
Expected: 仅包含本次 spec / plan 文档的未跟踪或待提交状态（如已按 Task 1 提交，则为干净工作区）。

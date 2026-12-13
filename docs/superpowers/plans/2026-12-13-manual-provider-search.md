# 手动匹配：按关键词搜索数据源 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在手动匹配弹窗中加入关键词搜索，让用户能从已配置的 TMDB / Bangumi 数据源找到条目并完成匹配。

**Architecture:** 后端新增只读 `GET /api/items/{item_id}/search`，复用 `ScrapeProvider.search` 与现有 Provider 构建/缓存/限流；前端新增 `useProviderSearch` composable 持有搜索状态，`MatchModal` 负责搜索表单与结果展示，`ItemPage` 把选择结果交给现有 `POST /match`。

**Tech Stack:** FastAPI、SQLAlchemy async、pytest、Vue 3 `<script setup>`、TypeScript、Vitest、daisyUI。

**Spec:** `docs/superpowers/specs/2026-12-13-manual-provider-search-design.md`

## Global Constraints

- 后端命令统一 `cd backend && uv run …`；前端命令统一 `cd frontend && npm …`（不要用 pnpm/yarn）。
- 未获得用户明确指示前不要执行 `git commit`。
- `backend/tests/contracts/openapi.json` 是前端类型唯一来源：先更新快照，再 `make gen-api`。
- 搜索是只读操作：GET + `require_user`，不加 CSRF；写操作仍走 `require_csrf`。
- Provider 必须通过 `build_providers(...)` 构建并在 `finally` 中 `close_providers(...)`，前端不得直连数据源。
- UI 文案使用中文，沿用现有 daisyUI class 与组件风格；不做无关重构或全文件格式化。

## Review Focus

- 关键词只有空白字符：必须 422，而不是返回 200 空列表。
- Provider 重复返回同一 `(provider, provider_id)`：结果里只能出现一次。
- 关键词含中文、空格、`&`：去首尾空白后原样提交；URL 编码由 `apiRequest` 的 `query` 参数负责。
- 搜索进行中切换条目：旧请求的结果不得覆盖新条目的搜索状态。
- 所有 Provider 都失败：返回 502 且 message 含失败原因；部分失败仍返回 200 和已成功的结果。

---

### Task 1: 后端搜索接口

**Files:**
- Modify: `backend/app/api/schemas.py`（在 `CandidateDTO` 后新增 DTO）
- Modify: `backend/app/api/items.py`（新增路由与映射函数）
- Modify: `backend/tests/api/test_items.py`
- Modify: `backend/tests/contracts/test_openapi_snapshot.py`（期望路由集合）
- Modify: `backend/tests/contracts/openapi.json`（重新生成）

**Interfaces:**
- Consumes: `ScrapeProvider.search`、`ScrapeQuery`、`CandidateData`（`app/providers/base.py`）；`build_providers` / `close_providers`（`app/providers/registry.py`）；`item_service.top_item`；`ProviderError`（`app/core/errors.py`）；`MediaType`（`app/domain/enums.py`）。
- Produces:
  - `ProviderSearchResultDTO`：字段 `provider: ProviderNameLiteral`、`provider_id: str`、`title: str`、`original_title: str | None`、`year: int | None`、`media_type: MediaTypeLiteral`、`overview: str | None`、`poster_url: str | None`、`rating: float | None`。
  - `GET /api/items/{item_id}/search?q=…` → `list[ProviderSearchResultDTO]`。

- [ ] **Step 1: 写失败测试**

在 `backend/tests/api/test_items.py` 顶部把 provider 导入改为：

```python
from app.core.errors import ProviderError
from app.providers.base import CandidateData, EpisodeMeta, Metadata, SeasonMetadata
```

在 `FakeProvider` 之后新增测试替身与测试：

```python
class RecordingProvider:
    name: ClassVar[str] = "tmdb"
    supported_types: ClassVar[set[MediaType]] = {
        MediaType.MOVIE,
        MediaType.TV,
        MediaType.ANIME,
    }

    def __init__(
        self,
        *,
        name: str = "tmdb",
        results: list[CandidateData] | None = None,
        error: str | None = None,
        supported: set[MediaType] | None = None,
    ) -> None:
        self.name = name
        self.results = results or []
        self.error = error
        if supported is not None:
            self.supported_types = supported
        self.queries: list[Any] = []

    async def search(self, query: Any) -> list[CandidateData]:
        self.queries.append(query)
        if self.error is not None:
            raise ProviderError(self.error)
        return list(self.results)


def _candidate(
    *,
    provider: str = "tmdb",
    provider_id: str = "7",
    title: str = "繁花",
) -> CandidateData:
    return CandidateData(
        provider=provider,
        provider_id=provider_id,
        title=title,
        original_title="Blossoms",
        year=2023,
        media_type=MediaType.TV,
        overview="上海往事",
        poster_url=None,
        rating=8.5,
    )


def _patch_providers(
    monkeypatch: pytest.MonkeyPatch, providers: dict[str, Any]
) -> None:
    import app.api.items as items_module

    async def fake_build(db: Any, cipher: Any) -> dict[str, Any]:
        return providers

    async def fake_close(entries: Any) -> None:
        return None

    monkeypatch.setattr(items_module, "build_providers", fake_build)
    monkeypatch.setattr(items_module, "close_providers", fake_close)


def test_search_merges_providers_for_tv_item(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/SearchShow",
        title="繁花",
        year=2023,
        status="needs_review",
    )
    tmdb = RecordingProvider(results=[_candidate()])
    bangumi = RecordingProvider(
        name="bangumi",
        results=[_candidate(provider="bangumi", provider_id="9", title="繁花 动画")],
    )
    _patch_providers(monkeypatch, {"tmdb": tmdb, "bangumi": bangumi})

    response = client.get(f"/api/items/{item_id}/search", params={"q": " 繁花 "})

    assert response.status_code == 200
    assert [
        (entry["provider"], entry["provider_id"], entry["title"])
        for entry in response.json()
    ] == [
        ("tmdb", "7", "繁花"),
        ("bangumi", "9", "繁花 动画"),
    ]
    assert tmdb.queries[0].titles == ("繁花",)
    assert tmdb.queries[0].media_type == MediaType.TV
    assert bangumi.queries[0].titles == ("繁花",)


def test_search_uses_movie_media_type_for_movie_items(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="movie",
        path="/SearchMovie",
        title="繁花",
        year=2023,
    )
    tmdb = RecordingProvider()
    _patch_providers(monkeypatch, {"tmdb": tmdb})

    response = client.get(f"/api/items/{item_id}/search", params={"q": "繁花"})

    assert response.status_code == 200
    assert tmdb.queries[0].media_type == MediaType.MOVIE


def test_search_deduplicates_same_provider_id(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/SearchShow",
        title="繁花",
    )
    tmdb = RecordingProvider(results=[_candidate(), _candidate()])
    _patch_providers(monkeypatch, {"tmdb": tmdb})

    response = client.get(f"/api/items/{item_id}/search", params={"q": "繁花"})

    assert response.status_code == 200
    assert len(response.json()) == 1


def test_search_skips_providers_that_do_not_support_media_type(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/SearchShow",
        title="繁花",
    )
    tmdb = RecordingProvider(results=[_candidate()])
    movies_only = RecordingProvider(name="bangumi", supported={MediaType.MOVIE})
    _patch_providers(monkeypatch, {"tmdb": tmdb, "bangumi": movies_only})

    response = client.get(f"/api/items/{item_id}/search", params={"q": "繁花"})

    assert response.status_code == 200
    assert [entry["provider"] for entry in response.json()] == ["tmdb"]
    assert movies_only.queries == []


def test_search_returns_results_when_one_provider_fails(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/SearchShow",
        title="繁花",
    )
    tmdb = RecordingProvider(results=[_candidate()])
    bangumi = RecordingProvider(name="bangumi", error="Bangumi 限流")
    _patch_providers(monkeypatch, {"tmdb": tmdb, "bangumi": bangumi})

    response = client.get(f"/api/items/{item_id}/search", params={"q": "繁花"})

    assert response.status_code == 200
    assert [entry["provider"] for entry in response.json()] == ["tmdb"]


def test_search_reports_error_when_all_providers_fail(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/SearchShow",
        title="繁花",
    )
    _patch_providers(
        monkeypatch,
        {"tmdb": RecordingProvider(error="TMDB 限流")},
    )

    response = client.get(f"/api/items/{item_id}/search", params={"q": "繁花"})

    assert response.status_code == 502
    assert response.json()["code"] == "PROVIDER_UNAVAILABLE"
    assert "TMDB 限流" in response.json()["message"]


def test_search_rejects_blank_keyword(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/SearchShow",
        title="繁花",
    )
    _patch_providers(monkeypatch, {"tmdb": RecordingProvider()})

    response = client.get(f"/api/items/{item_id}/search", params={"q": "   "})

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_search_rejects_non_top_level_item(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    season_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="season",
        path="/SearchShow/Season 01",
        season=1,
    )
    _patch_providers(monkeypatch, {"tmdb": RecordingProvider()})

    response = client.get(f"/api/items/{season_id}/search", params={"q": "繁花"})

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_search_requires_a_configured_provider(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/SearchShow",
        title="繁花",
    )
    _patch_providers(monkeypatch, {})

    response = client.get(f"/api/items/{item_id}/search", params={"q": "繁花"})

    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"
    assert response.json()["message"] == "Provider 未配置"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/api/test_items.py -k search -q`
Expected: FAIL（`AttributeError` / 404，因为路由尚不存在）

- [ ] **Step 3: 新增 DTO**

在 `backend/app/api/schemas.py` 的 `CandidateDTO` 之后新增：

```python
class ProviderSearchResultDTO(BaseModel):
    provider: ProviderNameLiteral
    provider_id: str
    title: str
    original_title: str | None
    year: int | None
    media_type: MediaTypeLiteral
    overview: str | None
    poster_url: str | None
    rating: float | None
```

- [ ] **Step 4: 实现路由与映射**

`backend/app/api/items.py`：

- 补充导入：`CandidateData, ScrapeQuery`（`app.providers.base`）、`ProviderError`（`app/core/errors`）、`MediaType`（`app.domain.enums`）、`ProviderSearchResultDTO, MediaTypeLiteral`（`app.api.schemas`）。
- 在 `_candidate_dto` 后新增：

```python
def _search_result_dto(result: CandidateData) -> ProviderSearchResultDTO:
    return ProviderSearchResultDTO(
        provider=cast(ProviderNameLiteral, result.provider),
        provider_id=result.provider_id,
        title=result.title,
        original_title=result.original_title,
        year=result.year,
        media_type=cast(MediaTypeLiteral, result.media_type.value),
        overview=result.overview,
        poster_url=result.poster_url,
        rating=result.rating,
    )
```

- 新增路由，签名固定为：

```python
@router.get("/{item_id}/search", response_model=list[ProviderSearchResultDTO])
async def search_item(
    item_id: str,
    request: Request,
    q: str = Query(min_length=1, max_length=100),
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> list[ProviderSearchResultDTO]:
```

函数体逻辑（按顺序）：

1. `item = await _get_item(db, item_id)`；`top = await item_service.top_item(db, item)`；`top.kind` 不是 `ItemKind.MOVIE.value` / `ItemKind.TV.value` → `raise ValidationError("只能对 movie / tv 条目搜索")`。
2. `library = await _get_library(db, top.library_id)`；`media_type = MediaType.MOVIE if top.kind == ItemKind.MOVIE.value else MediaType(library.media_type)`。
3. `keyword = q.strip()`；为空 → `raise ValidationError("搜索关键词不能为空")`。
4. 取 `secret = getattr(request.app.state, "secret_key", None)`；为空 → `raise AppError(code=ErrorCode.SECRET_KEY_MISSING)`。
5. `providers = await build_providers(request.app.state.database, SecretCipher(secret))`，整体放在 `try/finally` 中，`finally` 调 `await close_providers(providers)`。
6. Provider 顺序：`priority = list(library.provider_priority_json or [])`，先按 priority 取 `providers[name]`，再把不在 priority 里的按 `providers.items()` 顺序追加；过滤 `media_type in provider.supported_types`。过滤后为空 → `raise NotFoundError("Provider 未配置")`。
7. 顺序查询每个 Provider：`await provider.search(ScrapeQuery(titles=(keyword,), year=None, media_type=media_type))`。`except ProviderError as exc` 时把 `f"{provider.name}: {exc.message}"` 记入 `errors` 并继续；成功一次就把 `succeeded` 加一（即使返回空列表也算成功）。
8. `succeeded == 0 and errors` → `raise ProviderError("；".join(errors))`。
9. 按 `(result.provider, result.provider_id)` 去重后返回 `[_search_result_dto(result) for result in results]`。

- [ ] **Step 5: 更新 OpenAPI 快照与期望路由**

在 `backend/tests/contracts/test_openapi_snapshot.py` 的期望路由集合中加入 `"/api/items/{item_id}/search"`。

在 `backend/` 下重新生成快照：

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

- [ ] **Step 6: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/api/test_items.py tests/contracts/test_openapi_snapshot.py -q`
Expected: 全部 PASS

---

### Task 2: 前端类型与搜索状态 composable

**Files:**
- Modify: `frontend/src/api/types.ts`
- Generate: `frontend/src/api/schema.d.ts`（`make gen-api`）
- Create: `frontend/src/composables/useProviderSearch.ts`
- Test: `frontend/src/composables/useProviderSearch.test.ts`

**Interfaces:**
- Consumes: `apiRequest`（`@/api/client`）；`ProviderSearchResultDTO`、`MatchChoice`（`@/api/types`）。
- Produces: `useProviderSearch(itemId: Ref<string> | ComputedRef<string>)`，返回 `{ results: ShallowRef<ProviderSearchResultDTO[]>, searching: ShallowRef<boolean>, error: ShallowRef<string | null>, query: ShallowRef<string | null>, search(raw: string): Promise<void>, reset(): void }`。

- [ ] **Step 1: 生成类型并登记别名**

Run: `cd frontend && npm run gen:api`
Expected: `frontend/src/api/schema.d.ts` 出现 `ProviderSearchResultDTO`。

在 `frontend/src/api/types.ts` 的 `CandidateDTO` 行后新增：

```ts
export type ProviderSearchResultDTO = Schemas['ProviderSearchResultDTO']
export type MatchChoice = Pick<CandidateDTO, 'provider' | 'provider_id' | 'title'>
```

- [ ] **Step 2: 写失败测试**

创建 `frontend/src/composables/useProviderSearch.test.ts`：

```ts
import { describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'

vi.mock('@/api/client', () => ({ apiRequest: vi.fn() }))

import { apiRequest } from '@/api/client'
import type { ProviderSearchResultDTO } from '@/api/types'
import { useProviderSearch } from '@/composables/useProviderSearch'

const result: ProviderSearchResultDTO = {
  provider: 'tmdb',
  provider_id: '7',
  title: '繁花',
  original_title: 'Blossoms',
  year: 2023,
  media_type: 'tv',
  overview: '上海往事',
  poster_url: null,
  rating: 8.5,
}

describe('useProviderSearch', () => {
  it('trims the keyword and loads provider results', async () => {
    vi.mocked(apiRequest).mockResolvedValueOnce([result] as never)
    const search = useProviderSearch(ref('item_1'))

    await search.search('  繁花 & 上海 ')

    expect(apiRequest).toHaveBeenCalledWith('/api/items/item_1/search', {
      query: { q: '繁花 & 上海' },
    })
    expect(search.query.value).toBe('繁花 & 上海')
    expect(search.results.value).toEqual([result])
    expect(search.error.value).toBeNull()
    expect(search.searching.value).toBe(false)
  })

  it('ignores a blank keyword', async () => {
    const search = useProviderSearch(ref('item_1'))

    await search.search('   ')

    expect(apiRequest).not.toHaveBeenCalled()
  })

  it('exposes the API error message', async () => {
    vi.mocked(apiRequest).mockRejectedValueOnce(new Error('服务不可用'))
    const search = useProviderSearch(ref('item_1'))

    await search.search('繁花')

    expect(search.error.value).toBe('服务不可用')
    expect(search.results.value).toEqual([])
  })

  it('resets all search state', async () => {
    vi.mocked(apiRequest).mockResolvedValueOnce([result] as never)
    const search = useProviderSearch(ref('item_1'))
    await search.search('繁花')

    search.reset()

    expect(search.query.value).toBeNull()
    expect(search.results.value).toEqual([])
    expect(search.error.value).toBeNull()
    expect(search.searching.value).toBe(false)
  })

  it('ignores a stale response after a newer search starts', async () => {
    let resolveFirst: (value: ProviderSearchResultDTO[]) => void = () => {}
    const first = new Promise<ProviderSearchResultDTO[]>((resolve) => {
      resolveFirst = resolve
    })
    vi.mocked(apiRequest)
      .mockReturnValueOnce(first as never)
      .mockResolvedValueOnce([] as never)
    const search = useProviderSearch(ref('item_1'))

    void search.search('旧关键词')
    await search.search('新关键词')
    resolveFirst([result])
    await first
    await Promise.resolve()

    expect(search.query.value).toBe('新关键词')
    expect(search.results.value).toEqual([])
  })
})
```

- [ ] **Step 3: 运行测试确认失败**

Run: `cd frontend && npm run test:run -- src/composables/useProviderSearch.test.ts`
Expected: FAIL（找不到 `@/composables/useProviderSearch`）

- [ ] **Step 4: 实现 composable**

创建 `frontend/src/composables/useProviderSearch.ts`，要点：

- 每次 `search` 先 `trim`；空字符串直接返回，不发请求、不改状态。
- 用递增的 `latest` token 标记请求；只有最新 token 的响应可以写 `results` / `error` / `searching`。
- 发请求前：`query = trimmed`、`searching = true`、`error = null`、`results = []`。
- 请求：`apiRequest<ProviderSearchResultDTO[]>(\`/api/items/${itemId.value}/search\`, { query: { q: trimmed } })`。
- 失败时 `error = err instanceof Error ? err.message : '搜索失败'`。
- `reset()` 递增 token 并清空四个状态。

- [ ] **Step 5: 运行测试确认通过**

Run: `cd frontend && npm run test:run -- src/composables/useProviderSearch.test.ts`
Expected: 5 个测试全部 PASS

---

### Task 3: MatchModal 搜索界面

**Files:**
- Modify: `frontend/src/components/MatchModal.vue`
- Create: `frontend/src/components/MatchModal.test.ts`

**Interfaces:**
- Consumes: `CandidateDTO`、`ItemDetailDTO`、`ProviderSearchResultDTO`、`MatchChoice`（`@/api/types`）；`CandidateCard`。
- Produces:
  - Props：`searchResults: ProviderSearchResultDTO[]`、`searching: boolean`、`searchError: string | null`、`searchQuery: string | null`（`item` 与 `candidates` 保持原样）。
  - Emits：`search: [query: string]`；`choose: [choice: MatchChoice]`。

- [ ] **Step 1: 写失败测试**

创建 `frontend/src/components/MatchModal.test.ts`：

```ts
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import type {
  CandidateDTO,
  ItemDetailDTO,
  ProviderSearchResultDTO,
} from '@/api/types'
import MatchModal from './MatchModal.vue'

type ModalProps = {
  open: boolean
  item: ItemDetailDTO | null
  candidates: CandidateDTO[]
  searchResults: ProviderSearchResultDTO[]
  searching: boolean
  searchError: string | null
  searchQuery: string | null
}

const result: ProviderSearchResultDTO = {
  provider: 'tmdb',
  provider_id: '7',
  title: '繁花',
  original_title: 'Blossoms',
  year: 2023,
  media_type: 'tv',
  overview: '上海往事',
  poster_url: null,
  rating: 8.5,
}

function mountModal(overrides: Partial<ModalProps> = {}) {
  return mount(MatchModal, {
    props: {
      open: true,
      item: null,
      candidates: [],
      searchResults: [],
      searching: false,
      searchError: null,
      searchQuery: null,
      ...overrides,
    },
    global: { stubs: { Teleport: true } },
  })
}

describe('MatchModal', () => {
  it('emits the trimmed keyword on submit', async () => {
    const wrapper = mountModal()
    await wrapper.find('input[aria-label="搜索片名"]').setValue('  繁花  ')

    await wrapper.find('form[role="search"]').trigger('submit')

    expect(wrapper.emitted('search')).toEqual([['繁花']])
  })

  it('does not emit a blank keyword', async () => {
    const wrapper = mountModal()
    await wrapper.find('input[aria-label="搜索片名"]').setValue('   ')

    await wrapper.find('form[role="search"]').trigger('submit')

    expect(wrapper.emitted('search')).toBeUndefined()
  })

  it('renders search results and emits the chosen one', async () => {
    const wrapper = mountModal({ searchResults: [result], searchQuery: '繁花' })
    const choose = wrapper
      .findAll('button')
      .find((button) => button.text() === '设为匹配')

    await choose?.trigger('click')

    expect(wrapper.emitted('choose')?.[0]?.[0]).toMatchObject({
      provider: 'tmdb',
      provider_id: '7',
      title: '繁花',
    })
  })

  it('renders the search error as an alert', () => {
    const wrapper = mountModal({ searchError: 'TMDB 限流' })

    expect(wrapper.find('[role="alert"]').text()).toContain('TMDB 限流')
  })

  it('points to manual search when there are no candidates', () => {
    const wrapper = mountModal()

    expect(wrapper.text()).toContain('输入片名')
  })
})
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd frontend && npm run test:run -- src/components/MatchModal.test.ts`
Expected: FAIL（props / 搜索表单不存在）

- [ ] **Step 3: 实现弹窗**

修改 `frontend/src/components/MatchModal.vue`：

- `defineProps` 改为 `const props = defineProps<...>()`，加入四个新 props。
- 从 `@/api/types` 导入 `MatchChoice`（Task 2 已定义），`defineEmits` 改为 `{ close: []; search: [query: string]; choose: [choice: MatchChoice] }`。
- 本地状态：`const keyword = shallowRef('')`；`watch(() => props.open, (open) => { if (!open) keyword.value = '' })`。
- 提交函数：trim 后为空或 `props.searching` 时直接返回；否则 `emit('search', value)`。
- 模板在现有候选区之前依次加：
  1. `<form role="search" @submit.prevent="submit">`，内含 `<input v-model="keyword" aria-label="搜索片名" type="search" placeholder="输入片名，从数据源搜索">` 与提交按钮；按钮文案 `searching ? '搜索中…' : '搜索'`，`:disabled="searching || !keyword.trim()"`。
  2. `searchError` → `<p role="alert">`；否则 `searchQuery && !searching && !searchResults.length` → “没有找到匹配条目，换个关键词试试。”
  3. `searchResults` 列表：每项含海报缩略图（`poster_url` 有则 `<img>`，否则标题首字渐变块）、标题、`年份 · 来源 · #provider_id`、两行简介、`设为匹配` 按钮（`@click="emit('choose', result)"`）；`:key="\`${result.provider}:${result.provider_id}\`"`。
- 候选区：`candidates.length` 时保留原 `CandidateCard` 列表；无候选且未搜索（`!searchQuery`）时提示“当前条目没有自动候选。可以在上方输入片名手动搜索，或先运行识别 / 重新刮削。”

- [ ] **Step 4: 运行测试确认通过**

Run: `cd frontend && npm run test:run -- src/components/MatchModal.test.ts`
Expected: 5 个测试全部 PASS

---

### Task 4: ItemPage 接线

**Files:**
- Modify: `frontend/src/pages/ItemPage.vue`

**Interfaces:**
- Consumes: `useProviderSearch`（Task 2）；`MatchModal` props/emits（Task 3）；`POST /api/items/{item_id}/match`。
- Produces: 无（页面级接线）。

- [ ] **Step 1: 接线 ItemPage**

修改 `frontend/src/pages/ItemPage.vue`：

- 导入 `ProviderSearchResultDTO`、`MatchChoice`（`@/api/types`）与 `useProviderSearch`。
- 在 `topId` 定义之后：

```ts
const {
  results: searchResults,
  searching,
  error: searchError,
  query: searchQuery,
  search: runSearch,
  reset: resetSearch,
} = useProviderSearch(topId)
```

- `chooseCandidate(choice: CandidateDTO | ProviderSearchResultDTO)`：请求体改用 `choice.provider` / `choice.provider_id`；成功后额外调用 `resetSearch()`。
- 新增 `openMatch()`：先 `resetSearch()` 再 `matchOpen.value = true`；把「手动匹配」按钮的 `@click="matchOpen = true"` 改为 `@click="openMatch"`。
- 新增 `closeMatch()`：`matchOpen.value = false` 后 `resetSearch()`；`MatchModal` 的 `@close` 改用它。
- 现有 `watch(itemId, …)` 中加入 `resetSearch()`。
- 模板绑定：

```html
<MatchModal
  :open="matchOpen"
  :item="top"
  :candidates="candidates"
  :search-results="searchResults"
  :searching="searching"
  :search-error="searchError"
  :search-query="searchQuery"
  @close="closeMatch"
  @search="runSearch"
  @choose="chooseCandidate"
/>
```

- 删除不再使用的本地导入（如有）。

- [ ] **Step 2: 类型检查与前端测试**

Run: `cd frontend && npm run typecheck && npm run test:run`
Expected: 类型检查无错误；全部 Vitest PASS

- [ ] **Step 3: 浏览器冒烟**

启动 `make dev`，找一个无候选的 `needs_review` 剧集：详情 → 手动匹配 → 输入中文片名 → 搜索 → 选择结果 → 条目变为已匹配；再确认原有候选选择仍然可用。

---

### Task 5: 全量验证

**Files:** 无（验证门禁）

- [ ] **Step 1: 后端全量与 lint**

Run: `cd backend && uv run pytest && uv run ruff check . && uv run mypy app`
Expected: 全部通过

- [ ] **Step 2: 前端全量与类型检查**

Run: `cd frontend && npm run test:run && npm run typecheck`
Expected: 全部通过

- [ ] **Step 3: 确认生成物已更新**

Run: `cd /home/billy/Projects/media_spider && git status --short`
Expected: 除会话开始前已有的 4 个修改文件（`planner.py`、`scraper.py` 与两个集成测试）外，只新增本计划涉及的后端 5 个、前端 5 个文件；无格式化噪声。

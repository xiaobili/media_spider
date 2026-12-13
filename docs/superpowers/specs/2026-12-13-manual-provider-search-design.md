# 手动匹配：按关键词搜索数据源

> 日期：2026-12-13
> 状态：待确认
> 关联：`backend/app/api/items.py`、`backend/app/pipeline/scraper.py`、`backend/app/providers/*`、`frontend/src/components/MatchModal.vue`、`frontend/src/pages/ItemPage.vue`
> 决策：新增同步搜索接口，弹窗内实时查询；不新增异步任务，不落库候选

---

## 1. 意图与目标

自动刮削没有匹配到数据时，条目详情里的「手动匹配」弹窗目前是空的，只提示「请先运行识别或重新刮削」，用户没有任何补救入口。希望在这个弹窗里直接输入片名，从已配置的数据源搜索，选中正确条目后完成匹配。

成功标准：

1. 在电影/剧集详情页打开「手动匹配」，可以输入关键词并搜索。
2. 搜索结果展示标题、年份、来源与简介，点击「设为匹配」后走现有匹配流程。
3. 匹配成功后条目状态、元数据、override 与现在从候选里选择完全一致。
4. 搜索失败或没有结果时给出可读提示，不破坏原有候选列表。
5. 原有候选选择路径不变。

### 非目标

- 不支持按年份、数据源筛选，也不做分页；数据源默认返回的第一页足够。
- 不把搜索结果写入 `candidates` 表。
- 不支持对季/集单独搜索（与现有限制一致，只对 movie / tv 顶层条目开放）。
- 不支持直接输入 TMDB ID 或链接。
- 不改变自动刮削的搜索、评分与阈值逻辑。

### 反目标

- 不把 Provider 凭据暴露给前端，也不让前端直连 TMDB / Bangumi。
- 不绕过后端已有的限流、熔断与 7 天 Provider 缓存。

## 2. 现状与约束

- `POST /api/items/{item_id}/match` 已支持按 `provider + provider_id` 抓取完整元数据、分发季集、写入 override；缺的只是「按关键词找到 provider_id」的入口。
- `ScrapeProvider.search(ScrapeQuery)` 已实现：TMDB 走 `search/movie` / `search/tv`，Bangumi 走 `/v0/search/subjects`；结果类型为 `CandidateData`，并复用 `provider_cache`。
- `MatchModal.vue` 是纯展示组件，只渲染 `ItemDetailDTO.candidates`；选择后由 `ItemPage.vue` 调用 `/match`。
- 详情接口只对顶层条目挂候选；季/集通过父级进入顶层详情。
- 读接口用 `require_user`；写接口用 `require_csrf`。搜索是只读操作，走 GET。
- Provider 由 `build_providers(database, SecretCipher(secret))` 构建，需要 `request.app.state.secret_key` 与 `app.state.database`；调用后必须 `close_providers`。
- OpenAPI 快照 `backend/tests/contracts/openapi.json` 是前端类型的唯一来源；新增路由与 DTO 后必须更新快照并运行 `make gen-api`。
- 限流：TMDB 4 并发 / 0.25 秒间隔，Bangumi 1 并发 / 1 秒间隔；两个 Provider 顺序查询最坏约 1.3 秒。

## 3. 方案

**A. 同步搜索接口（采用）**：新增 `GET /api/items/{item_id}/search?q=…`，按条目的媒体类型调用所有已配置 Provider 的 `search`，合并结果返回；弹窗内实时展示。

**B. 异步搜索任务**：复用 run / SSE，把搜索做成一次短任务。需要任务状态、轮询或事件流，交互明显变慢，为一个同步即可完成的查询引入整套运行机制，不划算。

**C. 前端直连数据源**：浏览器直接请求 TMDB。会暴露 API key，绕过服务端限流/缓存，还要处理 CORS，排除。

选 A：接口面最小，复用现有 Provider 抽象与缓存，交互即时。结果不落库，选中后仍由现有 `/match` 负责落库与 override，职责不重叠。

## 4. 设计

### 后端

**DTO**（`backend/app/api/schemas.py`）：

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

**路由**（`backend/app/api/items.py`）：

- `GET /api/items/{item_id}/search`，`response_model=list[ProviderSearchResultDTO]`，依赖 `require_user`。
- 参数：`q: str = Query(min_length=1, max_length=100)`。
- 流程：
  1. 读取条目并解析顶层条目（`item_service.top_item`）；不是 movie / tv → 422。
  2. 计算 `media_type`：movie → `MediaType.MOVIE`，其余 → `MediaType(library.media_type)`（与 `Scraper.manual_match` 一致）。
  3. `q.strip()` 后为空 → 422 `搜索关键词不能为空`。
  4. 取 `request.app.state.secret_key`，缺失 → `SECRET_KEY_MISSING`；`build_providers(...)` 后在 `finally` 中 `close_providers`。
  5. 只保留 `media_type in provider.supported_types` 的 Provider；顺序按 `library.provider_priority_json`，其余按注册顺序追加。一个都没有 → 404 `Provider 未配置`。
  6. 顺序调用 `provider.search(ScrapeQuery(titles=(q,), year=None, media_type=media_type))`，单个 Provider 抛 `ProviderError` 时记录后跳过；全部失败 → 抛出合并后的 `ProviderError`（502）。
  7. 按 `(provider, provider_id)` 去重后映射为 DTO；空结果返回 `[]`。

不做年份过滤：手动输入时年份常与数据源不一致，过滤反而会把正确条目排除。

**测试**（`backend/tests/api/test_items.py`）：

- 两个假 Provider 返回不同结果，断言合并、来源与 `supported_types` 过滤。
- 断言 `ScrapeQuery` 收到去空白后的关键词与条目的 `media_type`。
- 单 Provider 失败、另一个成功 → 200 且保留成功结果。
- 全部失败 → 502；空白关键词 → 422；电影/剧集以外的条目 → 422；未登录 → 401。
- 更新 `backend/tests/contracts/openapi.json`，并在 `test_expected_routes_exist` 中加入新路由。

### 前端

**类型**：

- `frontend/src/api/types.ts` 增加 `ProviderSearchResultDTO`；`schema.d.ts` 由 `make gen-api` 重新生成。

**`ItemPage.vue`**：持有搜索状态并调用接口。

- 新增 `searchResults: ProviderSearchResultDTO[]`、`searching`、`searchError`、`searchQuery: string | null`（最近一次提交的关键词，`null` 表示尚未搜索）。
- `runSearch(query)`：`GET /api/items/{topId}/search?q=…`，清空旧结果与错误；成功后写入结果，失败写入 `error.message`。
- `chooseCandidate` 接受 `CandidateDTO | ProviderSearchResultDTO`（两者都有 `provider` / `provider_id` / `title`），匹配成功后清空搜索状态。
- 切换条目或关闭弹窗时清空搜索状态。

**`MatchModal.vue`**：

- 新增 props：`searchResults`、`searching`、`searchError`、`searchQuery`；新增 emit：`search: [query: string]`、`choose` 类型放宽为上述联合类型。
- 保留所有现有候选展示；搜索区始终显示在候选上方，但不会自动触发请求。
- 搜索表单：`role="search"`、带 label 的输入框、搜索按钮；Enter 提交；关键词 trim 后为空不提交；搜索中禁用按钮并显示「搜索中…」。
- 结果列表：海报缩略图（无图时用标题首字渐变块）、标题、`年份 · 来源 · #provider_id`、两行简介、`设为匹配` 按钮；key 用 `${provider}:${provider_id}`。
- 状态提示：`searchError` 用 `role="alert"` 展示；已搜索且无结果时显示「没有找到匹配条目，换个关键词试试」；未搜索且无候选时提示可以手动搜索；原有「请先运行识别或重新刮削」只在未搜索且无候选时作为次要提示。

**测试**（`frontend/src/components/MatchModal.test.ts`，新增）：

- 输入并提交会 emit 去空白后的关键词；空白输入不 emit。
- 渲染搜索结果，点击「设为匹配」emit 对应 `provider` / `provider_id`。
- `searchError` 渲染为告警文本。
- 无候选且未搜索时提示包含手动搜索入口。

## 5. 验证

1. 后端定向测试：`cd backend && uv run pytest tests/api/test_items.py tests/contracts/test_openapi_snapshot.py`。
2. 更新快照后跑后端全量：`cd backend && uv run pytest`。
3. 生成前端类型：`make gen-api`，确认 `schema.d.ts` 与 `types.ts` 中有新 DTO。
4. 前端测试与类型检查：`cd frontend && npm run test:run && npm run typecheck`。
5. 后端 lint：`cd backend && uv run ruff check . && uv run mypy app`。
6. 浏览器冒烟：找一个 `needs_review` 且无候选的剧集 → 手动匹配 → 输入中文片名 → 选择结果 → 条目变为已匹配、生成变更单正常。

## 6. 留给实现者的决定

- 搜索结果是否需要「加载更多」：本版不做，Provider 第一页通常足够。
- 搜索框是否保留上次关键词：本版在关闭弹窗/切换条目时清空，避免跨条目误用。
- 搜索请求是否并发：本版顺序执行，Provider 数量最多两个，收益不足以抵消并发错误处理的复杂度。

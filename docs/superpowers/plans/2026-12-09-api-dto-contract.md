# API Response DTO Contract Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为所有 REST + SSE 响应定义命名 DTO，形成前端可依赖的稳定契约。

**Architecture:** 在 `docs/backend-design.md` 新增 7.11“响应 DTO 契约”：通用 DTO、资源 DTO、SSE 事件、端点 → DTO 映射、生成与校验规则；`docs/design.md` 10.2 补链接与生成约定。Pydantic v2 `response_model` 为唯一来源，OpenAPI 快照测试，前端用 `openapi-typescript` 生成 TS 类型。

**Tech Stack:** Markdown、Pydantic v2 / OpenAPI 约定、TypeScript 形态说明。

**Spec:** 本次已确认设计（见「Background & Decisions」）；基线文档 `docs/design.md`、`docs/backend-design.md`。

## Global Constraints

- JSON 字段保持 snake_case；时间 UTC ISO 8601；ID 为带前缀 ULID 字符串。
- 列表统一 `PageDTO<T>`；错误统一 `ApiErrorDTO`；DELETE / logout 返回 204；apply / undo / cancel 返回 202 + 对应 Ack DTO。
- 可空字段显式 `| null`；新增字段必须可选，禁止删除字段或改类型。
- 响应 DTO 不暴露凭据密文、Provider 原始 JSON、操作内部载荷与反向信息。
- 不改现有响应封装：`{items,page,page_size,total}`、`{code,message,detail,request_id}`。
- 不改原型（纯 JS mock），不新增运行时代码。
- DTO 覆盖 7.2–7.10 全部端点与 SSE 事件。

## Review Focus

- 端点覆盖：7.2–7.10 的每个 method+path 都必须在 7.11.4 映射表中出现；无遗漏、无多余。
- 内部字段泄漏：7.11 中不得出现 `credentials_enc`、`raw_json`、`feature_json`、`payload_json`、`inverse_json`。
- DTO 引用完整性：每个 `interface` 至少被另一个 DTO 或映射表引用。
- SSE 契约：`snapshot / progress / log / done / heartbeat` 五类事件与 7.6 一致。
- 文档一致性：`design.md` 10.2 指向 7.11，且不写“手写 DTO”。

---

## Background & Decisions

现有 `backend-design.md` 7.1 已定义列表封装与错误体，7.2/7.5/7.7/7.8/7.10 有零散 JSON 示例，但缺少命名 DTO、可空性、枚举联合、端点映射与 SSE 事件 DTO。`design.md` 10.2 已计划 `openapi-typescript`。

已确认：

1. 字段命名保持 snake_case。
2. DTO 权威来源为 Pydantic + OpenAPI；前端用 `openapi-typescript` 生成，不手写。
3. 覆盖全部 REST + SSE。
4. 沿用现有响应封装，不引入 breaking change。
5. 文档位置：`backend-design.md` 7.11；`design.md` 10.2 链接。

## File Structure

- Modify `docs/backend-design.md` — 新增 7.11（7.11.1–7.11.5）。
- Modify `docs/design.md` — 10.2 的 DTO/类型生成约定与链接。

---

### Task 1: 7.11 骨架、通用 DTO 与枚举

**Files:**
- Modify: `docs/backend-design.md`（7.10 之后、`## 8. 服务层与流水线设计` 之前）

**Interfaces:**
- Produces: `### 7.11 响应 DTO 契约`、`#### 7.11.1 通用 DTO 与枚举`；`PageDTO<T>`、`ApiErrorDTO`、`EndpointRootDTO`、`RunStatsDTO` 与全部枚举。

- [ ] **Step 1: 确认 7.11 尚不存在**

Run: `cd /home/billy/Projects/media_spider && rg -n "### 7\.11|#### 7\.11\.1" docs/backend-design.md`

Expected: 无输出（退出码 1）。

- [ ] **Step 2: 在 7.10 之后插入 7.11 开头与 7.11.1**

把：

```markdown
- 仅 GET；禁止路径越界；过期返回 410。

---

## 8. 服务层与流水线设计
```

改为：

````markdown
- 仅 GET；禁止路径越界；过期返回 410。

---

### 7.11 响应 DTO 契约

**原则**

- Pydantic v2 `response_model` 是唯一来源；路由不得返回裸 `dict`。
- OpenAPI 快照测试保证契约稳定；前端用 `openapi-typescript` 生成 `src/api/schema.d.ts`，不手写 DTO。
- JSON 字段保持 snake_case；时间统一 UTC ISO 8601；ID 为带前缀 ULID 字符串。
- 可空字段显式 `| null`；新增字段必须可选，禁止删除字段或修改类型。
- 列表统一 `PageDTO<T>`；错误统一 `ApiErrorDTO`；DELETE / logout 返回 204；apply / undo / cancel 返回 202 + 对应 Ack DTO。
- 响应 DTO 不暴露凭据密文、Provider 原始 JSON、操作内部载荷与反向信息。

以下 TypeScript 形态是 `openapi-typescript` 生成结果的阅读版本；后端 Pydantic 模型必须生成相同 schema。

#### 7.11.1 通用 DTO 与枚举

```ts
type ProviderName = "tmdb" | "bangumi";
type MediaType = "movie" | "tv" | "anime";
type EndpointKind = "openlist" | "local";
type ItemKind = "movie" | "tv" | "season" | "episode";
type ItemStatus =
  | "discovered" | "parsed" | "matched" | "planned" | "applied"
  | "needs_review" | "rejected" | "ignored" | "failed" | "missing";
type ScanMode = "incremental" | "full";
type RunKind = "identify";
type RunStatus = "queued" | "running" | "completed" | "failed" | "cancelled" | "interrupted";
type RunStage = "scan" | "parse" | "scrape" | "done";
type ChangeSetStatus =
  | "planned" | "applying" | "partially_applied" | "applied" | "undone" | "failed";
type ApplyPolicy = "review_all" | "auto";
type ChangeOpKind = "mkdir" | "rename" | "move" | "upload" | "write_text";
type ChangeOpStatus = "pending" | "running" | "applied" | "failed" | "skipped";
type FileRole = "video" | "subtitle" | "nfo" | "poster" | "fanart" | "strm" | "other";
type HashMode = "off" | "changed" | "all";
type MetadataTarget = "source" | "mirror" | "both";
type UrlStrategy = "direct" | "resolver";
type LogLevel = "debug" | "info" | "warn" | "error";

interface PageDTO<T> {
  items: T[];
  page: number;
  page_size: number;
  total: number;
}

interface ApiErrorDTO {
  code: string;
  message: string;
  detail: Record<string, unknown> | null;
  request_id: string;
}

interface EndpointRootDTO {
  endpoint_id: string;
  root_path: string;
}

interface RunStatsDTO {
  scanned: number;
  processed: number;
  skipped: number;
  missing: number;
  merged: number;
  parsed: number;
  matched: number;
  needs_review: number;
  rejected: number;
}
```
````

- [ ] **Step 3: 验证 7.11 已出现**

Run: `cd /home/billy/Projects/media_spider && rg -n "### 7\.11|#### 7\.11\.1|interface PageDTO|type RunStatus" docs/backend-design.md`

Expected: 命中 7.11、7.11.1、`PageDTO`、`RunStatus`。

- [ ] **Step 4: 提交**

```bash
cd /home/billy/Projects/media_spider
git add docs/backend-design.md
git commit -m "docs(api): add common response DTOs and enums

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 2: 资源 DTO（认证 / 端点 / 媒体库 / 运行）

**Files:**
- Modify: `docs/backend-design.md`（7.11.1 之后、`## 8.` 之前）

**Interfaces:**
- Consumes: Task 1 的枚举与 `PageDTO` / `RunStatsDTO`。
- Produces: `UserDTO`、`AuthSessionDTO`、`MeDTO`、`EndpointCapabilitiesDTO`、`EndpointDTO`、`EndpointTestDTO`、`ScanOptionsDTO`、`StrmOptionsDTO`、`LibraryStatsDTO`、`LibraryDTO`、`LibraryTestDTO`、`RunDTO`、`RunAcceptedDTO`、`RunCancelAckDTO`。

- [ ] **Step 1: 插入 7.11.2 前半部分**

把：

````markdown
interface RunStatsDTO {
  scanned: number;
  processed: number;
  skipped: number;
  missing: number;
  merged: number;
  parsed: number;
  matched: number;
  needs_review: number;
  rejected: number;
}
```

---

## 8. 服务层与流水线设计
````

改为：

````markdown
interface RunStatsDTO {
  scanned: number;
  processed: number;
  skipped: number;
  missing: number;
  merged: number;
  parsed: number;
  matched: number;
  needs_review: number;
  rejected: number;
}
```

#### 7.11.2 资源 DTO

**认证**

```ts
interface UserDTO {
  id: string;
  username: string;
}

interface AuthSessionDTO {
  user: UserDTO;
  csrf_token: string;
  expires_at: string;
}

interface MeDTO {
  user: UserDTO;
  csrf_token: string;
  expires_at: string;
  needs_setup: boolean;
}
```

**端点**

```ts
interface EndpointCapabilitiesDTO {
  list: boolean;
  stat: boolean;
  mkdir: boolean;
  rename: boolean;
  move: boolean;
  upload: boolean;
  write_text: boolean;
  delete: boolean;
  hash: boolean;
  playback_url: boolean;
  driver: string;
  concurrency_limit: number;
}

interface EndpointDTO {
  id: string;
  name: string;
  kind: EndpointKind;
  base_url: string | null;
  root_path: string;
  credentials_configured: boolean;
  enabled: boolean;
  capabilities: EndpointCapabilitiesDTO;
  capabilities_checked_at: string | null;
  created_at: string;
  updated_at: string;
}

interface EndpointTestDTO {
  ok: boolean;
  latency_ms: number | null;
  capabilities: EndpointCapabilitiesDTO;
  message: string | null;
}
```

**媒体库**

```ts
interface ScanOptionsDTO {
  default_scan_mode: ScanMode;
  min_size_mb: number;
  max_depth: number;
  ignore_patterns: string[];
  follow_symlinks: boolean;
  hash_mode: HashMode;
  video_exts: string[];
  companion_exts: string[];
}

interface StrmOptionsDTO {
  metadata_target: MetadataTarget;
  mirror: EndpointRootDTO | null;
  strm_targets: EndpointRootDTO[];
  url_strategy: UrlStrategy;
  content_template: string;
}

interface LibraryStatsDTO {
  item_count: number;
  review_count: number;
  missing_count: number;
  last_run_at: string | null;
  last_run_status: RunStatus | null;
}

interface LibraryDTO {
  id: string;
  name: string;
  endpoint_id: string;
  root_path: string;
  media_type: MediaType;
  naming_template_id: string | null;
  provider_priority: ProviderName[];
  apply_policy: ApplyPolicy;
  auto_threshold: number;
  review_threshold: number;
  write_concurrency: number;
  scan_options: ScanOptionsDTO;
  strm_options: StrmOptionsDTO;
  enabled: boolean;
  stats: LibraryStatsDTO;
  created_at: string;
  updated_at: string;
}

interface LibraryTestDTO {
  ok: boolean;
  latency_ms: number | null;
  message: string | null;
}
```

**运行**

```ts
interface RunDTO {
  id: string;
  library_id: string;
  kind: RunKind;
  scan_mode: ScanMode;
  scope_item_id: string | null;
  status: RunStatus;
  stage: RunStage | null;
  stats: RunStatsDTO;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

interface RunAcceptedDTO {
  id: string;
  status: RunStatus;
  scan_mode: ScanMode;
  scope_item_id: string | null;
  events_url: string;
}

interface RunCancelAckDTO {
  id: string;
  status: RunStatus;
}
```
````

- [ ] **Step 2: 验证前半部分 DTO**

Run: `cd /home/billy/Projects/media_spider && rg -n "#### 7\.11\.2|interface LibraryDTO|interface RunDTO|interface RunCancelAckDTO" docs/backend-design.md`

Expected: 命中 7.11.2、`LibraryDTO`、`RunDTO`、`RunCancelAckDTO`。

- [ ] **Step 3: 提交**

```bash
cd /home/billy/Projects/media_spider
git add docs/backend-design.md
git commit -m "docs(api): add auth/endpoint/library/run response DTOs

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 3: 资源 DTO（条目 / 变更单 / 设置 / 健康）

**Files:**
- Modify: `docs/backend-design.md`（7.11.2 之后、`## 8.` 之前）

**Interfaces:**
- Consumes: Task 1/2 的枚举与 DTO。
- Produces: `ItemMetadataDTO`、`CandidateDTO`、`ItemFileDTO`、`ItemSummaryDTO`、`ItemDetailDTO`、`ChangeSetStatsDTO`、`ChangeOpDTO`、`ChangeSetSummaryDTO`、`ChangeSetDTO`、`ChangeSetAckDTO`、`CleanupSettingsDTO`、`GeneralSettingsDTO`、`ProviderConfigDTO`、`NamingTemplateDTO`、`EmbyLibraryMappingDTO`、`EmbySettingsDTO`、`SettingsDTO`、`HealthDTO`。

- [ ] **Step 1: 插入 7.11.2 后半部分**

把：

````markdown
interface RunCancelAckDTO {
  id: string;
  status: RunStatus;
}
```

---

## 8. 服务层与流水线设计
````

改为：

````markdown
interface RunCancelAckDTO {
  id: string;
  status: RunStatus;
}
```

**条目**

```ts
interface ItemMetadataDTO {
  title: string;
  original_title: string | null;
  year: number | null;
  overview: string | null;
  poster_url: string | null;
  backdrop_url: string | null;
  genres: string[];
  runtime_minutes: number | null;
  rating: number | null;
  provider: ProviderName;
  provider_id: string;
  extra: Record<string, unknown> | null;
}

interface CandidateDTO {
  id: string;
  provider: ProviderName;
  provider_id: string;
  score: number;
  selected: boolean;
  title: string;
  year: number | null;
  overview: string | null;
  poster_url: string | null;
}

interface ItemFileDTO {
  id: string;
  path: string;
  role: FileRole;
  size: number | null;
  mtime_ms: number | null;
  hash: string | null;
  last_seen_at: string;
  missing_since: string | null;
}

interface ItemSummaryDTO {
  id: string;
  library_id: string;
  parent_id: string | null;
  kind: ItemKind;
  source_path: string;
  display_path: string;
  title: string | null;
  year: number | null;
  season: number | null;
  episode_start: number | null;
  episode_end: number | null;
  status: ItemStatus;
  confidence: number | null;
  provider: ProviderName | null;
  provider_id: string | null;
  updated_at: string;
}

interface ItemDetailDTO extends ItemSummaryDTO {
  metadata: ItemMetadataDTO | null;
  children: ItemSummaryDTO[];
  files: ItemFileDTO[];
  candidates: CandidateDTO[];
  created_at: string;
}
```

**变更单**

```ts
interface ChangeSetStatsDTO {
  selected: number;
  items: number;
  ops: number;
  skipped_noop: number;
  auto: number;
  review: number;
}

interface ChangeOpDTO {
  id: string;
  item_id: string | null;
  kind: ChangeOpKind;
  role: FileRole | null;
  source_path: string | null;
  target_path: string | null;
  confidence: number | null;
  reason: string | null;
  status: ChangeOpStatus;
  error: string | null;
  applied_at: string | null;
}

interface ChangeSetSummaryDTO {
  id: string;
  library_id: string;
  status: ChangeSetStatus;
  policy: ApplyPolicy;
  stats: ChangeSetStatsDTO;
  created_at: string;
  applied_at: string | null;
  undone_at: string | null;
}

interface ChangeSetDTO extends ChangeSetSummaryDTO {
  operations: ChangeOpDTO[];
}

interface ChangeSetAckDTO {
  id: string;
  status: "applying" | "undoing";
}
```

**设置**

```ts
interface CleanupSettingsDTO {
  log_retention_runs: number;
  backup_retention_days: number;
  backup_retention_bytes: number;
}

interface GeneralSettingsDTO {
  log_level: LogLevel;
  tz: string;
  cleanup: CleanupSettingsDTO;
}

interface ProviderConfigDTO {
  provider: ProviderName;
  enabled: boolean;
  priority: number;
  credentials_configured: boolean;
  credentials_masked: string | null;
}

interface NamingTemplateDTO {
  id: string;
  name: string;
  media_type: MediaType;
  template: string;
  is_default: boolean;
}

interface EmbyLibraryMappingDTO {
  library_id: string;
  emby_library: string;
  emby_item_id: string | null;
}

interface EmbySettingsDTO {
  base_url: string | null;
  api_key_configured: boolean;
  api_key_masked: string | null;
  library_mappings: EmbyLibraryMappingDTO[];
}

interface SettingsDTO {
  general: GeneralSettingsDTO;
  providers: ProviderConfigDTO[];
  templates: NamingTemplateDTO[];
  emby: EmbySettingsDTO;
}
```

**健康**

```ts
interface HealthDTO {
  status: "ok" | "degraded";
  version: string;
  db: "ok" | "error";
  migrations: "current" | "pending" | "failed";
  worker: "idle" | "running" | "stopped";
  needs_setup: boolean;
}
```
````

- [ ] **Step 2: 验证后半部分 DTO**

Run: `cd /home/billy/Projects/media_spider && rg -n "interface ItemDetailDTO|interface ChangeSetDTO|interface SettingsDTO|interface HealthDTO" docs/backend-design.md`

Expected: 四类 DTO 均命中。

- [ ] **Step 3: 提交**

```bash
cd /home/billy/Projects/media_spider
git add docs/backend-design.md
git commit -m "docs(api): add item/changeset/settings/health response DTOs

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 4: SSE 事件 DTO 与端点映射表

**Files:**
- Modify: `docs/backend-design.md`（7.11.2 之后、`## 8.` 之前）

**Interfaces:**
- Consumes: Task 1–3 的全部 DTO。
- Produces: `SseProgressDataDTO`、`SseLogDataDTO`、`SseDoneDataDTO`、`SseEvent`；7.11.4 端点映射表。

- [ ] **Step 1: 插入 7.11.3 与 7.11.4**

把：

````markdown
interface HealthDTO {
  status: "ok" | "degraded";
  version: string;
  db: "ok" | "error";
  migrations: "current" | "pending" | "failed";
  worker: "idle" | "running" | "stopped";
  needs_setup: boolean;
}
```

---

## 8. 服务层与流水线设计
````

改为：

````markdown
interface HealthDTO {
  status: "ok" | "degraded";
  version: string;
  db: "ok" | "error";
  migrations: "current" | "pending" | "failed";
  worker: "idle" | "running" | "stopped";
  needs_setup: boolean;
}
```

#### 7.11.3 SSE 事件 DTO

```ts
interface SseProgressDataDTO {
  stage: RunStage;
  done: number;
  total: number;
  percent: number;
  stats: RunStatsDTO;
}

interface SseLogDataDTO {
  id: string;
  level: LogLevel;
  message: string;
  at: string;
}

interface SseDoneDataDTO {
  status: RunStatus;
  stats: RunStatsDTO;
  error: string | null;
}

type SseEvent =
  | { event: "snapshot"; data: RunDTO }
  | { event: "progress"; data: SseProgressDataDTO }
  | { event: "log"; data: SseLogDataDTO }
  | { event: "done"; data: SseDoneDataDTO }
  | { event: "heartbeat"; data: Record<string, never> };
```

SSE 线格式：`id: <run_logs.id | 进度序号>`、`event: <类型>`、`data: <JSON>`；`snapshot` 的 `data` 是完整 `RunDTO`。

#### 7.11.4 端点 → 响应 DTO 映射

| 方法 | 路径 | 成功状态 | 响应 DTO |
|---|---|---:|---|
| POST | `/api/auth/setup` | 201 | `AuthSessionDTO` |
| POST | `/api/auth/login` | 200 | `AuthSessionDTO` |
| POST | `/api/auth/logout` | 204 | 无 body |
| GET | `/api/auth/me` | 200 | `MeDTO` |
| GET | `/api/endpoints` | 200 | `PageDTO<EndpointDTO>` |
| POST | `/api/endpoints` | 201 | `EndpointDTO` |
| PATCH | `/api/endpoints/{id}` | 200 | `EndpointDTO` |
| DELETE | `/api/endpoints/{id}` | 204 | 无 body |
| POST | `/api/endpoints/{id}/test` | 200 | `EndpointTestDTO` |
| POST | `/api/endpoints/{id}/refresh-capabilities` | 200 | `EndpointCapabilitiesDTO` |
| GET | `/api/libraries` | 200 | `PageDTO<LibraryDTO>` |
| POST | `/api/libraries` | 201 | `LibraryDTO` |
| GET | `/api/libraries/{id}` | 200 | `LibraryDTO` |
| PATCH | `/api/libraries/{id}` | 200 | `LibraryDTO` |
| DELETE | `/api/libraries/{id}` | 204 | 无 body |
| POST | `/api/libraries/{id}/test` | 200 | `LibraryTestDTO` |
| POST | `/api/libraries/{id}/runs` | 202 | `RunAcceptedDTO` |
| POST | `/api/runs` | 202 | `RunAcceptedDTO` |
| GET | `/api/runs` | 200 | `PageDTO<RunDTO>` |
| GET | `/api/runs/{id}` | 200 | `RunDTO` |
| GET | `/api/runs/{id}/events` | 200 | `text/event-stream` + `SseEvent` |
| POST | `/api/runs/{id}/cancel` | 202 | `RunCancelAckDTO` |
| GET | `/api/items` | 200 | `PageDTO<ItemSummaryDTO>` |
| GET | `/api/items/{id}` | 200 | `ItemDetailDTO` |
| POST | `/api/items/{id}/scan` | 202 | `RunAcceptedDTO` |
| POST | `/api/items/{id}/match` | 200 | `ItemDetailDTO` |
| POST | `/api/changesets` | 201 | `ChangeSetDTO` |
| GET | `/api/changesets` | 200 | `PageDTO<ChangeSetSummaryDTO>` |
| GET | `/api/changesets/{id}` | 200 | `ChangeSetDTO` |
| PATCH | `/api/changesets/{id}/operations/{op_id}` | 200 | `ChangeOpDTO` |
| POST | `/api/changesets/{id}/apply` | 202 | `ChangeSetAckDTO` |
| POST | `/api/changesets/{id}/undo` | 202 | `ChangeSetAckDTO` |
| GET | `/api/settings` | 200 | `SettingsDTO` |
| PUT | `/api/settings/providers` | 200 | `ProviderConfigDTO[]` |
| PUT | `/api/settings/templates` | 200 | `NamingTemplateDTO[]` |
| PUT | `/api/settings/emby` | 200 | `EmbySettingsDTO` |
| PUT | `/api/settings/general` | 200 | `GeneralSettingsDTO` |
| GET | `/api/health` | 200 | `HealthDTO` |
| GET | `/api/stream/{token}` | 302 | 无 body |

所有非 2xx JSON 响应统一为 `ApiErrorDTO`；204 与 302 无 body。
````

- [ ] **Step 2: 验证 SSE 与映射表**

Run: `cd /home/billy/Projects/media_spider && rg -n "#### 7\.11\.3|#### 7\.11\.4|type SseEvent|PageDTO<ItemSummaryDTO>|PUT \| \`/api/settings/general\`" docs/backend-design.md`

Expected: 命中 7.11.3、7.11.4、`SseEvent`、`PageDTO<ItemSummaryDTO>`、settings/general 行。

- [ ] **Step 3: 提交**

```bash
cd /home/billy/Projects/media_spider
git add docs/backend-design.md
git commit -m "docs(api): add SSE event DTOs and endpoint response mapping

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 5: 生成与校验规则、design.md 链接、契约验证

**Files:**
- Modify: `docs/backend-design.md`（7.11.4 之后、`## 8.` 之前）
- Modify: `docs/design.md`（10.2 约定）

**Interfaces:**
- Consumes: Task 1–4 的全部 DTO 与映射表。
- Produces: 7.11.5 生成与校验规则；`design.md` 10.2 链接；可重复的契约验证脚本。

- [ ] **Step 1: 插入 7.11.5**

把：

```markdown
所有非 2xx JSON 响应统一为 `ApiErrorDTO`；204 与 302 无 body。

---

## 8. 服务层与流水线设计
```

改为：

````markdown
所有非 2xx JSON 响应统一为 `ApiErrorDTO`；204 与 302 无 body。

#### 7.11.5 生成与校验

- DTO 模型集中在 `app/api/schemas.py`；请求 DTO 命名 `*CreateDTO` / `*UpdateDTO`，响应 DTO 命名 `*DTO`。
- 数据库映射的响应 DTO 使用 `ConfigDict(from_attributes=True)`；请求 DTO 使用 `extra="forbid"`。
- 每个路由必须声明 `response_model`；禁止返回裸 `dict` 或动态拼装的 JSON。
- OpenAPI 快照：`tests/contracts/openapi.json`；`tests/contracts/test_openapi_snapshot.py` 重新生成并比较，漂移即 CI 失败。
- 路由映射测试：`tests/contracts/test_response_models.py` 断言每个路由的 `response_model` 与本表 7.11.4 一致。
- 前端：`npm run gen:api` 用 `openapi-typescript` 生成 `src/api/schema.d.ts`；生成文件提交到仓库，CI 检查其未过期。
- 版本策略：只新增可选字段；删除字段、修改类型或改变可空性需要显式版本升级。
- 错误：所有 `AppError` 统一转为 `ApiErrorDTO`；不得返回临时错误对象。

---

## 8. 服务层与流水线设计
````

- [ ] **Step 2: 更新 `docs/design.md` 10.2**

把：

```markdown
- 错误响应：`{ "code": "...", "message": "...", "detail": {...} }`。
- 所有变更类接口要求 CSRF（会话模式）或 Bearer Token。
- OpenAPI 由 FastAPI 生成，前端用 `openapi-typescript` 生成类型。
```

改为：

```markdown
- 错误响应：`{ "code": "...", "message": "...", "detail": {...}, "request_id": "..." }`。
- 所有变更类接口要求 CSRF（会话模式）或 Bearer Token。
- OpenAPI 由 FastAPI 生成；响应 DTO 契约见 `docs/backend-design.md` 7.11。每个路由声明 `response_model`，前端用 `openapi-typescript` 生成 `src/api/schema.d.ts`，不手写 DTO。
```

- [ ] **Step 3: 写契约验证脚本**

在仓库外的工作区创建 `verify_dto_contract.py`（执行时由 SDD 工作区生成），内容：

```python
import pathlib
import re
import sys

root = pathlib.Path('/home/billy/Projects/media_spider')
doc = (root / 'docs/backend-design.md').read_text()
design = (root / 'docs/design.md').read_text()

if '### 7.11 响应 DTO 契约' not in doc:
    sys.exit('missing 7.11')
section = doc.split('## 7. API 设计', 1)[1].split('\n## 8. ', 1)[0]
pre, dto = section.split('### 7.11 响应 DTO 契约', 1)

endpoint_re = re.compile(r'^\| (GET|POST|PATCH|PUT|DELETE) \| `(/api/[^`]+)` \|', re.M)
endpoints = set(endpoint_re.findall(pre))
mapping = set(endpoint_re.findall(dto))
if endpoints != mapping:
    sys.exit(f'endpoint mapping mismatch: missing={sorted(endpoints - mapping)} extra={sorted(mapping - endpoints)}')

for name in set(re.findall(r'interface (\w+)', dto)):
    if dto.count(name) < 2:
        sys.exit(f'DTO {name} is defined but never referenced')

for forbidden in ('credentials_enc', 'raw_json', 'feature_json', 'payload_json', 'inverse_json'):
    if forbidden in dto:
        sys.exit(f'internal field leaked into DTO section: {forbidden}')

for needed in ('PageDTO', 'ApiErrorDTO', 'SseEvent', 'RunStatsDTO', 'EndpointRootDTO', 'FileRole'):
    if needed not in dto:
        sys.exit(f'missing required DTO/type: {needed}')

for needed in ('7.11', 'openapi-typescript', 'schema.d.ts'):
    if needed not in design:
        sys.exit(f'design.md missing {needed}')

print(f'ok: {len(endpoints)} endpoints, {len(set(re.findall(r"interface (\\w+)", dto)))} interfaces')
```

- [ ] **Step 4: 运行契约验证**

Run: `cd /home/billy/Projects/media_spider && python3 -I <工作区>/verify_dto_contract.py`

Expected: 输出 `ok: N endpoints, M interfaces`（N 与映射表端点数量一致，M > 0）。

- [ ] **Step 5: 提交**

```bash
cd /home/billy/Projects/media_spider
git add docs/backend-design.md docs/design.md
git commit -m "docs(api): add DTO generation rules and contract checks

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 6: 全局一致性复查

**Files:**
- Verify: `docs/backend-design.md`、`docs/design.md`

- [ ] **Step 1: 确认 7.11 子节齐全**

Run: `cd /home/billy/Projects/media_spider && rg -n "^#### 7\.11\.[1-5]" docs/backend-design.md`

Expected: 5 行，分别 7.11.1–7.11.5。

- [ ] **Step 2: 确认端点覆盖与 DTO 引用**

Run: `cd /home/billy/Projects/media_spider && python3 -I <工作区>/verify_dto_contract.py`

Expected: `ok: N endpoints, M interfaces`，无 `sys.exit`。

- [ ] **Step 3: 确认没有残留的“手写 DTO”表述**

Run: `cd /home/billy/Projects/media_spider && rg -n "手写 DTO|避免手写" docs/backend-design.md docs/design.md`

Expected: 只允许出现“不手写 DTO / 避免手写 DTO”的正向表述；不得出现鼓励手写 DTO 的句子。

- [ ] **Step 4: 查看差异**

Run: `cd /home/billy/Projects/media_spider && git diff --stat HEAD~5..HEAD && git log --oneline -6`

Expected: 仅 `docs/backend-design.md`、`docs/design.md` 两处改动；提交信息符合计划。

---

## Self-Review

**1. Spec coverage:** 7.11.1 通用与枚举 → Task 1；认证/端点/媒体库/运行 → Task 2；条目/变更单/设置/健康 → Task 3；SSE 与映射 → Task 4；生成规则与 design.md → Task 5；一致性 → Task 6。无遗漏。

**2. Step scan:** 每个 Step 有明确锚点、插入内容与 `rg` / Python 验证；无 TBD。

**3. Type consistency:** `FileRole` 统一用于 `media_files.role` 与 `change_ops.role`；`ApplyPolicy` 统一用于媒体库与变更单；`RunStatsDTO` 同时用于运行与 SSE；`EndpointRootDTO` 用于 STRM 镜像与目标。

**4. Review Focus:** 端点覆盖、内部字段泄漏、DTO 引用、SSE 契约、文档一致性均落到 Task 5/6 的验证脚本。

**5. Proportion:** 计划包含完整 DTO 字段，因为这就是交付物；没有重写无关章节。

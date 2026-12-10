# MediaSpider 前端实现设计

> 日期：2026-12-10
> 状态：待确认
> 关联：`docs/design.md` §11、`docs/backend-design.md` §7.11、`frontend-prototype.html`
> 决策：完整接通后端；为缺口交互补后端接口；Tailwind CSS + DaisyUI 重做视觉；真实海报优先、渐变回退

---

## 1. 意图与目标

把 `frontend-prototype.html` 的交互稿落成可用的 Vue 3 单页应用，并接入现有 FastAPI 后端。上线后，单用户可以在浏览器里完成：

登录 / 初始化管理员 → 配置端点与媒体库 → 触发增量 / 全量识别 → 浏览条目 → 修正匹配 → 生成变更单 → 审核目标路径 → 应用 / 撤销 → 查看运行进度与日志 → 配置 Provider、命名模板、Emby、通知。

视觉上照搬原型的深色媒体墙：顶栏、媒体库卡片、横向海报行、条目 Hero、变更单双栏工作台、运行时间线、设置分区、搜索浮层、移动端底栏。实现手段是 Tailwind CSS + DaisyUI 主题令牌，而不是逐行复制原型 CSS。

### 成功标准

1. 原型中的主路径全部由真实 API 驱动，刷新页面后状态仍正确。
2. 视觉与原型在同一视口下结构、层级、间距、色彩一致；差异仅限真实数据（海报、标题、统计）。
3. 所有写操作仍经过变更单，保留审计与撤销能力（ADR-002 不被绕过）。
4. 桌面与 640px 以下移动端都可用；键盘可完成主要操作。
5. 构建产物可由 FastAPI 直接托管，单镜像部署。

### 非目标

- 不做多用户、权限、注册、公网部署。
- 不做播放 / 转码 / 下载器。
- 不重写后端流水线；只补本设计列出的便利接口。
- 不做主题切换：原型只有一套深色主题。
- 不做前端离线缓存 / PWA。

---

## 2. 现状与约束

- 后端 P0–M6 已完成：auth、endpoints、libraries、runs/SSE、items、changesets、settings、stream 路由齐全；`backend/tests/contracts/openapi.json` 是前端类型的来源。
- 后端没有前端静态托管：`main.py` 尚未挂载 `settings.static_dir`；Dockerfile 只创建 `/app/static` 空目录。
- 原型数据模型是 `movie / series / episode`；后端是 `movie / tv / season / episode`，`tv` 对应原型的 `series`。
- 原型审核页基于条目本地生成的操作；后端审核对象是 `changesets` + `change_ops`，apply/undo 是异步 202 + 轮询。
- 原型没有 `POST /api/items/{id}/ignore|restore|rescrape|apply|undo|rename`；后端也没有 `PUT /api/settings/providers`。
- `ItemSummaryDTO` 目前不含海报、匹配标题、原名、类型、评分、时长、季集数；卡片墙要显示真实海报与剧集副标题，必须补列表 DTO。
- `ChangeSetDTO.operations` 只带 `item_id`；审核工作台要按顶层条目分组并显示标题 / 海报，必须让变更单直接带条目摘要，或让前端索引整个库（不可取）。
- 候选 DTO 只暴露 `score` / `reason`，不暴露五维特征明细；前端不能伪造特征条。
- 没有历史运行日志接口，但 SSE 端点会先回放该运行的完整日志再结束，因此历史运行也能通过 SSE 读取。
- 单条目扫描一次只能提交一个 `scope_item_id`；批量“识别所选”需要前端串行提交。
- 技术栈以 `docs/design.md` §11 为准：Vue 3 + `<script setup lang="ts">` + Vite + Vue Router + Pinia + TanStack Query for Vue + Tailwind + DaisyUI。

---

## 3. 方案与取舍

### 3.1 前端实现

| 方案 | 做法 | 取舍 |
|---|---|---|
| A（选定）Vue 3 + Tailwind/DaisyUI 重做 | 用 DaisyUI 主题复刻原型的令牌与组件，页面组件化，接真实 API | 技术栈符合设计文档；视觉需要逐屏对照原型校验 |
| B 原样移植原型 CSS | 把原型 `<style>` 整段搬进 Vue | 视觉 1:1，但偏离设计文档的 Tailwind + DaisyUI 决策 |
| C 只做 UI 壳 | 保留 mock 数据 | 快，但主流程不可用；不符合“完整接通后端” |

### 3.2 缺口交互

选定“补后端接口”，但所有写操作仍走变更单：

| 原型交互 | 实现 | 说明 |
|---|---|---|
| 忽略 / 恢复条目 | 新 `POST /api/items/{id}/ignore`、`/restore` | 级联子树；持久化忽略前状态；不改路径 |
| 强制重新刮削 | 新 `POST /api/items/{id}/rescrape` + `RunKind.RESCRAPE` | 只刮削该条目单元，绕过 Provider 缓存；仍尊重人工 override |
| 单条目应用 / 撤销 | 新 `POST /api/items/{id}/apply`、`/undo` | 找到该条目子树在变更单中的操作，复用 apply/undo 服务 |
| 直接重命名条目 | 新 `POST /api/items/{id}/rename {target_path}` | 合成变更单操作（含跨目录 mkdir），只应用视频重命名；不直接改文件 |
| Provider 配置 | 新 `PUT /api/settings/providers` | 补全设计文档 §10.2 已列出的接口；密钥加密、只回掩码 |
| Emby / 通知测试 | 新 `POST /api/settings/emby/test`、`/notifications/test` | 让设置页的“测试连接 / 发送测试通知”真实可用 |
| 条目详情整理记录 | 新 `GET /api/items/{id}/history` | 返回触及该条目子树的变更单及操作 |

不采用“纯视觉假动作”，也不采用绕过变更单的直接文件写。

### 3.3 媒体图与列表信息

- 有 `metadata.poster_url` 时渲染真实海报；加载失败、无元数据或离线时回退到原型式渐变 + 首字占位。
- 渐变颜色由条目 ID 稳定哈希生成，保证同一部作品始终同色。
- 为此扩展 `ItemSummaryDTO`：`poster_url`、`matched_title`、`original_title`、`genres`、`rating`、`runtime_minutes`、`season_count`、`episode_count`。列表 / 搜索 / 首页不再逐卡请求详情。

---

## 4. 总体架构

```
frontend/ (Vue 3 + TS + Vite)
  src/
    api/          client.ts / schema.d.ts（openapi-typescript 生成）
    components/   顶栏、海报卡、徽章、运行时间线、模态框、抽屉…
    composables/  useRunEvents、useToast、useModal、useDebounce
    layouts/      AppShell、AuthLayout
    lib/          item/status/op 映射、模板预览、格式化、渐变
    pages/        Login / Home / Library / Item / Review / Activity / Settings
    router/       createWebHistory + 鉴权守卫
    stores/       auth / ui
    styles/       tailwind.css（主题令牌 + DaisyUI 主题 + 少量全局样式）
    main.ts
  index.html
  package.json / vite.config.ts / vitest.config.ts / tsconfig*.json
```

生产：`npm run build` → `frontend/dist` → Docker 多阶段复制到 `/app/static` → FastAPI 托管。
开发：Vite `:5173`，`/api` 代理到 `:8080`，Cookie 同源。

---

## 5. 后端改动

### 5.1 数据模型与迁移

新增 Alembic `0003_item_ignore_state`（`down_revision = "0002_library_schedule"`）：

- `media_items.status_before_ignore`：`Text NULL`。
  - 忽略时保存原状态；恢复时写回；结束后清空。
- 不新增 `runs` 列：强制刮削用新 `RunKind.RESCRAPE`，`runs.kind` 无 CHECK 约束。

迁移测试补充列断言、幂等升级与降级。

### 5.2 枚举与 DTO

- `RunKind` 增加 `RESCRAPE = "rescrape"`；`RunKindLiteral` 同步；`RunAcceptedDTO` 增加 `kind`。
- `ItemSummaryDTO` 增加：
  - `poster_url: str | None`
  - `matched_title: str | None`
  - `original_title: str | None`
  - `genres: list[str]`
  - `rating: float | None`
  - `runtime_minutes: int | None`
  - `season_count: int | None`
  - `episode_count: int | None`
- `ChangeSetDTO` 增加 `items: list[ItemSummaryDTO]`：操作引用到的条目 + 它们的祖先链，去重。审核页用它分组与展示标题 / 海报，不索引整库。
- 新增：
  - `ItemRenameDTO { target_path: str }`
  - `ProviderConfigUpdateDTO { provider: "tmdb"|"bangumi", enabled?, priority?, api_key?, access_token?, token? }`
  - `SettingsTestDTO { ok: bool, message: str | None }`
  - `ItemHistoryEntryDTO { changeset: ChangeSetSummaryDTO, operations: list[ChangeOpDTO] }`
  - `ItemHistoryDTO { items: list[ItemSummaryDTO], entries: list[ItemHistoryEntryDTO] }`
- `RunDTO.kind` 变为 `identify | rescrape`；前端按 kind 展示文案。

### 5.3 接口

| 方法 | 路径 | 语义 |
|---|---|---|
| POST | `/api/items/{id}/ignore` | 级联保存 `status_before_ignore`，置 `ignored`；返回 `ItemDetailDTO` |
| POST | `/api/items/{id}/restore` | 对子树中 `ignored` 条目恢复原状态（无记录则 `parsed`）；返回 `ItemDetailDTO` |
| POST | `/api/items/{id}/rescrape` | 解析到顶层 movie/tv，创建 `RunKind.RESCRAPE` 运行；202 `RunAcceptedDTO` |
| POST | `/api/items/{id}/apply` | 应用该条目子树在最新 planned/partially_applied 变更单中的 pending 操作；202 `ChangeSetAckDTO` |
| POST | `/api/items/{id}/undo` | 撤销该条目子树在最新 applied/partially_applied 变更单中的 applied 操作；202 `ChangeSetAckDTO` |
| POST | `/api/items/{id}/rename` | 校验目标路径在库根内；合成 rename/move（+ 跨目录 mkdir）变更单并应用；202 `ChangeSetAckDTO` |
| GET | `/api/items/{id}/history` | 分页返回触及该条目子树的变更单与操作；`ItemHistoryDTO` |
| PUT | `/api/settings/providers` | 更新单个 Provider 的启用、优先级、密钥；返回 `ProviderConfigDTO` |
| POST | `/api/settings/emby/test` | 用当前配置探测 Emby；返回 `SettingsTestDTO` |
| POST | `/api/settings/notifications/test` | 发送测试 webhook；返回 `SettingsTestDTO` |

所有写接口要求 `X-CSRF-Token`；错误沿用 `ApiErrorDTO`。

### 5.4 语义细节

**ignore / restore**

- 子树 = 目标条目加所有 `parent_id` 后代；不改 `source_path`，避免触发 `uq_items_live_path`。
- 忽略：仅对 `status != ignored` 的节点写 `status_before_ignore = status`，再置 `ignored`；幂等。
- 恢复：仅对 `ignored` 节点写回保存值或 `parsed`，清空保存值；父级恢复后重新进入扫描 / 刮削候选集。
- `missing` 条目也可忽略；恢复时若原状态为 `missing`，保持 `missing`，由下次扫描决定。

**rescrape**

- 解析到顶层 movie/tv（season/episode 先找父级）；`run_service` 的现有 scope 校验继续生效。
- `Runner._execute` 对 `RESCRAPE` 分支：跳过 `ScanService`，直接对该刮削单元执行一次搜索 + 一次详情；stage 只有 `scrape` / `done`。
- Provider 缓存：`build_providers(..., force_refresh=True)`，`ProviderCache.get` 在 force 时返回未命中；`put` 仍刷新缓存。
- 人工 override 仍优先：强制刷新不等于丢弃用户选择。
- 统计：`scanned=0, processed=1, skipped=0, missing=0, merged=0, parsed=0` + 刮削结果计数。
- `retry_run` 保留 `kind` 与 `scope_item_id`。

**apply / undo**

- 解析到顶层 movie/tv；收集子树 ID。
- 只选该条目子树的 `change_ops`；同一变更单内目标路径位于子树目标目录前缀下的 pending `mkdir` 一并带上，避免应用时目录不存在。
- 有多个候选变更单时取最新一个；没有则 409。
- 复用 `changeset_service.begin_apply/begin_undo` 与 `ApplyManager`，因此库忙锁、状态守卫、部分失败语义与现有流程一致。
- 撤销多变更单历史仍通过审核页 / 历史抽屉逐单处理；单条目接口只处理最近一单，避免隐式跨单操作。

**rename**

- 只允许 movie / episode（叶子视频）；tv / season 返回 409，引导到变更单。
- `normalize_logical_path` + `ensure_path_within_root(library.root_path, target)`；目标必须带原扩展名，缺省时补源扩展名。
- 不再依赖 planner 输出（已应用条目可能没有视频操作）。新服务直接合成：
  - 找到该条目唯一的 `role=video` 媒体文件；0 个或多个返回 409（多版本首版不支持直接重命名）。
  - 目标父目录与源父目录不同 → 生成 `mkdir` 操作（执行器对已存在目录幂等）。
  - 生成 `rename`（同目录）或 `move`（跨目录）操作；`item_id`、`source_path`、`target_path`、`role=video`、`confidence=100`、`gate=auto`、`reason="手动重命名"`。
  - 预检复用 `Planner.preflight` 的规则：源存在、大小 / mtime 未变、目标不存在、父目录可写。
  - 持久化变更单（ops 1–2 个），只应用这两/一个操作；其余元数据操作不生成。
- 变更单保留审计与撤销；重命名立即可见。

**Provider 设置**

- 行不存在时创建；`enabled` / `priority` 直接更新。
- 密钥字段按 Provider 归一化后加密存储：
  - TMDB：接受 `api_key` / `access_token`，按原键保存；两者都给则都保存（`build_providers` 会同时读取）。
  - Bangumi：接受 `token` 或 `access_token` 别名，统一保存为 `token`（`build_providers` 读取的键）。
- 空串表示保留已有密钥；`null` 表示清除；响应只返回 `credentials_configured` 与掩码。

**Emby / 通知测试**

- Emby 测试：用当前 `base_url` + API Key 请求 `/System/Info`（或等价轻量端点），返回延迟与错误信息；不修改配置。
- 通知测试：向已配置 webhook 发送 `notification.test` 事件；未配置返回 `ok=false` 与明确提示。

### 5.5 列表 DTO 与搜索

- `ItemSummaryDTO` 的元数据字段从 `metadata_json` 读取；`matched_title` 优先 `metadata.title`，缺失回退 `parsed_title`。
- 季集数在 `GET /api/items` 中批量计算，避免 N+1：
  - 对当前页的 tv 条目一次性查询直接子级（season / episode）与后代 episode；
  - 有 season 子级时 `season_count = season 子级数`，`episode_count = 后代 episode 数`；
  - 无 season 子级时 `season_count = distinct episode.season`（无则 1），`episode_count = 直接 episode 数`。
- `GET /api/items?q=` 扩展为匹配：
  - `parsed_title`
  - `source_path`
  - `metadata_json->>'title'`
  - `metadata_json->>'original_title'`
  - `metadata_json->'aliases'` 数组内的值（SQLite `json_each`）
- `ChangeSetDTO.items` 由 API 路由加载一次，传给 mapper；包含操作 `item_id` 的祖先链，保证前端能按顶层条目分组。
- `ItemHistoryDTO.items` 同理，包含历史操作引用到的条目与祖先。

### 5.6 静态托管

- `create_app` 中若 `settings.static_dir / "index.html"` 存在：
  - 挂载 `/assets` 到 `StaticFiles`；
  - 注册 SPA fallback：非 `/api/*`、非 `/assets/*` 的 GET 返回 `index.html`；
  - `/api/*` 未知路径仍返回 JSON 404。
- 开发环境静态目录不存在时完全跳过，不影响现有测试。
- Dockerfile 改为多阶段：`node:22-alpine` 构建 `frontend/dist`；运行阶段复制到 `/app/static`。
- README 补前端开发 / 构建 / 联调说明。

---

## 6. 前端设计

### 6.1 路由

| 路由 | 页面 |
|---|---|
| `/login` | 登录 / 首次初始化 |
| `/` | 首页：媒体库卡片、最近入库、各库最近添加 |
| `/libraries/:libraryId` | 媒体库：浏览 / 待审核 / 整理记录（`?tab=`） |
| `/libraries/:libraryId/review/:changesetId?` | 变更单审核工作台 |
| `/items/:itemId` | 条目详情 |
| `/activity` | 运行与活动（`?run=`） |
| `/settings/:section?` | 设置：端点 / Provider / 模板 / Emby / 通知 / 关于 |

- `createWebHistory`；FastAPI SPA fallback 支持直接刷新。
- 全局前置守卫：启动时读取 `/api/health` 与 `/api/auth/me`；未登录跳 `/login`；`needs_setup` 时登录页显示初始化入口。
- 404 与未知库 / 条目显示原型式空状态。
- 媒体库创建 / 编辑使用原型式四步向导模态框（首页与库菜单入口），不新增路由。

### 6.2 状态与数据

- Pinia `auth`：`user`、`csrfToken`、`expiresAt`、`needsSetup`、`bootstrap()`、`login()`、`setup()`、`logout()`。
- Pinia `ui`：菜单开关、搜索浮层、toast 队列、模态框栈。
- TanStack Query：
  - keys：`['libraries']`、`['library', id]`、`['items', libraryId, filters]`、`['item', id]`、`['item-tree', id]`、`['item-history', id]`、`['runs', filters]`、`['run', id]`、`['changesets', libraryId]`、`['changeset', id]`、`['settings']`、`['endpoints']`、`['health']`。
  - 默认 `staleTime: 15s`、`retry: 1`、`refetchOnWindowFocus: false`。
  - apply/undo 后轮询 `changeset` 直到终态；扫描后轮询 `run` 或连接 SSE。
  - 所有 mutation 成功后精确失效相关 key；避免整页刷新。
- API client：
  - `fetch` + `credentials: "same-origin"`；非 GET 自动带 `X-CSRF-Token`。
  - 解析 `ApiErrorDTO`，抛出带 `code/message/detail` 的错误；401 统一清空 auth 并跳登录；403 CSRF 失效时静默重新 `me()` 后重试一次。
  - 类型来自 `src/api/schema.d.ts`，由 `openapi-typescript` 从 `backend/tests/contracts/openapi.json` 生成；提交生成文件，并提供 `npm run gen:api`。
- SSE `useRunEvents(runId)`：
  - 原生 `EventSource('/api/runs/{id}/events')`，Cookie 自动携带。
  - 处理 `snapshot` / `log` / `progress` / `done` / `heartbeat`；保留日志数组、自动滚动、`Last-Event-ID` 由浏览器重连处理。
  - `done` 后关闭并失效 `run`、`runs`、`items`、`libraries`。

### 6.3 页面与组件映射

| 原型区域 | Vue 实现 | 数据来源 |
|---|---|---|
| 登录 / 初始化 | `LoginPage` + `SetupModal` | `/api/health`、`/api/auth/login|setup` |
| 顶栏 / 用户菜单 | `AppShell` + `TopBar` | auth store、libraries |
| 移动端底栏 | `MobileNav` | 路由 |
| 全局搜索浮层 | `SearchOverlay` | 各库 `/api/items?q=` |
| 首页库卡片 + 海报行 | `HomePage`、`LibraryCard`、`PosterCard` | `/api/libraries`、各库 items |
| 媒体库浏览 | `LibraryPage` + `Toolbar` + `PosterGrid` / `ItemTable` + `SelectionBar` | `/api/items` |
| 整理记录 | `LibraryHistory` + `ChangesetDrawer` | `/api/changesets` |
| 审核工作台 | `ReviewPage` + `ReviewList` + `OpCard` | `/api/changesets/{id}`、PATCH op、apply/undo |
| 条目详情 | `ItemPage` + Hero + tabs | `/api/items/{id}`、children、candidates、files、history |
| 运行与活动 | `ActivityPage` + `StageStepper` + `RunStats` + `LogView` | `/api/runs`、SSE |
| 设置 | `SettingsPage` + 分区组件 | `/api/settings`、`/api/endpoints` |
| 模态框 / 抽屉 / toast | `ModalHost`、`ChangesetDrawer`、`ToastHost` | ui store |

### 6.4 关键流程

**识别**

1. 库页“增量识别 / 全量识别” → `POST /api/libraries/{id}/runs`。
2. 立即进入活动页或显示 `RunStrip`；SSE 更新 stage / stats / logs。
3. 完成后失效 items / libraries；用户手动“生成变更单”。

**生成变更单**

1. 浏览页选择单部 / 多部，或条目详情 / 空审核页触发。
2. `POST /api/changesets { library_id, item_ids? }`。
3. 成功跳转审核工作台；`NO_CHANGES` 显示提示。
4. `apply_policy=auto` 的库会立即应用高分操作；剩余 pending 操作留在工作台。

**审核**

1. 加载变更单详情；用 `ChangeSetDTO.items` 建立 `id → summary` 映射，按顶层条目分组操作；剧集展开单集操作并标注 `SxxExx`。
2. 勾选条目 / 操作；编辑目标路径 → `PATCH /api/changesets/{id}/operations/{opId}`，失败显示字段错误与预检信息。
3. “应用选中操作” → 二次确认 → `POST apply { op_ids }` → 轮询详情。
4. 应用完成的变更单可“撤销本次应用” → `POST undo { op_ids? }`。

**单条目操作**

- 扫描本条目：`POST /api/items/{id}/scan`，展示运行进度。
- 重新刮削：`POST /api/items/{id}/rescrape`，展示运行进度。
- 手动匹配：候选来自详情；选择 → `POST /api/items/{id}/match`。
- 重命名：确认目标路径 → `POST /api/items/{id}/rename` → 轮询变更单。
- 忽略 / 恢复：`POST /api/items/{id}/ignore|restore`。
- 应用 / 撤销：`POST /api/items/{id}/apply|undo`。

**批量**

- 生成变更单：后端原生支持 `item_ids`。
- 忽略所选：逐条调用 ignore（可并发 4 个）。
- 识别所选：串行提交单条目扫描并轮询到终态；界面上显示队列进度。已知限制：离开页面会继续后端运行，但前端不再自动串行下一项。

**设置**

- 端点：列表 / 新建 / 删除 / 测试连接（`POST /api/endpoints/{id}/test`）。
- Provider：读取 `/api/settings`，保存 `PUT /api/settings/providers`；密钥留空保持不变。
- 模板：编辑当前模板列表后 `PUT /api/settings/templates`；实时预览在本地做占位替换。
- Emby：基础地址、API Key、按库映射表；保存 `PUT /api/settings/emby`；测试 `POST /api/settings/emby/test`。
- 通知：Webhook、启用；保存 `PUT /api/settings/notifications`；测试 `POST /api/settings/notifications/test`。
- 关于：`/api/health` 版本 / 数据库 / worker 状态。

### 6.5 数据映射规则

- `kind=tv` 在 UI 显示为“电视剧 / 动漫 / 剧集”，由所属库 `media_type` 决定；`season` 作为中间层，列表只展示 `movie` / `tv`。
- 条目标题为空时回退到源文件名去扩展名；卡片标题优先 `matched_title`，其次 `title`。
- 状态映射沿用原型 `statusMeta` 文案与色调；新增变更单、运行状态映射。
- 置信度 `null` 显示 `—`，按 low 处理；`<60` 红、`60–89` 黄、`≥90` 绿。
- 统计：库条目数使用 `stats.item_count`；待审核使用 `stats.review_count`，存在活动变更单时优先显示 pending 操作数。
- 时间：后端 UTC ISO；按 `settings.general.tz` 用 `Intl.DateTimeFormat('zh-CN')` 展示。
- 运行进度：优先使用 SSE `progress.percent`；无 progress 时 stage 映射为 `scan 25% / parse 50% / scrape 75% / done 100%`。
- 变更单操作文案：`mkdir` 建目录、`rename` 重命名、`move` 移动、`upload` 上传、`write_text` 写入；`role` 补充 NFO / 海报 / STRM / 字幕。
- 候选：展示 `score` + `reason` + Provider；不伪造五维特征条，改用单条置信度条与理由文本。
- 预览：按库命名模板在前端做占位替换，NFO / STRM 用元数据生成示例；明确标注“前端预览，实际以后端为准”。
- 整理记录：条目详情用 `/api/items/{id}/history`；库级历史用 `/api/changesets` + 抽屉。

### 6.6 视觉系统

DaisyUI 自定义主题 `mediaspider`（dark）：

| 令牌 | 值 | 用途 |
|---|---|---|
| `base-100` | `#0a0c10` | 页面背景 |
| `base-200` | `#11151b` | 面板 |
| `base-300` | `#171c24` / `#1f2631` | 次级表面 / 控件 |
| `base-content` | `#f2f5f9` | 主文本 |
| `primary` | `#00a4dc` | 强调色 |
| `primary-content` | `#00131b` | 强调色上的文字 |
| `secondary` | `#5b9dff` | 次级蓝 |
| `accent` | `#7bd0ee` | 高亮 |
| `success` | `#2dbe7f` | 已整理 |
| `warning` | `#f5a524` | 待审核 |
| `error` | `#f05a5a` | 失败 |
| `neutral` | `#1f2631` | 中性徽章 |
| `--radius-*` | 8 / 12 / 18px | 控件 / 面板 / Hero |

- 字体：Inter + Noto Sans SC / PingFang SC / Microsoft YaHei；等宽 JetBrains Mono。
- 背景：原型的双径向渐变叠加 `--bg`，用 CSS 变量实现。
- 组件：
  - 按钮：`btn` + `btn-primary` / `btn-outline` / `btn-ghost` / `btn-error`；尺寸 36/30px。
  - 徽章：`badge` + 自定义 `tone-*`（amber/green/red/blue/brown/neutral/accent），带图标。
  - 面板：`bg-base-200 border border-white/8 rounded-xl p-4`。
  - 导航：`tabs tabs-border`；筛选 chips 自定义。
  - 表单：`input` / `select` / `textarea` + `field` 布局；`toggle` / `checkbox`。
  - 弹层：DaisyUI `modal` / `drawer` / `dropdown` / `menu`，补齐动画与焦点管理。
- 自定义样式仅保留 Tailwind 不适合表达的部分：海报渐变、拼贴、Hero 背景、滚动条、关键帧、safe-area。
- 响应式断点：`sm 640`、`md 860`、`lg 1100`、`xl 1280`；640 以下启用移动底栏、单列、底部弹层。
- 可访问性：跳过导航链接、清晰 focus ring、`aria-*`、状态图标 + 文本、模态框 focus trap、Escape 关闭、`prefers-reduced-motion`。

### 6.7 与原型的有意差异

- 真实海报替代纯渐变占位（无海报时仍用渐变）。
- 候选卡不展示五维特征条，改为分数 + 理由 + Provider。
- 设置页 Provider 语言选择显示为固定说明；Emby “自动刷新”显示为常开说明（后端配置后即刷新）。
- Emby 配置使用后端的按库映射表，而不是单个“媒体库 ID”输入框。
- 审核页数据来自变更单，而不是条目本地生成的模拟操作；条目级“应用 / 撤销”是变更单操作的便捷入口。
- 批量识别为前端串行，不是后端一次批量运行。

---

## 7. 验收与测试

### 7.1 后端

- 新增接口的 API 测试：鉴权 / CSRF、状态守卫、子树级联、路径越界、库忙冲突。
- rescrape：Provider 缓存绕过、override 优先、运行统计、retry 保留 kind。
- rename：已应用条目、同目录 / 跨目录、tv 拒绝、多视频拒绝、路径穿越拒绝、变更单审计、只应用重命名操作。
- apply/undo：movie 与 tv 子树、无变更 409、只动选中操作、部分失败。
- 列表 DTO：海报 / 匹配标题 / 季集数；`q` 命中匹配标题与别名。
- 变更单 `items` 祖先链完整；条目历史分页正确。
- Provider 设置：TMDB / Bangumi 密钥归一化、掩码、清除、空串保留。
- Emby / 通知测试接口：成功、未配置、远端错误。
- 迁移：`0003` 升级 / 降级 / 幂等。
- OpenAPI 快照更新并断言新路径存在。
- 全量：`uv run ruff check .`、`uv run mypy app`、`uv run pytest`。

### 7.2 前端

- 单元测试（Vitest + Vue Test Utils）：
  - 条目 / 状态 / 操作映射、置信度、时间格式化。
  - 变更单操作按顶层条目分组、祖先链缺失时的回退。
  - 命名模板预览。
  - API client 的 CSRF、错误解析、401 行为。
- 类型与构建：`npm run typecheck`（vue-tsc --noEmit）、`npm run build`。
- 浏览器验收（Playwright MCP）：
  1. 首次启动 → 初始化管理员 → 登录。
  2. 添加本地端点 → 创建电影库 → 浏览空状态。
  3. 放入样例文件 → 增量识别 → 条目出现 → 详情 / 文件 / 候选。
  4. 生成变更单 → 审核 → 编辑目标路径 → 应用 → 撤销。
  5. 条目重命名、忽略 / 恢复、重新刮削、单条目应用 / 撤销。
  6. 设置页读取 / 保存模板、通知、Provider 配置、Emby 测试（无真实密钥时显示“未配置”）。
  7. 桌面 1440px 与移动 390px 截图对照原型。
- 视觉对照：以原型为基准逐屏检查，允许真实数据造成的差异。

### 7.3 完成定义

- 后端全部测试与静态检查通过。
- 前端 typecheck、Vitest、build 通过。
- FastAPI 托管构建产物的集成测试通过；Docker 构建在环境允许时验证。
- 主路径浏览器验收通过并有截图 / 记录。
- `docs/design.md`、`backend/README.md`、OpenAPI 快照同步。

---

## 8. 实施顺序

1. 后端 DTO / 迁移 / 接口 + 测试；更新 OpenAPI 快照。
2. 前端脚手架、主题、API client、auth、AppShell。
3. 首页 / 媒体库浏览 / 搜索。
4. 库创建 / 编辑向导。
5. 条目详情、历史与单条目操作。
6. 运行 / SSE / 活动页。
7. 变更单审核 / 应用 / 撤销 / 历史抽屉。
8. 设置页。
9. 静态托管、Docker、文档。
10. 全量验证与视觉校准。

---

## 9. 风险与对策

| 风险 | 影响 | 对策 |
|---|---|---|
| Vue Router 5 / Pinia 4 是较新主版本 | 脚手架 API 偏差 | 锁定版本；先做最小路由 / store 冒烟再铺量 |
| DaisyUI 主题与原型的像素差异 | 视觉不达标 | 先建 token 与基础组件，逐屏截图对照；允许用任意值补齐关键尺寸 |
| 后端便利接口触碰状态机 | 回归 | 每个接口先写失败测试；复用现有 service，不直接改文件 |
| 批量扫描无后端批量范围 | “识别所选”体验受限 | 前端串行 + 进度提示；后续可扩展 `scope_item_ids` |
| 候选特征不完整 | 候选卡信息少于原型 | 用分数 + 理由替代，不伪造数据 |
| SSE 断线 / 长时间运行 | 进度丢失 | EventSource 自动重连；页面重新进入时重新订阅并回放日志 |
| DTO 扩展影响现有客户端 / 快照 | 契约漂移 | 只做增量字段；更新 OpenAPI 快照与契约测试 |
| 无 Provider 密钥 | 识别结果停在待审核 | 设置页明确“未配置”；运行日志给出提示；不阻塞 UI |

---

## 10. 构建者已做的决定（请重点检查）

1. **列表 DTO 扩展**：为真实海报和剧集副标题，`ItemSummaryDTO` 增加海报、匹配标题、原名、类型、评分、时长、季集数；批量计算季集数，避免 N+1。
2. **审核分组**：`ChangeSetDTO` 直接带 `items`（操作条目 + 祖先链），前端不索引整库。
3. **重命名实现**：不依赖 planner 生成视频操作；为已应用条目和跨目录目标合成 `mkdir` + `rename`/`move`，仍走变更单。
4. **Provider 密钥**：Bangumi 的 `access_token` 归一化为内部 `token`；TMDB 保留 `api_key` / `access_token`；空串保留、null 清除。
5. **搜索**：`q` 扩展到匹配标题与别名，满足原型的“标题、原名或文件名”。
6. **媒体库向导**：纳入范围；创建 / 编辑 / 删除 / 测试连接都在 UI 中；编辑时类型与端点只读（后端不支持改这两项）。
7. **条目历史**：新增 `GET /api/items/{id}/history`，让详情页“整理记录”标签有真实数据。
8. **设置测试**：新增 Emby / 通知测试接口；“搜索语言”和 Emby“自动刷新”作为只读说明，不新增后端字段。

## 11. 留给实现者的决定

- 组件拆分粒度、CSS 任意值与 DaisyUI 组合的具体写法。
- 前端目录内文件命名、测试文件组织。
- 变更单操作分组的展示细节（哪些容器操作跟随顶层条目显示）。
- 批量忽略的并发数（默认 4）。
- 空状态文案的微调。

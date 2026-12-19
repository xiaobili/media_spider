# 删除数据库缓存设计

日期：2026-12-19

## 意图

为媒体库以及每个剧集 / 电影 / 动漫条目提供「删除数据库缓存」操作：清除本地数据库对该媒体库或条目的扫描、解析与匹配记录，让下次识别重新从端点发现、解析并刮削。不改动端点或磁盘上的任何实际文件，也不删除 `provider_cache` 的外部 Provider 响应缓存。

## 范围

### 包含

- 媒体库级清除：删除该库全部 `media_items`（级联 `media_files`、`candidates`、子条目）以及该库全部 `overrides`。
- 条目级清除：删除该条目及其子树（季 / 单集）的 `media_items`（同样级联 `media_files`、`candidates`），并删除该条目对应的人工匹配 `overrides`。
- 并发保护：媒体库存在 `queued` / `running` 的运行任务，或存在 `applying` 状态的变更单时，拒绝清除并返回 `409 LIBRARY_BUSY`。
- 前端入口：
  - 媒体库页头部「更多操作」菜单新增「删除数据库缓存」。
  - 条目卡片（`PosterCard`）菜单新增「删除数据库缓存」。
  - 条目详情页（movie / tv 顶层条目）操作区新增「删除数据库缓存」。
  - 操作前弹出确认框，明确说明只删除本地数据库记录、不删除媒体文件，下次识别会重新扫描。

### 不包含

- 不删除 `provider_cache` 行。
- 不删除媒体库配置、命名模板、运行记录（`runs` / `run_logs`）、变更单与操作历史（`change_sets` / `change_ops`）；关联的 `scope_item_id` / `item_id` 由外键 `ON DELETE SET NULL` 自动置空。
- 不删除 `target_artifacts`、备份记录或 `settings`。
- 不删除端点 / 磁盘上的任何文件（视频、字幕、NFO、海报、STRM 等）。
- 不批量多选清除。

## 方案

采用「硬删除本地关联记录 + 外键级联 + 手动删除 override」：

1. `DELETE /api/libraries/{library_id}/cache`
   - 校验库存在、无进行中任务 / applying 变更单。
   - 统计并删除该库全部 `media_items`（SQLite 外键级联删除子条目、`media_files`、`candidates`），删除该库全部 `overrides`。
   - 返回 `{ deleted_items, deleted_overrides }`。
2. `DELETE /api/items/{item_id}/cache`
   - 校验条目存在、其所属库无进行中任务 / applying 变更单。
   - 收集条目子树并删除其 `media_items`（级联子记录）。
   - 若条目为顶层 `movie` / `tv`，按 scraper 的覆盖指纹规则计算该条目的 override 指纹（标题候选取 `parsed_title` / `original_title` / `aliases`，电影带视频文件大小档位），删除匹配的 `overrides`。
   - 返回 `{ deleted_items, deleted_overrides }`。
3. 两个接口都要求认证与 CSRF，与服务端其他写操作一致。

备选方案及排除原因：

- **软删除 / 标记 missing**：保留记录，不满足「清除本地数据库记录、重新扫描重建」的目标，也可能继续占用候选与匹配状态。
- **复用重新刮削**：只覆盖匹配结果，不清理扫描记录、候选与人工匹配，无法真正重置本地数据。
- **后台任务异步清理**：单库数据量在 SQLite 本地操作中可同步完成，异步会增加状态与 UI 复杂度。

## 实现要点

- 新增 `app/services/cache_service.py` 承载清除逻辑与并发检查，API 层只做参数与响应映射。
- `overrides` 的指纹计算复用 `app.pipeline.scraper.override_fingerprint` 与 `_local_titles` 等价逻辑，避免与匹配时写入的键不一致。
- 前端 API 调用后失效 `items`、`item`、`item-tree`、`item-history`、`libraries`、`changesets` 查询；在条目详情页清除成功后跳回所属媒体库。
- 更新 OpenAPI 契约快照与路由断言。

## 验证

- 后端 API 测试：库级 / 条目级删除计数、子条目与 `media_files` / `candidates` / `overrides` 级联、其他库与 `provider_cache` 不受影响、404、CSRF、存在运行中任务或 applying 变更单时返回 409。
- 前端测试：`PosterCard` 菜单触发 `clearCache` 动作。
- 运行后端 pytest、前端 vitest 与类型检查。

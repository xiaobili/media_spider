# M5 置信度门控设计

日期：2026-12-10
状态：待批准
上位文档：`docs/design.md` §2.1 / §13、`docs/backend-design.md` §7.8 / §8.4.3 / 附录 A.5

## 1. 意图

M5 把现有“全部人工审核”的计划流程升级为按置信度门控：稳定库设为 `apply_policy=auto` 后，创建变更单时立即自动应用高分操作，低分与硬规则命中的操作留在同一变更单中构成例外队列，用户只处理引擎没把握的部分。

成功标准：一个 `auto` 库执行“生成变更单”后，无需额外确认即可完成高分文件的整理；低分/异常操作仍可见、可人工应用；全过程可通过现有 API/CLI 审计。

## 2. 目标与非目标

**目标**

- 计划阶段为每个操作写入所属条目的置信度与匹配状态。
- 按库阈值把 pending 操作分类为 `auto` / `review` / `suspect`。
- `auto` 库创建变更单后自动应用 `auto` 操作；其余保持 pending。
- 例外队列可查询且可编辑：变更单操作带 `gate` 字段，auto 应用后剩余 pending 操作仍可 PATCH 路径/启停，`stats.auto` / `stats.review` 准确。
- 覆盖 API、CLI、验收测试与文档。

**非目标**

- 不新增调度器、定时任务、目录监控（M6）。
- 不改打分算法本身（M1a 已完成）；M5 只消费置信度。
- 不引入新数据库表或迁移；门控元数据写入现有 `change_ops.payload_json`。
- 不改人工审核 UI。

**反目标**

- 不允许 `review_all` 库出现任何自动写操作。
- 不允许 `needs_review` / 失败条目的操作因高分被自动应用。
- 不允许自动应用把变更单直接标记为 `applied` 而隐藏未审核操作。

## 3. 约束

- `libraries.apply_policy`、`auto_threshold`、`review_threshold` 已存在并有 DTO 校验（`auto >= review`）。
- `changesets.stats_json` 已有 `auto` / `review` 字段；当前 `auto=0`、`review=全部 pending`。
- 执行器与 `begin_apply` 已支持按 `op_ids` 子集应用；`partially_applied` 可变更为 `applying`。
- `ChangeOpDTO` 新增字段必须可选，符合 §7.11 DTO 规则；OpenAPI 快照需更新。
- 单用户、单进程；自动应用仍在 `ApplyManager` 后台任务中执行。

## 4. 候选方案

| 方案 | 行为 | 取舍 |
|---|---|---|
| A. 创建变更单即自动应用（已选） | `auto` 库 POST /changesets 或 CLI plan 后，后台立即应用 `auto` 子集 | 最贴近“设置一次后自动整理”；计划动作会产生真实写入，需明确 UI 提示 |
| B. 显式触发 | 计划只分类，另需 `auto=true` / `plan --auto-apply` | 更安全，但不是设计文档描述的自动模式 |
| C. 仅分类，M6 执行 | M5 只做统计与队列 | 范围最小，但无法验收“一键自动整理” |

选择 A。理由：设计文档把自动模式定义为库级策略，`stats.auto/review` 也表明创建时即完成门控；显式触发会让 `apply_policy=auto` 名不副实。

## 5. 详细设计

### 5.1 计划阶段：置信度与匹配状态传播

`Planner` 为每个生成的 `OperationDraft` 填充：

- `confidence`：视频/字幕取顶层条目（movie 或 tv）的 `MediaItem.confidence`；NFO/海报/STRM 同样继承顶层条目置信度；`None` 视为不可自动。
- `payload["gate_status"]`：顶层条目 `status`（movie 或 tv），用于硬规则判断。单集状态不参与门控。
- `payload["gate_hard_rule"]=true`：顶层条目的本地年份与已选 Provider 元数据年份相差 > 2。
- `mkdir` 操作属于基础设施，不携带 `gate_status`。

不修改现有 `payload["item_status"]`（撤销时用于恢复条目状态）。

### 5.2 分类规则

新增 `app/services/gating_service.py`，纯函数、无 I/O：

```
classify(confidence, gate_status, hard_rule_blocked, auto_threshold, review_threshold)
    -> "auto" | "review" | "suspect"
```

- `gate_status` 不在 `{matched, planned, applied}` → `review`（硬规则：`needs_review`、`failed`、`parsed`、`discovered` 等一律不自动）。
- `hard_rule_blocked`（年份差 > 2）→ `review`，即使阈值被调低也不自动。
- `confidence is None` → `review`。
- `confidence >= auto_threshold` → `auto`。
- `confidence >= review_threshold` → `review`。
- 否则 → `suspect`。

`hard_rule_blocked` 由 Planner 在计划期从顶层条目计算：本地 `item.year` 与已选 Provider 元数据 `metadata_json["year"]` 相差 > 2 时为真，写入 `payload["gate_hard_rule"]=true`。类型不匹配在刮削阶段已被淘汰，不重复判断；无候选条目状态不是 `matched`，由状态允许列表拦截。

基础设施 `mkdir`：若本变更单存在至少一个用户操作的 `auto`，则随自动子集一起应用（标记为 `auto`）；否则归入 `review`。目录创建幂等、不覆盖内容。

`apply_policy != auto` 时：所有 pending 操作 `gate=review`，`stats.auto=0`，行为与 M4 完全一致。

分类结果写回每个操作：`payload_json["gate"] = auto|review|suspect`。只对 pending 操作写 gate；预检 skipped/failed 操作不写、不进入统计。

`stats` 语义（分类快照，非实时队列长度）：

- `auto` = 有 `gate=auto` 的操作数，操作后续 applied/failed 仍保留 gate 并继续计数
- `review` = 有 `gate∈{review,suspect}` 的操作数
- `selected` 仍为当前 pending 数；`ops` 仍为操作总数
- `update_operation` 重算 stats 时按 gate 统计，不因操作被应用而减少 auto/review；新启用的操作若无 gate，现场分类

### 5.3 自动应用流程

**API** `POST /api/changesets`：

1. `create_changeset` 完成计划、预检与分类并提交。
2. 路由取出 gates 为 `auto` 的 pending 操作 id。
3. 若 `changeset.policy == "auto"` 且存在 auto id 且 `apply_manager` 可用：
   - `begin_apply(db, changeset_id, op_ids=auto_ids)`；若库忙等 `AppError`，保持 `planned`。
   - `apply_manager.start_apply(changeset_id, auto_ids)`。
4. 返回 201；状态可能已是 `applying`。

后台执行完成后：全部成功且无剩余 pending → `applied`；仍有 review 操作 → `partially_applied`。用户可再次 `POST /apply` 应用剩余操作。

**自动应用被跳过（库忙）的信号**：不新增 API 字段。响应为 `policy=auto`、`status=planned`、`stats.auto>0` 即表示“已分类但未自动执行”；客户端可稍后对同一变更单调用 apply。CLI 在 JSON 输出中增加 `auto_apply: "started" | "skipped_busy" | "none"` 便于脚本判断。

**执行失败**：

- 单个 auto 操作失败：保留 `failed` 与 error，不自动改回 pending；重试需重新计划（M6 失败队列再接重试）。它会出现在变更单详情中供审计。
- 后台任务整体异常：`ApplyManager._fail` 若仍有 pending 操作，将变更单标记为 `partially_applied` 而不是 `failed`，保证例外队列仍可编辑/应用；没有 pending 时才标记 `failed`。

**CLI** `mediaspider plan`：

- 创建后按同样规则取 auto id。
- 存在 auto id 时执行 `begin_apply` + `ApplyManager.start_apply` 并轮询到终态，输出最终 `status`、`stats` 与 `auto_apply`。
- 无 auto id 时保持现有“仅计划”输出，`auto_apply="none"`。
- 库忙导致 begin_apply 失败时输出 `auto_apply="skipped_busy"`，退出码 0（变更单已创建）。

失败隔离沿用执行器：单操作失败不阻塞其他操作；Emby 刷新仍在 apply 完成后触发。

### 5.4 例外队列

不新增路由。队列定义为：

- 变更单内 `status=pending` 且 `gate ∈ {review, suspect}` 的操作；`GET /api/changesets/{id}` 返回的 `ChangeOpDTO` 新增可选 `gate` 字段。
- `failed` 操作不属于可应用队列，但仍在变更单详情中带 error 展示。
- 识别阶段的异常仍通过 `GET /api/items?status=needs_review` 查询（已有能力）。
- `stats.auto` / `stats.review` 提供概览。

**队列可编辑**：`PATCH /api/changesets/{id}/operations/{op_id}` 的允许状态从 `planned` 放宽到 `planned` 与 `partially_applied`，且只允许修改 pending 操作。修改后重新预检并重算 stats；这样自动应用后剩下的低置信度操作仍可改路径/禁用，而不是只能原样应用。`suspect` 只表示“低于 review_threshold”，仍可人工应用，不自动拒绝。

### 5.5 边界情况

- 自动子集为空：不调用 apply，变更单保持 `planned`。
- 全部操作 auto：后台执行后 `applied`。
- 混合：`partially_applied`，review 操作保留 pending。
- 库忙：跳过自动应用，变更单保持 `planned`，stats 仍显示 auto/review。
- 预检失败/跳过：不进入 auto 子集，也不计入 auto/review。
- 阈值调整：只影响之后创建的变更单；已有变更单的 gate 不变。
- 撤销：沿用现有按操作/整单撤销；自动应用的子集可撤销。
- `needs_review` 条目人工纠正后如状态变为 `matched`、置信度 100，可按策略自动应用。

## 6. 测试与验收

- 单元：`gating_service` 阈值边界（==auto、==review、None、硬规则状态、infra 折叠）。
- 集成/API：
  - auto 库 + 高分电影 → POST changeset 后文件被移动，最终 `applied`，`stats.auto>0`。
  - auto 库 + 高分与中分混合 → 高分应用、中分 pending，`partially_applied`，详情中 `gate=review`，再次 apply 剩余操作成功。
  - `review_all` 库 → 不自动应用，`stats.auto=0`。
  - `needs_review` 条目即使 confidence=100 也不自动。
- CLI：`plan` 在 auto 库自动完成并输出终态；review_all 库行为不变。
- 全量 `pytest` / `ruff` / `mypy` / Docker healthy。

## 7. 留给实现者的决定

- 分类函数的模块命名与内部签名。
- 统计是否把 infra mkdir 计入 `ops`（保持与现有 `ops=len(operations)` 一致）。
- 测试数据的具体文件结构与断言细节。
- 文档更新位置与措辞（backend-design / README）。

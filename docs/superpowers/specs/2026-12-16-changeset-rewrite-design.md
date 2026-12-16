# 变更单生成 / 执行 / 撤销 重写设计

> 日期：2026-12-16
> 范围：`pipeline/planner.py`、`pipeline/executor.py`、`services/changeset_service.py`、`workers/apply_manager.py` 及相关的数据模型、API 映射与前端状态展示。
> 决策：采用方案 B（分层 Planner + 显式目标产物状态）；旧数据库中的变更单、操作与备份记录直接清空，不做兼容迁移。

## 1. 意图与动机

现有变更单链路存在四个互相纠缠的问题：

1. **Planner 臃肿耦合**：`planner.py` 约 1370 行，`plan()` 在一个 170 行的循环里串起命名、视频/伴随文件、元数据、目录推导、冲突解决与预检；增删操作类型需要动整条链路。
2. **变更单生成慢**：命名冲突解决逐个 `await _resolve_target`；预检对每个操作单独 `stat`，并发仅 8；一个目录可能被多次列目录。
3. **重复写入**：写入去重依赖回查历史 `ChangeOp.payload_json` 中的 `written_size / written_mtime_ms`。写入后 `stat` 失败（字段为 `None`）、`mtime` 变化、历史操作不是 `applied`、同一变更单内重复目标等情况都会导致相同内容反复排队写入。上传仅比较文件大小，既会重复上传，也会在“大小相同内容不同”时错误跳过。
4. **撤销不可靠**：`inverse_json` 分散在 apply 各分支临时拼装；`move` 类反向操作忽略 target context；上传后的删除 inverse 无内容校验；撤销顺序依赖操作数组顺序而非路径依赖；撤销失败后状态与审计语义混乱。

目标是一次重写把四件事一起理顺，同时保持对用户可见的变更单审核/应用/撤销语义与现有 API 形状基本一致。

## 2. 目标

- 规划逻辑拆成职责单一的阶段，每阶段输入输出明确、可单独测试；`Planner` 只做编排。
- 生成阶段对远端端点的调用次数只与**涉及的目录数和端点数**相关，不随条目数线性增加；同一目录一次规划只列举一次。
- 相同内容（文本按规范化内容哈希，上传按来源 URL + 内容哈希）不会重复写入或上传，包括同一变更单内与跨变更单；外部修改仍能被检测并重写。
- 撤销具备明确的前置校验与幂等语义：内容被外部修改时拒绝删除；反向移动使用正确的端点上下文；路径依赖的移动/重命名按拓扑序撤销；中断后可安全重试。
- 变更单、操作与撤销的持久化状态和实际文件状态一致，失败后不会留下“记录说已写、文件没写”或反之的模糊状态。

## 3. 非目标

- 不改变「识别阶段只读、执行阶段写入」的总体流水线划分。
- 不改变审核 UI 的交互流程（生成变更单 → 审核/编辑 → 应用 → 撤销/重试）。
- 不引入新的操作类型（仍为 `mkdir / rename / move / write_text / upload`）。
- 不改变自动应用门控（`auto / review / suspect`）的阈值判定规则。
- 不保留旧变更单历史，也不迁移旧 `inverse_json`。

## 4. 反目标

- 不在执行器里堆更多针对特定 bug 的特判来维持旧的 JSON 协议。
- 不用“下载目标文件比较内容”作为常规去重手段（OpenList / Quark 下载有速率限制；只在空间极小且确有必要时作为兜底）。
- 不把目录快照做成长期缓存（跨请求失效复杂且易产生陈旧判断）；只在单次规划/预检内共享。

## 5. 约束

- 后端 Python 3.12，FastAPI + SQLAlchemy async + SQLite + Alembic；前端 Vue 3 + TypeScript（OpenAPI 生成类型）。
- 端点抽象保持 `MediaEndpoint` 协议（`local` / `openlist`），不绕过适配器直接操作文件系统。
- 所有 HTTP 契约由 `contracts/openapi.json` 与前端 `schema.d.ts` 约束；变更单状态机与现有字段（`stats`、`gate`、`reason`、`enabled`、`applied_at` 等）继续保留。
- 现有并发语义保持：条目内保序、条目间受 `libraries.write_concurrency` 与 `endpoint.concurrency_limit` 限制；同库同时只允许一个应用/撤销任务；同库有识别运行时拒绝应用。
- 数据库迁移必须在已有库上可执行；本次明确允许清空变更单相关表。

## 6. 方案选择

- **方案 A（未选）**：原地拆函数、修 bug、加哈希去重。改动小，但松散的 JSON 协议与历史回查式去重仍然存在，问题会再次积累。
- **方案 B（选定）**：分层 Planner + 显式目标产物状态表（`target_artifacts`）+ 强类型 payload/inverse + 路径依赖调度。保住了审核界面与操作模型，四个痛点从结构上解决。
- **方案 C（未选）**：声明式目标态对账（计算目标树与端点快照 diff）。去重与速度最强，但与“按条目审核的操作列表”模型差异最大，部分失败/撤销语义重建成本高。

## 7. 设计

### 7.1 数据模型

#### 新增 `target_artifacts`（文件名 `target_artifacts`）

记录“我们已知某个目标路径上存在什么内容”，是去重与撤销校验的唯一事实来源，不再从历史 `change_ops.payload_json` 反查。

| 列 | 说明 |
|---|---|
| `endpoint_id` | 目标端点 ID |
| `target_root` | 目标 root（`root_path`，规范化为 `/` 开头、无尾斜杠）；与库自身端点同路径时按库 `root_path` 归一 |
| `path` | 相对 `target_root` 的逻辑路径 |
| `content_sha256` | 规范化内容哈希（文本/上传都记录；来源 URL 可同时记录） |
| `source_url` | 上传来源 URL（仅 upload；本地文件路径不作为跨规划稳定标识） |
| `size` / `mtime_ms` | 写入后观测到的目标文件大小与 mtime（可空） |
| `last_op_id` / `last_changeset_id` | 最后写入它的操作/变更单（可空，撤销后清空或指向前一次） |
| `updated_at` | 最近更新时间 |

主键 `(endpoint_id, target_root, path)`。同时新增索引 `(endpoint_id, target_root)`。

统一用 `TargetKey` 值对象表示 `(endpoint_id, target_root, path)`，提供从 `payload.target` 上下文与库默认端点构造 key 的唯一入口，消除现有“缺省 target 等价于库端点”的散落判断。

#### `change_ops` / `change_sets`

- 表结构基本保留，`change_ops` 增加 `content_sha256` 可空列（便于查询与排障；payload 内也保留）。
- `OpStatus` 增加 `undone = "undone"`，用于区分“撤销完成的操作”和“从未应用、待应用的 pending”。撤销成功的操作置为 `undone` 并清空 `inverse_json`、`applied_at`；`retry`、`apply` 只处理 `pending/running/failed`，不碰 `undone`。`ChangeSetStatus` 不变。
- 旧的 `change_ops`、`change_sets`、`backups` 数据在迁移中清空；`BackupStore` 备份文件目录在应用启动时按“数据库中不存在的备份 ID”做一次 best-effort 清理。

#### 强类型 payload / inverse

在 `pipeline/planning/models.py`（或等价模块）用 Pydantic 定义：

- **OperationPayload**（按 `kind` 区分的联合模型，公共字段 `reason`、`enabled`、`gate`、`target` 上下文）：
  - `MkdirPayload`：`target`
  - `MovePayload`：`source` 上下文（可缺省=库端点）、`source_size`、`source_mtime_ms`
  - `WriteTextPayload`：`target`、`content`、`content_sha256`、`role=strm` 时的特殊标记（`url_strategy`、`content_template`、`playback_endpoint_id`、`playback_path`）
  - `UploadPayload`：`target`、`source_url`（或 `local_path`）
- **Inverse**（判别联合，落库前校验、读库后校验；未知/畸形 inverse 视为不可撤销并给出明确错误）：
  - `MoveInverse`：`source`、`target` 及各自的端点/root 上下文
  - `DeleteInverse`：`target` 上下文、`path`、写入后观测到的 `size`、`mtime_ms`（可空）
  - `RestoreBackupInverse`：`target` 上下文、`path`、`backup_id`、`backup_sha256`（备份本地字节哈希，用于校验备份文件完整性，不涉及远端读取）
  - `RmdirInverse`：`target` 上下文、`path`
  - `NoneInverse`：写入内容与目标已一致或已有 STRM 被保留时使用
- **内容哈希的使用边界**：
  - **规范化内容哈希**（`content_sha256`）：只用于「计划内容是否与已知目标内容等价」的去重，NFO 忽略 `dateadded`，其余文本按 UTF-8 字节；上传在下载来源文件后计算并记录。存入 `target_artifacts` 与操作 payload。
  - **撤销不依赖远端内容哈希**：OpenList 不提供文件 hash，下载大文件校验不可接受。撤销删除依赖 `target_artifacts` 记录的归属（`last_op_id`）与写入后 stat（`size` / `mtime_ms`），不再读取目标内容。
  - 所有写入/比较统一走 `canonical_text_digest(content)` 与 `text_content_matches(bytes, content)`；除覆盖已有目标需要备份时读取目标（受 20 MiB 上限约束）外，生成、预检、撤销都不会读取目标文件内容。

### 7.2 规划阶段（`pipeline/planning/`）

`Planner` 变为薄编排器，按顺序执行可独立测试的阶段：

1. **输入快照（`load_inputs`）**：一次性批量读取库的 `media_items`、`media_files`、命名模板、`strm_options`、目标端点与库配置；不做任何远端 I/O。
2. **目录快照（`DirectorySnapshot`）**：
   - 收集本次规划可能涉及的所有真实目录：各源文件所在目录、渲染出的目标父目录、元数据/STRM 目标目录（含所有镜像/STRM 目标端点）。
   - 按 `(endpoint_id, target_root, 目录)` 去重后**并发**列举一次（分页取完），受端点上已有的并发上限约束；失败的目录记录状态（不存在 / 不可用），不可用导致相关操作预检失败。
   - 提供内存查询：`entries(dir)`、`exists(path)`、`info(path)`；后续命名冲突与预检都读它，不再逐个 `stat`/`list_dir`。
3. **目标命名（`plan_target_naming`）**：基于输入与快照，纯内存计算视频及伴随文件的目标路径；冲突解决使用阶段内 `reserved` 集合 + 快照做后缀递增，不再 await。产出视频目标、伴随目标、`leaf_records` 与警告。
4. **元数据规划（`plan_metadata`）**：根据 `leaf_records` 与条目元数据生成 NFO / 图片 / STRM 操作规格（纯函数，无 I/O）。输出不可变规格列表，不直接写 `payload_json`。
5. **目标台账（`TargetLedger`）**：接收全部操作规格，以 `TargetKey` 为键做统一收敛：
   - 同一目标路径、内容等价（文本同哈希；上传同 `source_url`）→ **合并为一条操作**，归属首个触发的条目，被合并数量计入 `skipped_noop`，不生成第二条。
   - 同一目标路径、内容不同 → 视为冲突：生成计划警告，相关冲突操作标记失败（不落两条写往同一路径的待应用操作）。
   - rename/move 的目标路径在进入台账前已参与冲突保留；台账也会拒绝任何写操作占用已有 rename/move 目标或源路径的中间态（由下一节的调度器与预检共同保证）。
   - 根据最终待执行目标路径推导缺失父目录，按 `TargetKey` 去重生成 `mkdir` 规格；父目录必须存在于快照或由 `mkdir` 链创建。只有在目标目录下存在待执行操作时才保留对应 `mkdir`。
6. **预检（`preflight`）**：
   - 每个端点只取一次 `capabilities`（库端点 + 被引用的镜像/STRM 端点）；不可用/不支持能力按操作标记 `failed`。
   - 从数据库一次性读取相关 `target_artifacts`。
   - 校验规则：
     - `mkdir`：快照中已存在 → `skipped`；否则要求端点支持 `mkdir`。
     - `write_text`：
       - 目标不存在 → `pending`。
       - STRM：目标已存在 → `skipped`（保持现有“已有 STRM 视为权威”语义）。
       - `url_strategy == direct`：内容在应用时解析，按 `pending` 排队但由执行器判断。
       - 其他文本：查 → 产物记录存在且 `content_sha256` 相同，并且快照/观测到的目标 `size == artifact.size`、`mtime` 在两端都可得时相等 → `skipped`；否则 `pending`（由执行器读取/备份/覆盖）。
       - **mtime 任一侧缺失不再阻止跳过**；仅当两侧 mtime 都存在且不同、或 size 不同、或无产物记录时重写。避免 `stat` 字段缺失导致无限重复写入。
     - `upload`：仅当产物记录存在、`source_url` 相同且目标 `size`（及可得时的 `mtime`）与记录一致 → `skipped`。**禁止仅凭“目标大小等于来源大小”跳过**。
     - `rename / move`：从目录快照或源条目校验源存在且 size/mtime 未变化、目标不存在、端点具备能力；目标已存在 → `failed`。源路径受快照信息不足时允许单次 `stat` 兜底（计入异常路径，不作为常态）。
   - 预检只读快照 + 批量数据；不得在每个操作里各自 `stat`/`list_dir`。
   - 预检后按现有规则分配 `gate`，随后按现有 API 语义处理：无 pending 且全失败 → `PreflightError`；无 pending 无失败 → 409 `NO_CHANGES`。

**性能验收**：使用记录调用次数的假端点写测试——给 500 条目、约 20 个目标目录，断言规划阶段的 `list_dir` 调用只覆盖涉及的目录（每个目录每端点一次）且与条目数无关；`stat` 调用不随操作数线性增长；规划中不存在按条目/候选路径串行等待远端调用的路径。

**`update_operation`**：复用同一套预检服务（单操作），按目标台账/产物表校验修改后的目标路径；不再通过构造一个只含空模板的 `Planner` 走旧路径。

### 7.3 执行与撤销

#### 依赖调度（`pipeline/execution/scheduler.py`）

- 从操作集合构建有向无环图，节点为操作，边表达路径依赖：
  - `mkdir(parent)` → 任何目标位于该目录之下的操作（目标路径前缀匹配）。
  - 释放路径的操作（rename/move 的 `source`）→ 占用同名路径的操作（其他 rename/move 的 `target`，write/upload 的 `target`）。
  - 同一路径上至少按“占用先决”串行，不依赖数组顺序。
  - 每个条目内部原有顺序作为保底边，避免同条目操作乱序。
- 若出现环（例如互换改名）在规划/预检阶段就应通过后缀冲突解决避免；构建时仍检测环并让相关操作以明确错误失败，绝不并发互踩。
- 应用按拓扑序分层执行，就绪节点在 `WriteCoordinator`（库 + 端点）信号量下并发；撤销使用反向边并按逆拓扑序执行（`mkdir` 的 `rmdir` 在子操作撤销之后）。

#### 应用（apply）

- 每个操作先 CAS 置 `running`，实际执行前做幂等检查：
  - `write_text`：目标存在时读取当前内容（受 `BACKUP_LIMIT_BYTES` 限制，且覆盖前本来就需要备份）按规范化比较；一致则返回 `NoneInverse` + 更新产物记录；不一致则备份后覆盖，记录 `RestoreBackupInverse(backup_sha256)`；目标不存在则写入，记录 `DeleteInverse(size, mtime_ms)`（取写入后的 stat）。
  - `upload`：先下载/获取来源文件并计算其内容哈希。目标存在时读取目标字节（受上限约束，用于备份）并比较哈希：一致则 `NoneInverse` + 记录产物；否则备份并覆盖。**不再以大小相等直接跳过**。目标不存在则上传并记录 `DeleteInverse(size, mtime_ms)`（取上传后的 stat）。
  - `rename / move`：只做 stat/路径存在性校验，不读取文件内容（视频等大文件同样如此）。目标已存在且源不存在视为已应用（幂等），返回 `MoveInverse`。源与目标上下文分别解析到正确 adapter。
  - `mkdir`：已存在视为成功并记录 `NoneInverse` 或 `RmdirInverse`（只有本次创建的目录才在撤销时 `rmdir`；已存在的不删）。
  - 崩溃恢复：`running` 的 apply 操作在启动时复位为 `pending`，重试由上述幂等检查保证不重复破坏。
- 成功时在**同一数据库事务**内完成：操作状态 `applied`、写入强类型 `inverse_json`、`content_sha256`、`applied_at`，并 upsert/更新 `target_artifacts`。失败置 `failed` 并保存错误。
- 部分失败时变更单进入 `partially_applied`；重试只重置 `failed` 且 `enabled != false` 的操作（保持现有语义，但不再触碰 `undone`）。

#### 撤销（undo）

- 只选取 `applied` 的操作（可按 `op_ids` 子集）；按 7.3 调度的逆拓扑序执行。
- 每种 inverse 的幂等与校验规则：
  - `MoveInverse`：分别在记录的 source/target 上下文解析 adapter；目标文件（原 source）缺失且原 target 存在 → 视为已撤销成功；原 target 已存在而原 source 存在 → 拒绝并报冲突；使用对应 adapter 执行反向移动。
  - `DeleteInverse`：不读取目标内容。目标不存在 → 成功；存在则要求 `target_artifacts` 中该路径仍归属本操作（`last_op_id == op.id`），且当前 stat 与 inverse 记录的 `size` 一致、`mtime_ms` 在两端都可得时一致；不满足则拒绝删除（“文件已变化或已被其他操作覆盖”）。通过后删除并移除产物记录。
  - `RestoreBackupInverse`：校验本地备份文件存在且哈希等于 `backup_sha256`；直接上传备份覆盖目标（天然幂等，不读取目标内容）；完成后按恢复后 stat 更新产物记录（规范化内容哈希由本地备份字节计算）。
  - `RmdirInverse`：目录不存在 → 成功；非空 → 失败（不递归删除）。
  - `NoneInverse`：无文件动作，成功。
- 撤销成功将操作置为 `undone`、清空 `inverse_json` / `applied_at`，同步更新 `target_artifacts`（删除记录、移回路径或更新为恢复内容）。撤销失败保留 `applied` 与错误信息，可再次撤销。
- 撤销中的 `running` 操作在启动恢复时回到 `applied` 并带“撤销被中断，可重试”错误。
- 变更单终态：无 `applied/failed` 且存在已撤销操作 → `undone`；仍有 `applied` → `partially_applied`；保持现有通知事件触发逻辑。

### 7.4 服务层与 API

- `changeset_service.py` 拆分为：变更单生命周期（create/get/update/begin/retry/undo claim/recover）、状态统计与 DTO 映射所需的纯统计函数；执行细节留在 `executor` 与新的 `artifact_service`。
- API 路由与 DTO 字段不变；`ChangeOpStatusLiteral` 增加 `"undone"`，并同步更新 OpenAPI 快照与前端 `schema.d.ts`、操作状态展示文案（撤销后显示“已撤销”）。
- `ApplyManager` 职责保持：按变更单串行化任务、启动 executor、终态刷新 Emby 与通知；不承载业务规则。

### 7.5 数据库迁移与清理

- 新增 Alembic 迁移 `0005_changeset_rewrite`：
  - 创建 `target_artifacts`。
  - `change_ops` 增加 `content_sha256`；重建状态 CHECK 以包含 `undone`（SQLite 使用 batch 模式）。
  - 顺序删除 `change_ops`、`change_sets`、`backups` 全部记录（旧数据不再兼容），并清空涉及旧变更单的未完成任务状态。
- 启动时对备份目录做一次孤儿文件清理（best-effort）。

### 7.6 边界语义

#### 依赖失败传播

- **预检阶段**：若某操作所需的依赖（祖先目录 `mkdir`、释放同名路径的前驱移动）已被标记 `failed`，或依赖所在端点不可用，则依赖它的操作同样标记 `failed`，错误写明“依赖操作未就绪: <操作/原因>”，不再保留为 `pending` 交给执行器。因目标已存在而 `skipped` 的 `mkdir` 视为已满足，不阻塞子操作。
- **应用阶段**：调度器只运行所有前驱都已处于 `applied`（或无需动作的 `skipped`）的节点。若前驱最终 `failed`，后继操作直接标记 `failed` 并附依赖错误，不尝试执行，逐层传播。
- **撤销阶段**：子操作撤销失败时，依赖它的后继反向操作（例如 `rmdir`）**不尝试执行**，保留 `applied` 并记录“依赖操作撤销失败”。已成功的子操作保持 `undone`，整体可由用户重试。

#### 部分选择（`op_ids`）必须依赖闭合

- `apply` / `undo` 传入的 `op_ids` 先在同一变更单内按路径依赖图做闭包扩展：
  - apply：补齐所选操作的未执行前驱（包括其他条目的祖先 `mkdir`、同名路径的前驱移动）。若前驱处于不可执行状态（`skipped` 且 `enabled=false`、`failed`、`undone`），拒绝请求并指明缺失依赖。
  - undo：补齐所选操作之后依赖它的已应用后继（反向链必须整体撤销）。若无后继而链上还有 `pending` 未应用状态，则拒绝，不允许跳过中间态撤销。
- 闭包结果写入任务参数，状态机校验与 `auto` 只选应用相同。现有 `_include_required_mkdir` 这类特判被通用闭包取代。

#### 大文件、OpenList 无 hash 与读取上限

- **所有操作都不得为了校验而下载目标文件**（OpenList 不提供 hash，大文件下载不可接受）。`rename / move` 只依赖 stat 与路径存在性，视频等大文件全程不读取内容。
- `write_text` / `upload` 的目标是 NFO/STRM/图片等小文件。撤销删除与去重使用 `target_artifacts` 的内容哈希、归属与写入后 stat，不重新读取目标。
- 目标文件读取只发生在覆盖已存在目标前创建备份：保留 `BACKUP_LIMIT_BYTES`（20 MiB）上限。预检从目录快照获知目标 `size > BACKUP_LIMIT_BYTES` 时直接标记 `failed`（“目标文件超过备份上限，无法安全覆盖”）；预检拿不到大小时，执行器在读取失败/超限时同样失败且不触碰目标。新建文件（目标不存在）不受此限，上传来源下载受现有 `DOWNLOAD_LIMIT_BYTES` 约束。
- 已知取舍：若外部程序修改了目标文件且保持 size 与 mtime 不变，撤销删除无法检测；归属检查（`last_op_id`）可拦截被后续变更单覆盖的情况。这是不下载大文件的必然代价，写入文档而非隐藏。
- 上述失败在预检/应用/撤销中都以普通操作失败呈现，可重试或手工处理。

#### 变更单终态判定

统一按操作状态计数计算终态（`waiting = pending + running`）：

- **apply 收尾**：
  1. `waiting > 0` → `partially_applied`；
  2. 否则 `failed > 0` → 有 `applied` 时为 `partially_applied`，否则 `failed`；
  3. 否则 `undone > 0` → 有 `applied` 时为 `partially_applied`，否则 `undone`；
  4. 否则 → `applied`。
- **undo 收尾**：`applied == 0 && failed == 0`（仅剩 `undone`/`skipped`）→ `undone`；否则 `partially_applied`。
- 通知事件与现有 `changeset_event(status)` 映射保持一致；未达到终态的中间态不触发终态通知。

#### 手动编辑目标路径冲突

`update_operation` 修改 `target_path` 时，若与同变更单其他操作的目标/源路径冲突（包括同内容的目标路径已存在操作），直接拒绝本次编辑并返回冲突错误（指明冲突操作 ID），**不自动合并或修改其他操作**；当前操作保持原值。编辑成功后仍走单操作预检与产物表去重规则决定 `pending/skipped/failed`。

## 8. 已决定的事项（对话中确认）

- 采用方案 B，而不是原地补丁或声明式对账。
- 旧数据库变更单/操作/备份数据“直接清空重来”，不提供迁移或撤销旧变更单。
- 范围包含生成、执行与撤销整条链路；审核 UI 流程与外部 API 形状保持稳定。
- 操作状态新增 `undone` 以消除撤销后与未执行操作混在一起的问题（实现需同步 OpenAPI 与前端类型）。

## 9. 留给实现者决定

- 模块文件的具体命名与拆分粒度（`planning/models.py`、`snapshot.py` 等）。
- Pydantic payload/inverse 的字段命名与内部版本号策略（保持旧 `payload_json` 中前端不读取的字段向后兼容即可）。
- `DirectorySnapshot` 并发默认值（可复用 `PREFLIGHT_CONCURRENCY` 或端点上限，需有界）。
- 调度器具体实现（Kahn 拓扑 + `asyncio.gather` 分层或事件队列）与日志字段。
- 兼容性测试的组织方式，以及如何把现有 planner/executor 测试迁移为各阶段单测 + 集成测试。

## 10. 验证要求

- 单测覆盖：目标台账合并/冲突、规范化内容哈希、目录快照调用次数、各 inverse 的幂等与校验、调度器依赖与成环检测。
- 集成测试覆盖：同一内容跨两次生成不重复写入（含 mtime 缺失场景）、同一变更单同目标合并、外部修改后重写、上传大小相同内容不同不被跳过、撤销时目标 stat 变化或产物归属被覆盖则拒绝删除、撤销全程不调用目标内容读取、迁移/移动大文件不读取内容、链式移动的正向/撤销顺序、崩溃后重试幂等、迁移清空旧数据。
- 契约测试更新后通过；前端类型与状态展示更新后通过现有检查。

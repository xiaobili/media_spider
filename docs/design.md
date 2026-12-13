# MediaSpider 设计文档

> 面向个人 NAS 的 OpenList / 本地媒体库元数据刮削与重命名工具
> 前端 Vue 3 + TypeScript，后端 Python + FastAPI
> 版本：v0.1 设计稿 · 2026-12-06

---

## 0. 一页纸摘要

### 问题陈述

**我们如何为 OpenList 与本地磁盘上的电影 / 电视剧 / 动漫，构建一条可预览、可回滚的「扫描 → 解析 → 刮削 → 重命名 → NFO/海报 → STRM」流水线，让 Emby / Jellyfin 看到整齐且信息完整的媒体库？**

### 推荐方向

**置信度门控的双模式（方向 C）**：引擎为每个变更打分，高置信度自动应用，低置信度进入审核队列。识别与执行拆成两次显式触发（先扫描 / 解析 / 刮削，再生成并应用变更单），但用户只需要处理引擎没把握的条目。

MVP 先以「全部审核」的形态交付（方向 A 的形态），引擎与变更单模型稳定后，再打开自动应用阈值，平滑升级为 C。

### 核心假设（构建前必须验证）

- [ ] 中文 / 动漫文件名解析准确率可接受 —— 用真实库最乱的 50 个文件名做离线评测
- [ ] OpenList 目标驱动的重命名 / 上传可靠且可逆 —— 在真实端点上做改名 + 上传 + 回滚压测
- [ ] STRM 中的播放地址在 Emby 中稳定可播 —— 用 OpenList 播放地址生成一个 `.strm`，在 Emby 里实际播放

### MVP 范围

单用户、Docker 内网部署、手动触发；本地 + OpenList 两种端点；电影 / 电视剧 / 动漫；扫描、解析、刮削、变更单审核、应用、撤销；NFO / 海报 / STRM。

### 不做（Not Doing）

| 不做 | 原因 |
|---|---|
| 多用户 / 权限 / 公网注册 | 个人 NAS 自建，单用户，复杂度不划算 |
| 下载器集成（qBittorrent / Transmission） | 不是本工具的核心问题，边界留在媒体库整理 |
| 播放 / 转码 | Emby / Jellyfin 已经在做 |
| 字幕下载 / 翻译 / 重命名以外的字幕处理 | 首版只关联已有字幕文件 |
| 自动删除源文件 | 破坏性太强，首版只重命名与写入 |
| 音乐 / 图片媒体库 | 与影视刮削的数据模型差异大 |
| WebDAV 挂载模式 | 已决定走 OpenList REST API |
| 本地镜像作为唯一事实源（方向 6） | 已明确否决 |
| AI 识别 / 大模型刮削 | 先解决确定性匹配，避免引入不可解释性 |

---

## 1. 背景与目标

### 1.1 对原图的理解

```
媒体库 ──> 媒体源端点 ──> OpenList 实例
   │                    └─ 本地路径实例
   └────> 媒体类型 ─────> 电视剧 / 电影 / 动漫

扫描 ──> 解析 ──> 刮削（TMDB / Bangumi）──> 重命名 + NFO/海报写入 ──> STRM 生成
                                                              ↑                ↑
                                                         OpenList 镜像目录   本地镜像目录
   ↑____________________________________________________________________________|
                          （重命名后回到扫描，形成闭环）
```

设计上的关键拆解：图里「重命名 + NFO/海报写入」是一个执行动作，但为了支持**预览、审核和撤销**，实现上拆成两个阶段：

1. **计划（Plan）**：算出要改什么，生成变更单。
2. **应用（Apply）**：确认后真正写文件，并记录反向操作。

### 1.2 目标用户与场景

- **用户**：个人 NAS 玩家，单用户，内网访问，自己维护 OpenList、Emby / Jellyfin。
- **场景**：网盘 / NAS 里堆着命名混乱的影视文件，希望点一次就能整理成播放器可识别的媒体库；对「自动改文件」有戒心，需要看得见、退得回。
- **部署**：一台 NAS 或小型服务器，Docker 运行，能访问 OpenList 与 Emby，本地媒体目录以 volume 挂载进容器。

### 1.3 成功标准

按构建顺序分三层，四项目标全部保留：

1. **可信的引擎**：手动全链路跑通，执行前可预览，执行后可撤销。
2. **省心的自动化**：定时 / 目录监控，新文件自动处理，失败进队列。
3. **闭环**：处理完自动刷新 Emby / Jellyfin，并能验证刮削结果。

### 1.4 为什么自建

- 现成方案（OpenList 内置媒体功能、MoviePilot、nastool）没有把「扫描 / 解析 / 刮削 / 重命名 / STRM」以**统一变更单**的方式串起来，安全性与可解释性不足。
- 中文与动漫命名是现有工具最容易翻车的地方，需要可调的解析器和 Bangumi 深度接入。
- 单用户、自托管、代码可读，行为可预测。

---

## 2. 产品形态与核心流程

### 2.1 双模式执行

| 模式 | 行为 | 适用 |
|---|---|---|
| **审核模式（MVP 默认）** | 所有变更进入变更单，人工确认后应用 | 首次接入、规则调整期、低置信度条目 |
| **自动模式（M5 开启）** | 置信度 ≥ 阈值的变更自动应用，其余进审核队列 | 日常运行、稳定库 |

阈值策略：

- `auto_apply_threshold`（默认 90）：≥ 该分数自动应用。
- `review_threshold`（默认 60）：介于两者之间进入审核；< 该分数标记为「疑似失败」，仍可人工处理。
- 硬规则优先于分数：媒体类型不匹配、年份相差 > 2、找不到候选 → 直接进入审核 / 拒绝。
- 阈值按媒体库配置，可随时调整；调整只影响后续运行。

### 2.2 主流程

流水线拆成两个可独立触发的阶段：**识别阶段**（①②③④）只读，**执行阶段**（⑤⑥⑦⑧）才写文件。先完成扫描、解析、刮削并集中处理匹配，再生成变更单执行，避免「边识别边改文件」。

**阶段一：识别（只读，支持增量 / 全量）**

```
① 选择媒体库 → 点击「运行」并选择扫描模式（增量 / 全量）
② 扫描：按所选模式列出媒体源端点下的视频与伴随文件，对账新增 / 修改 / 删除与外部重命名
③ 解析：文件名 → 标题 / 年份 / 季 / 集 / 版本信息
④ 刮削：Provider 搜索 + 候选打分 + 拉取详情
   └─ 产出带匹配状态的条目（parsed / matched / needs_review / rejected）：电影 / 剧集为顶层，季 / 单集挂载；可在条目详情中人工纠正
```

**阶段二：执行（写操作，用户显式触发）**

```
⑤ 计划：对选中（单部 / 多部）的已识别条目生成变更单（重命名、写 NFO、传海报、生成 STRM），逐项附置信度；无变化操作剔除
⑥ 审核 / 自动应用
⑦ 预检 → 执行 → 记录反向操作
⑧ 可选：重新扫描校验 + 刷新 Emby
```

- 两阶段之间可间隔任意时长；识别阶段支持增量（默认）与全量两种扫描，增量只对变化文件执行解析与刮削。
- 执行阶段只消费当前已识别的条目，不触发新的刮削；变更单不绑定某次识别运行，计划始终按当前 `media_items` 生成，操作通过 `item_id` 关联条目。
- 自动模式（M5）下两阶段可由调度器连续触发，但仍分别记录为识别运行与变更单，状态与日志分开。
- 扫描对账发现的删除不物理删除记录：文件与条目标记 `missing`，默认列表与计划过滤；文件回归后重新识别并恢复展示。

### 2.3 媒体条目状态机

```
discovered → parsed → matched → planned → applied
     │           │         │         │
     │           │         │         └─→ failed（可重试）
     │           │         └─→ needs_review（低置信度 / 多候选）
     │           └─→ rejected（无法识别）
     └─→ ignored（样本、花絮、非视频）

任意状态 ──→ missing（扫描确认文件已删除；文件回归后重新识别）
```

`needs_review` 的条目不会阻塞其他条目；应用完成后，运行报告按状态汇总。电视剧 / 动漫的匹配、置信度与候选记在剧集条目上；单集只维护解析与计划状态，匹配状态继承自剧集。`missing` 为软删除：记录保留用于审计，默认列表与计划排除。

---

## 3. 总体架构

```mermaid
flowchart LR
  UI[Vue 3 SPA] -->|REST + SSE| API[FastAPI]
  API --> SVC[应用服务层]
  SVC --> PIPE[流水线引擎]
  SVC --> DB[(SQLite)]
  PIPE --> ADP[媒体源适配器]
  ADP --> OL[OpenList REST API]
  ADP --> FS[本地文件系统]
  PIPE --> PROV[刮削 Provider]
  PROV --> TMDB[TMDB API]
  PROV --> BG[Bangumi API]
  SVC --> EMBY[Emby / Jellyfin API]
  SCH[调度器 / 监控] --> PIPE
```

```mermaid
sequenceDiagram
  participant U as 用户
  participant UI as Vue
  participant API as FastAPI
  participant R as 任务执行器
  participant E as 流水线引擎
  participant A as 端点适配器
  participant P as 刮削 Provider

  rect rgb(240, 248, 255)
  note over U,P: 阶段一：识别（只读）
  U->>UI: 点击「运行」
  UI->>API: POST /api/runs
  API->>R: 持久化并入队
  R->>E: 扫描 → 解析 → 刮削
  E->>A: 列目录 / 读文件信息
  E->>P: 搜索 + 拉取详情
  E-->>API: 进度事件
  API-->>UI: SSE 推送
  E-->>API: 完成，条目待审核
  API-->>UI: 展示识别结果
  end

  U->>UI: 人工纠正匹配
  UI->>API: POST /api/items/{id}/match
  API-->>UI: 更新匹配结果

  rect rgb(245, 255, 245)
  note over U,P: 阶段二：执行（写操作）
  U->>UI: 生成变更单
  UI->>API: POST /api/changesets
  API->>R: 基于已识别条目生成计划
  R-->>API: 变更单（planned）
  API-->>UI: 变更单就绪
  U->>UI: 审核 / 批量确认
  UI->>API: POST /api/changesets/{id}/apply
  API->>R: 预检 → 执行
  R->>A: 重命名 / 上传 NFO / 写 STRM
  R-->>API: 结果 + 反向操作
  API-->>UI: 完成，可撤销
  end
```

### 3.1 技术选型

| 层 | 选型 | 理由 |
|---|---|---|
| 前端框架 | Vue 3 + `<script setup>` + TypeScript | 需求指定；Composition API 是标准 |
| 构建 | Vite | 快，生态成熟 |
| 路由 / 状态 | Vue Router + Pinia + TanStack Query for Vue | 服务端状态与 UI 状态分离 |
| UI 组件 | Tailwind CSS + DaisyUI | 原子化布局与主题令牌；DaisyUI 提供表格、表单、对话框与暗色主题 |
| 后端框架 | Python 3.12 + FastAPI | 异步、OpenAPI 自动生成、类型友好 |
| ORM / 迁移 | SQLAlchemy 2.0 + Alembic | 成熟，迁移可控 |
| 校验 | Pydantic v2 | 请求 / 响应 / 配置统一 |
| HTTP | httpx（异步） | OpenList / TMDB / Bangumi / Emby |
| 解析 | guessit + 自研规则 | 通用影视解析 + 动漫特化 |
| 匹配 | rapidfuzz | 标题相似度 |
| 模板 | Jinja2 Sandbox | 命名模板 / STRM 内容模板 |
| 调度 | APScheduler | 单进程足够，避免引入 Redis |
| 数据库 | SQLite（WAL） | 单用户，零运维 |
| 测试 | pytest + pytest-asyncio + respx | 单元 + 契约 + 集成 |
| 打包 | uv + 多阶段 Docker | 单镜像交付 |

### 3.2 部署拓扑

```
┌──────────────── NAS / 小主机 ────────────────┐
│  Docker: mediaspider                          │
│   ├─ FastAPI（同时托管 Vue 静态文件）         │
│   ├─ 任务执行器（同进程 asyncio）             │
│   └─ SQLite + 备份目录（/data volume）        │
│                                               │
│  volume: 本地媒体目录 → /media                │
│  网络: OpenList / Emby / TMDB / Bangumi       │
└───────────────────────────────────────────────┘
```

单容器、单进程、单用户。前端构建产物由 FastAPI 直接托管，避免额外的 Nginx（需要反代时再加）。

---

## 4. 领域模型

### 4.1 核心概念

| 概念 | 说明 |
|---|---|
| **媒体源端点（Endpoint）** | `openlist` 或 `local` 两种实例，统一提供列目录、读信息、重命名、上传、写文件能力 |
| **媒体库（Library）** | 端点 + 根路径 + 媒体类型 + 命名模板 + Provider 优先级 + 执行策略 |
| **媒体类型（MediaType）** | `movie` / `tv` / `anime` |
| **媒体条目（MediaItem）** | 电影、剧集、季、单集（`kind` = `movie` / `tv` / `season` / `episode`）；`parent_id` 自关联表达层级 |
| **媒体文件（MediaFile）** | 视频、NFO、海报、字幕、STRM，带角色标记 |
| **刮削候选（Candidate）** | Provider 返回的候选项，含分数与原始数据 |
| **变更单（ChangeSet）** | 基于已识别条目生成的一组待执行变更，包含操作列表、置信度、状态 |
| **变更操作（ChangeOp）** | 单个原子操作：重命名 / 移动 / 上传 / 写文本 / 建目录，含反向操作 |
| **运行（Run）** | 一次流水线执行（`kind=identify` 时含 `scan_mode`：增量 / 全量），含阶段进度、日志、统计 |
| **人工纠正（Override）** | 用户手动选择的匹配结果，按指纹缓存，后续扫描复用 |

### 4.2 实体关系

```
Endpoint 1 ──< Library 1 ──< MediaItem 1 ──< MediaFile
                    │              │
                    │              └──< Candidate
                    │
                    └──< ChangeSet 1 ──< ChangeOp
                    │
                    └──< Run 1 ──< RunLog

层级（MediaItem 自关联，parent_id）：
  电视剧（tv）1 ──< 季（season）1 ──< 单集（episode）
  无季结构时：电视剧（tv）1 ──< 单集（episode）

Library >── NamingTemplate
ProviderConfig（全局）
Override（按 Library + 指纹）
```

### 4.3 数据库表（SQLite）

| 表 | 关键字段 |
|---|---|
| `endpoints` | id, name, kind, base_url, root_path, credentials_enc, enabled, created_at |
| `libraries` | id, name, endpoint_id, root_path, media_type, naming_template_id, provider_priority_json, apply_policy, auto_threshold, review_threshold, write_concurrency, scan_options_json, strm_options_json, enabled |
| `media_items` | id, library_id, parent_id (FK → media_items.id), kind, source_path, parsed_title, year, season, episode_start, episode_end, fingerprint, status, confidence, match_provider, match_id, metadata_json, updated_at |
| `media_files` | id, item_id, path, role, size, mtime_ms, hash, last_seen_at, missing_since |
| `candidates` | id, item_id, provider, provider_id, score, feature_json, raw_json, selected |
| `provider_cache` | id, provider, cache_kind, query_hash, payload_json, fetched_at, expires_at |
| `runs` | id, library_id, kind, scan_mode, scope_item_id, status, stage, stats_json, error, started_at, finished_at |
| `run_logs` | id, run_id, level, message, context_json, created_at |
| `change_sets` | id, library_id, status, policy, stats_json, created_at, applied_at, undone_at |
| `change_ops` | id, changeset_id, item_id, kind, role, source_path, target_path, payload_json, inverse_json, confidence, status, error, applied_at |
| `naming_templates` | id, name, media_type, template, is_default |
| `provider_configs` | id, provider, enabled, credentials_enc, priority |
| `overrides` | id, library_id, fingerprint, provider, provider_id, payload_json, created_at |
| `settings` | key, value |
| `backups` | id, op_id, original_path, backup_path, size, created_at, expires_at |

**电视剧与单集的一对多关系**：`media_items.parent_id` 自关联 `media_items.id`（外键，`ON DELETE CASCADE`）。电视剧（`kind=tv`）为父，单集（`kind=episode`）为子；有季结构时以 `kind=season` 作为中间层，即电视剧 1 — N 季、季 1 — N 单集。约束：`season` 的父必须是 `tv`，`episode` 的父可以是 `tv` 或 `season`；删除父条目时级联删除子条目（仅数据库记录，不删除源文件）。刮削候选 `candidates.item_id` 指向刮削单元（电影条目或剧集条目），单集不写候选。

索引：`media_items(library_id, status)`、`media_items(parent_id)`、`media_items(fingerprint)`、`provider_cache(expires_at)`、`change_ops(changeset_id, status)`、`runs(library_id, started_at)`。

---

## 5. 流水线设计

5.1–5.3 属于识别阶段，由识别运行触发，只读；5.4–5.7 属于执行阶段，由「生成变更单 → 应用」触发，产生写操作。两阶段不自动串联（自动模式除外，见 2.2）。

### 5.1 扫描（Scan）

**输入**：Endpoint + 根路径 + 媒体类型 + 扫描模式（`incremental` / `full`，默认 `incremental`）+ 扫描选项。

**扫描模式**：
- `incremental`（默认）：完整遍历并做变更对账，但只有新增、修改（指纹变化）与外部重命名合并的条目进入解析与刮削；未变化条目保留原解析、匹配、候选与状态。
- `full`：遍历并重新解析全部条目，再按 Provider 缓存 / TTL 重新评估刮削；用于首次接入校验、解析规则升级与数据修复。缓存命中时不会重复请求 Provider。
- 两种模式都执行删除对账与外部重命名合并；增量不跳过列目录，只跳过未变化文件的解析 / 刮削。
- **单条目扫描**：对单部电影 / 剧集（含其全部单集）执行同一套对账逻辑，范围限定在该条目的子树；默认增量，不遍历整个媒体库，不影响其他条目。

**行为**：
- 递归列目录（OpenList 分页；本地 `os.scandir`）。
- 按扩展名识别视频：`mkv, mp4, avi, ts, m2ts, mov, wmv, webm, flv, iso`。
- 默认忽略：`Sample`、`Trailers`、`Featurettes`、隐藏文件、`@eaDir`、`.mediaspider_backup`、小于阈值的文件（默认 50 MB）。
- 关联伴随文件：同目录 / 同文件名下的 `.nfo`、`.srt`、`.ass`、`poster.jpg`、`fanart.jpg`、`-thumb.jpg`。
- 聚合成树：电视剧 / 动漫按顶层作品聚合成剧集条目（`kind=tv`），季（`kind=season`）、单集（`kind=episode`）挂在下面；电影为独立条目。列表与前端卡片只展示电影 / 剧集，单集在剧集详情中展开。
- 计算指纹：`library_id + 归一化路径 + size + mtime`；有 hash 能力的驱动可加 hash。
- 变更对账：对本次扫描成功遍历的子树做集合差（端点当前文件 vs `media_files`）。本次见到的文件刷新 `last_seen_at`；新增文件进入识别；`mtime` / `size` / `hash` 变化的文件重新解析；消失的文件（含整个目录被删）先参与外部重命名 / 移动配对（规则见下），未配对成功才置 `missing_since`，其条目在无存活文件时置 `missing`（父剧集 / 季同步）。任一子目录列举失败 / 不完整时跳过该子树的删除判定；OpenList 对候选删除项先 `stat` 二次确认，避免最终一致性导致误标。
- 恢复：之前标记 `missing` 的文件重新出现时，清除 `missing_since` 并重新进入识别流程；指纹未变时复用原解析与匹配缓存，不重复刮削；父剧集 / 季同步恢复可见。
- 防环：不跟随符号链接（本地），深度上限可配；路径必须落在媒体库根路径内。

**外部重命名 / 移动合并**：先配对，再建新条目。

- 配对范围：本次成功遍历子树中「已记录但本次未见」与「本次新发现」的文件；只在两者之间配对。
- 内容键：双方都有 `hash` 时优先 `hash`；否则 `size + mtime`；驱动不提供 mtime 时退化为 `size + 文件名`。内容键不含路径，区别于扫描指纹。
- 兼容性：扩展名一致；视频文件解析出的季 / 集号不冲突。内容键唯一命中即可合并；有多个候选时用标题 / 文件名相似度与季集号消歧；仍不唯一则放弃。
- 整目录移动：允许一组文件一对一全匹配、标题随目录变化。
- 合并更新：改写 `media_files.path` 与 `media_items.source_path`，保留条目 ID、解析结果、匹配、候选与状态；父剧集 / 季路径按子文件重算。新文件名与旧条目解析结果明显冲突时标记 `needs_review`。
- 伴随文件：视频配对成功后，同目录的 NFO / 字幕 / 海报按目录映射跟随；未跟随的再做独立内容配对。
- 未配对：回退为「删除 + 新增」，缺失文件标记 `missing`，新文件进入识别，交人工审核。
- 记录：合并文件数写入运行统计 `merged_moves`，逐条日志记录 old → new；不产生源文件写操作。

**输出**：按电影 / 剧集聚合的 `MediaItem` 树（含季 / 单集子条目）与 `MediaFile` 草稿列表；运行统计记录 `scan_mode`、`processed`、`skipped`、`missing`、`merged`。

### 5.2 解析（Parse）

**目标**：从目录结构与文件名中提取 `title, year, season, episode, resolution, source, codec, group`。

**步骤**：

0. **布局识别**：根据目录结构判断 `电影 / 平铺剧集 / 季结构 / 动漫发布组`。不同类型决定标题来源和 guessit 输入方式。
1. **归一化**：全角转半角、统一分隔符、去除控制字符、Unicode NFC。
2. **标题来源**：
   - 电影：父目录名优先（文件名可能只有画质 / 年份）。
   - 平铺剧集：父目录名。
   - 季结构：把 `Season 01` / `S01` 解析为季号，继续向上取剧名。
   - 动漫：顶层作品目录；发布组目录（如 `[喵萌奶茶屋][...][01-26]`）不参与标题解析。
3. **guessit 输入**：
   - 电影：`父目录 + 文件名`。
   - 季结构：直接用相对路径，或 `剧名 SxxExx`；不要合成 `剧名 S1 01`（会被当成多季）。
   - 动漫：`顶层剧名 + 文件名`，或 `文件名 + expected_title`；不要把整个发布组目录拼进去。
4. **基础解析**：`guessit` 处理常见影视命名（`S01E02`、`1x02`、年份、分辨率）。
5. **动漫特化**：
   - `[字幕组] 标题 - 01 [1080p][CHS]`
   - `标题 第01话 / 第01集`
   - `标题 - 01v2`
   - `SP / OVA / OAD / NCOP / NCED` 识别；默认忽略 OP/ED，SP 可配置映射为特别篇或忽略。
   - 多集文件：`01-02`、`E01-E02`。
   - 发布组：取文件名第一个括号组；字幕标签单独提取，不当作发布组。
6. **电影识别**：有年份且无集数 → 电影；动漫库中的剧场版也走电影 Provider。
7. **多版本 / 合集**：首版只记录，不自动拆分；进入人工确认。
8. **自定义标签**：`4K` / `4KSDR` → 2160p；`杜比视界` / `HDR` → 动态范围；`中英字幕`、`简日双语`、`ASSx2` 等 → 字幕标记，不参与标题。
9. **条目聚合**：同一剧名 / 季号的单集归入同一个剧集（`kind=tv`）或季（`kind=season`）条目；刮削发生在剧集层，单集只保留本地解析出的集号、文件名等信息。

**M0 实测（174 个视频文件，guessit 4.5.5）**：

- 平铺剧集（106）：仅文件名标题 0/106；相对路径 105/106；父目录 + 分隔符归一化 + 前导数字兜底 106/106。
- 季结构（12）：完整相对路径 12/12；`剧名 + S1 + 集数` 会被当成多季（`S1 02` → `season=[1,2]`），合成输入必须用 `S01E02`。
- 电影（4）：父目录 + 文件名命中目录名 4/4；仅文件名 0/4；`4KSDR` 未识别为 2160p，`杜比视界` / `中英字幕` 被误判为 release_group。
- 动漫（52）：顶层剧名 + 文件名 52/52；完整相对路径被发布组目录 `[01-26]` 污染（标题变成 `LIAR GAME 01-26`、集数变成 1–26 列表）；release_group 需取第一个括号组。
- 结论：按布局选择输入；以目录名为主标题；不要把整个发布组目录喂给 guessit；详见 `docs/m0/guessit-report.md`、`docs/m0/guessit-seasons-report.md`、`docs/m0/guessit-movies-report.md`、`docs/m0/guessit-anime-report.md`。

**测试**：维护一个「真实文件名黄金语料」测试集，解析结果做快照测试。新增规则必须补用例（TDD）。

### 5.3 刮削（Scrape）

**Provider 选择**：
- 电影：TMDB（主），必要时 IMDb ID 辅助。
- 电视剧：TMDB（主）。
- 动漫：Bangumi（主）+ TMDB（补充海报 / 背景 / 英文标题）。
- 每个媒体库可配置 Provider 优先级；失败自动降级到下一个。

**刮削单元**：电影以单部电影为单位；电视剧 / 动漫以剧集（顶层作品，`kind=tv`）为单位。每部剧提交一次刮削任务：一次搜索 + 一次剧集级详情；不要求严格单次 HTTP，Provider 需要按季补拉时由适配器内部批量完成，不按单集拆任务。取回整部剧的元数据与剧集列表后，再分发到季 / 单集子条目；单集不产生独立的 `Candidate` 或刮削请求。

**流程**：
1. 按刮削单元构造查询：电影用电影条目，剧集 / 动漫用剧集条目；输入为标题 + 年份 + 类型。
2. 调 Provider 搜索接口，每个刮削单元一次，拿到候选列表。
3. 候选打分（见第 6 节），在刮削单元层面选出最高分。
4. 拉取详情：标题、原名、简介、年份、评分、类型、海报、背景、演职员、外部 ID、剧集列表。剧集列表按 Provider 能力一次或按季批量取回，不按单集请求。
5. 写入候选缓存（TTL 默认 7 天），失败重试 + 退避。

**输出**：电影 / 剧集条目的 `metadata_json` + 选中的 `Candidate`；季 / 单集子条目从剧集详情分发标题、播出日期、集数等字段，不单独写候选。

**增量**：剧集已匹配时，新扫描到的单集直接挂到已有剧集条目并复用其匹配与缓存，不重新搜索；若缓存中没有该集信息，则按剧集单元补拉一次详情（仍不逐集请求），缓存过期或用户手动刷新时同样重拉。

### 5.4 计划（Plan / ChangeSet）

**目标**：把「识别结果 + 命名模板 + 落点配置」翻译成一组可审阅、可执行的原子操作。

**触发**：用户显式调用 `POST /api/changesets`；输入为当前已识别的条目，不重新扫描或刮削，也不绑定某次识别运行。计划只读取当前 `media_items` 的事务快照，操作通过 `item_id` 关联条目。

**计划范围**：请求可带顶层 `item_ids`（电影或剧集），一次可指定单部或多部；未指定时默认整个媒体库。剧集 ID 自动展开为季 / 单集；`missing` / `ignored` / `rejected` 条目不进入计划。

**操作类型**：

| 类型 | 说明 | 反向操作 |
|---|---|---|
| `mkdir` | 创建目标目录 | 删除空目录（仅撤销时） |
| `rename` | 同目录改名 | 改回原名 |
| `move` | 跨目录移动（含改名） | 移回原路径 |
| `upload` | 上传海报 / 图片 | 恢复备份或删除新建文件 |
| `write_text` | 写 NFO / STRM | 恢复备份或删除新建文件 |

**每个操作包含**：
- `kind`、`source_path`、`target_path`、`payload`
- `confidence`（0–100）与 `reason`（给用户看的一句话解释）
- `inverse`（反向操作，应用成功后写入）

**空操作剔除**：生成操作后，将目标态与端点 / DB 当前态对比，只保留会实际改变结果的操作：
- `rename` / `move`：规范化后的源路径与目标路径相同 → 剔除。
- `mkdir`：目标目录已存在 → 剔除。
- `write_text`：目标已存在且内容哈希与待写内容一致 → 剔除。
- `upload`：目标已存在且内容一致（哈希或大小 + Provider 版本）→ 剔除。
剔除后没有剩余操作的电影 / 剧集不进入变更单；统计记录 `skipped_noop`。重新生成计划时，已整理好的文件自然为空。

**预检**（生成计划时 + 应用前各做一次）：
- 源文件仍存在且未被外部修改（指纹比对）。
- 目标目录可写 / 可创建。
- 目标路径无冲突；有冲突时按规则加后缀或标记失败。
- 路径长度、非法字符、Windows / 云盘兼容性。
- 端点在线、驱动支持所需操作（见 8.4）。
- 本地磁盘空间足够（写备份与海报）。

**冲突策略**：默认「不覆盖」；同名文件存在时生成 ` (1)` 后缀。NFO / 海报需要覆盖时，先备份再写。

**输出**：`ChangeSet` + `ChangeOp[]`，状态 `planned`；仅含实际变更，无变化条目被剔除。

### 5.5 应用（Apply）

**执行顺序**（按条目）：
1. `mkdir` 目标目录。
2. `move` / `rename` 视频与关联字幕。
3. 备份已存在的 NFO / 海报。
4. `upload` 海报、`write_text` NFO。
5. 生成并写入 STRM。
6. 更新条目状态、源路径 / 媒体文件路径与统计。

**语义**：
- 每个操作有确定性 ID，重复应用按「目标已存在且源不存在」判定为已完成，保证幂等。
- 单条目失败不阻塞其他条目；运行状态记为 `partially_applied`，附失败清单。
- 应用前记录 `preflight` 结果；应用过程中再次校验源文件。
- 支持取消：在当前操作结束后停止，已应用的条目保留，可撤销。
- 应用完成后可选「重新扫描校验」，对比预期与实际。

### 5.6 STRM 生成

**目的**：让 Emby / Jellyfin 通过 `.strm` 文件播放 OpenList 上的视频，而不必把大文件同步到本地。

**路径映射**：每个媒体库配置一个或多个 STRM 输出根：
- 本地输出根（Emby 直接监控的目录）。
- OpenList 输出根（可选，用于其他客户端或备份）。

**命名**：
- 电影：`{strm_root}/{title} ({year})/{title} ({year}).strm`
- 剧集：`{strm_root}/{title}/Season {season:02d}/{title} - S{season:02d}E{episode:02d}.strm`

**内容**：一行播放地址。地址策略见 14 节开放问题，推荐：
1. 优先使用 OpenList 的「解析播放地址」能力生成稳定 URL；
2. 若签名 URL 会过期，则在本服务加一个轻量重定向端点 `GET /api/stream/{opaque_id}`，STRM 里写固定地址，由服务端实时换取新签名并 302 跳转；
3. 具体方案在 M0 用真实 Emby 播放验证后定稿。

已存在的 STRM 视为最终结果，计划与应用阶段均跳过，不再重复写入（避免每次运行因令牌重新加密或直链签名变化而重写同一文件）。

**元数据落点**：见 7.1，可配置为「源目录」「镜像目录」或「两者」。

### 5.7 后处理（Emby / Jellyfin）

- 配置 Emby 地址、API Key、媒体库映射（库名 + 可选 ItemId）、可选路径前缀映射。
- 应用成功后按以下顺序刷新，失败不影响应用结果，只记录告警：
  - `POST /Items/{ItemId}/Refresh`（可定位时立即排入刷新队列；ItemId 可按库名自动解析；参数与 Web UI 的「扫描新的和有修改的文件」一致）
  - `POST /Library/Media/Updated` 上报本次变更的本地绝对路径（无法定位 ItemId 时轻量兜底）
  - `POST /Library/Refresh`（无法定位库时全库兜底）
- 验证（v1.0）：拉取 Emby 对应库的条目，与预期条目做比对，报告缺失 / 命名异常。
- 失败不影响应用结果，只记录告警。

---

## 6. 刮削引擎与置信度

### 6.1 Provider 抽象

```python
class ScrapeProvider(Protocol):
    name: str
    supported_types: set[MediaType]

    async def search(self, query: ScrapeQuery) -> list[Candidate]: ...
    async def fetch(self, candidate_id: str) -> Metadata: ...
```

统一 `Metadata` 结构，屏蔽 TMDB / Bangumi 差异：

```python
class Metadata(BaseModel):
    provider: str
    provider_id: str
    title: str
    original_title: str | None
    aliases: list[str]
    year: int | None
    overview: str | None
    genres: list[str]
    runtime_minutes: int | None
    rating: float | None
    poster_url: str | None
    backdrop_url: str | None
    external_ids: dict[str, str]   # tmdb / imdb / bangumi / tvdb
    episodes: list[EpisodeMeta]
```

### 6.2 TMDB

- 认证：API Key 或 Read Access Token。
- 语言：`zh-CN` 优先，缺失字段回退 `en-US`。
- 接口：`search/movie`、`search/tv`、`movie/{id}`、`tv/{id}`、`tv/{id}/season/{n}`、`configuration`（图片 base URL）。
- 剧集以 `tv/{id}` 为刮削入口；季 / 集信息按季批量拉取 `tv/{id}/season/{n}`（每季一次），不按单集请求。
- 缓存：搜索与详情分别缓存；图片只存 URL，应用时再下载。
- 注意：TMDB 的动漫数据常按「季」组织，与 Bangumi 的「作品」粒度不同，需要映射策略。

### 6.3 Bangumi

- 认证：公开接口需要合法 `User-Agent`；可选 Access Token 提升限额。
- 接口：`/v0/search/subjects`（关键词搜索）、`/v0/subjects/{id}`、`/v0/episodes`。
- `/v0/episodes` 按 subject 分页一次取回整部剧集列表，不逐集请求。
- 优势：中文标题、别名、动漫条目准确、集数信息完整。
- 注意：
  - 条目类型过滤（动画 / 三次元）。
  - 集数有「本篇 / SP / OP / ED」类型，需要映射到 Emby 的季 / 集。
  - 评分与排名可作为候选排序特征。
  - 速率限制保守，批量刮削必须限流 + 缓存。

### 6.4 匹配打分

候选分数 = 加权特征之和（0–100）：

```
score = 100 × (
    0.45 × title_similarity   # 归一化标题 / 别名 / 罗马音的最大相似度
  + 0.20 × year_score         # 完全一致 1.0；±1 年 0.6；缺失 0.3
  + 0.15 × type_score         # 电影 / 剧集 / 动画类型匹配
  + 0.10 × episode_score      # 剧集层的季数 / 集数结构匹配
  + 0.10 × popularity_score   # Provider 热度 / 评分归一化
)
```

打分以刮削单元为单位：电影按单片，电视剧 / 动漫按整部剧；单集不单独打分。

硬规则：
- 类型不匹配 → 直接淘汰。
- 年份相差 > 2 → 分数上限 79（进入审核）。
- 无候选 → `rejected` 或 `needs_review`（可配置）。

**可解释性**：每个候选保存特征明细与一句话理由，UI 展示「为什么选它 / 为什么不确定」。例如：

> 标题相似度 96%，年份一致，TMDB 类型为电视剧，季集结构一致 → 置信度 93。

### 6.5 人工纠正与缓存

- 用户在条目详情中手动选择候选或输入 Provider ID。
- 纠正结果写入 `overrides`：电影按单片指纹（归一化标题 + 年份 + 文件大小档位），电视剧 / 动漫按剧集指纹（归一化标题 + 年份）。单集不单独存纠正，统一复用剧集匹配。
- 下次扫描优先命中 override，不再走搜索；Provider 数据变化时可手动失效。
- 手动纠正的条目置信度记为 100（剧集纠正作用于整部剧），可按策略自动应用。

---

## 7. 重命名与元数据规范

### 7.1 目录布局与元数据落点

支持两种典型布局：

**布局 A：源目录整理（OpenList 直写）**
```
/media/movies/流浪地球2 (2023)/流浪地球2 (2023).mkv
/media/movies/流浪地球2 (2023)/movie.nfo
/media/movies/流浪地球2 (2023)/poster.jpg
```
- 视频改名、NFO / 海报写在源目录（通过 OpenList API 或本地 FS）。
- STRM 写到单独的镜像目录，供 Emby 监控。

**布局 B：镜像目录整理**
```
/media/movies/流浪地球2 (2023)/流浪地球2 (2023).strm
/media/movies/流浪地球2 (2023)/movie.nfo
/media/movies/流浪地球2 (2023)/poster.jpg
```
- 源文件只读或只改名；Emby 指向镜像目录，元数据与 STRM 都写在镜像里。

**设计选择**：每个媒体库配置 `metadata_target`：`source` | `mirror` | `both`（默认 `both`）。理由：
- 若 Emby 指向源目录（挂载 / 直接扫描），需要源目录元数据；
- 若 Emby 指向 STRM 镜像，需要镜像目录元数据；
- 两处都写成本很低（NFO / 海报很小），默认最稳。
- 未单独配置 `mirror` 时，镜像落点自动回退到 STRM 输出目标，保证 Emby 扫描 STRM 目录时也能看到 NFO / 海报。

### 7.2 命名模板

使用 Jinja2 Sandbox，按媒体类型提供默认模板，用户可编辑并实时预览。

可用变量：
`title, original_title, year, season, episode, episode_end, episode_title, resolution, source, video_codec, audio_codec, group, ext`

默认模板：

```jinja2
{# 电影 #}
{{ title }} ({{ year }})/{{ title }} ({{ year }}){{ ext }}

{# 电视剧 #}
{{ title }}/Season {{ "%02d"|format(season) }}/{{ title }} - S{{ "%02d"|format(season) }}E{{ "%02d"|format(episode) }}{{ ext }}

{# 动漫 #}
{{ title }}/Season {{ "%02d"|format(season) }}/{{ title }} - S{{ "%02d"|format(season) }}E{{ "%02d"|format(episode) }} - {{ episode_title }}{{ ext }}
```

规则：
- 非法字符 `\ / : * ? " < > |` 与控制字符替换为安全字符。
- 去除首尾空格与点；限制单段长度（默认 120 字符），超长截断并保留扩展名。
- 扩展名保留原始大小写。
- 多集文件保留 `S01E01-E02` 形式。
- 冲突自动加 ` (1)`、` (2)`。
- 模板渲染失败 → 回退到默认模板并告警，不阻塞运行。

### 7.3 NFO

生成 Emby / Jellyfin 兼容的 Kodi NFO（UTF-8，XML 转义）：

**电影 `movie.nfo`**
```xml
<?xml version="1.0" encoding="utf-8"?>
<movie>
  <title>流浪地球2</title>
  <originaltitle>The Wandering Earth II</originaltitle>
  <year>2023</year>
  <plot>……</plot>
  <rating>7.9</rating>
  <uniqueid type="tmdb" default="true">842675</uniqueid>
  <uniqueid type="imdb">tt13539646</uniqueid>
</movie>
```

**剧集**
- `tvshow.nfo`：剧名、原名、简介、年份、外部 ID、演职员。
- `season.nfo`：季标题、季简介。
- `episode.nfo`（或 `S01E01.nfo`）：单集标题、简介、播出日期、外部 ID。
- 动漫额外写入 `<uniqueid type="bangumi">`。

规则：
- 只生成播放器可识别的子集，不追求全字段。
- 覆盖已有 NFO 前先备份。
- 不解析外部 NFO 的 XML 实体，避免 XXE；读取仅用于备份 / 展示。

### 7.4 海报

- 电影 / 剧集根目录：`poster.jpg`、`fanart.jpg`。
- 季目录：`poster.jpg`（季海报）。
- 单集缩略图：可选，首版不做。
- 下载后校验图片格式与大小（默认上限 20 MB），失败不影响主流程。
- 可按配置选择「优先中文海报」（TMDB `zh-CN`）或「优先原版」。

### 7.5 STRM

- 每个电影 / 单集一个 `.strm`。
- 内容为一行播放 URL，末尾换行。
- 与 NFO / 海报放在同一镜像目录（若 `metadata_target` 包含 `mirror`）。
- 文件名与视频命名模板一致，扩展名 `.strm`。
- STRM 内容模板可配置，支持变量 `{playback_url}`。
- 播放地址策略见第 14 节；实现时封装为 `PlaybackUrlResolver`，便于替换。

---

## 8. 端点适配器

### 8.1 统一接口

```python
class MediaEndpoint(Protocol):
    async def list_dir(self, path: str, page: int = 1) -> DirPage: ...
    async def stat(self, path: str) -> FileInfo: ...
    async def mkdir(self, path: str) -> None: ...
    async def rename(self, source: str, target: str) -> None: ...
    async def move(self, source: str, target: str) -> None: ...
    async def upload(self, local_path: Path, target: str) -> None: ...
    async def write_text(self, target: str, content: str) -> None: ...
    async def read_bytes(self, path: str, limit: int) -> bytes: ...
    async def capabilities(self) -> EndpointCapabilities: ...
```

所有路径在适配器内部做归一化与根路径校验，业务层只使用相对于媒体库根路径的逻辑路径。

### 8.2 OpenList 适配器

- 认证：API Token（优先）或用户名 / 密码登录获取 Token；Token 失效自动重登一次。
- 使用能力（以 OpenList 实际 OpenAPI 为准）：
  - 文件系统：列目录、取信息、创建目录、重命名、移动、复制、删除（仅撤销时删除新建文件）、流式上传、表单上传、附加文件操作查询。
  - 媒体：解析播放地址、STRM 模板 / 下载、媒体库与扫描路径（可选复用）。
- 限流与重试：
  - 写并发由媒体库 `write_concurrency` 配置（默认 4，范围 1–16）；端点侧硬上限为 16，作为多个媒体库共享端点时的总并发保护。
  - 一致性轮询从 0.1s 指数退避到 `poll_interval`（默认 1s），总超时 `consistency_timeout`（默认 45s）。
  - 429 / 5xx 指数退避，最多 3 次；4xx 不重试，直接记录。
  - 瞬时 500（`object not found` / `upload proof fail` / `23008`）短重试 3 次；Quark 的最终一致性用轮询，不立即重传。
  - 大文件上传走流式接口，避免内存占用。
- **M0 实测（123 / BAIDU / QUARK）**：
  - 业务码：HTTP 200 + `code=403`（file exists）与 `code=500`（object not found）都很常见，必须检查 `code`。
  - 上传：`File-Path` 头需要 URL 编码；123 / BAIDU 用 `quote(path, safe="")`，QUARK 有时需 `quote(path, safe="/")` 或 raw。首次上传探测并缓存模式。
  - 覆盖：`rename` 的 `overwrite=true` 在三驱动均失败（123「当前目录有重名文件」、BAIDU errno 12、QUARK 23008）；不要依赖它。
  - QUARK 最终一致性：上传 / `mkdir` / `move` 后 `get` 与 `list` 可能短暂不一致，约 30 秒；两者一致才算完成。
- 幂等：重命名前检查源 / 目标状态；覆盖写使用「备份 → 移除/移动到备份 → 上传 → `get`+`list` 验证」，不使用 `rename` 覆盖。
- 安全：路径拼接后做规范化，拒绝 `..` 越界；URL 编码正确；Unicode NFC。

### 8.3 本地文件系统适配器

- 根路径由容器 volume 映射，需与媒体库根路径一致。
- 写文件采用「临时文件 + 原子 rename」，避免半写状态。
- 覆盖前备份到 `/data/backups/`。
- 不跟随符号链接；检查权限与磁盘空间。
- 目录监控（v1.0）：优先轮询（网络挂载上 inotify 不可靠），间隔可配。

### 8.4 能力探测与降级

不同 OpenList 驱动对重命名 / 上传 / 移动的支持不一致：

- 启动或保存端点时调用「附加文件操作」能力查询。
- 不支持重命名 → 该库禁止 `rename` / `move`，计划阶段直接标记失败并提示。
- 不支持上传 → 只能生成 STRM（NFO / 海报落本地镜像）。
- 能力结果缓存，可在设置页手动刷新。

**原则**：能力不足时明确失败，不尝试危险的「复制 + 删除」替代，除非用户显式开启。

---

## 9. 变更单、应用与撤销

### 9.1 数据结构示例

```json
{
  "id": "cs_01HX...",
  "library_id": "lib_01HX...",
  "status": "planned",
  "policy": "review_all",
  "stats": { "selected": 20, "total": 128, "skipped_noop": 12, "auto": 0, "review": 128, "rejected": 0 },
  "operations": [
    {
      "id": "op_01HX...",
      "kind": "move",
      "item_id": "item_01HX...",
      "source_path": "/tv/某剧/01.mkv",
      "target_path": "/tv/某剧/Season 01/某剧 - S01E01.mkv",
      "confidence": 98,
      "reason": "标题、年份、季集与 TMDB 12345 完全匹配",
      "status": "pending"
    },
    {
      "id": "op_01HX...",
      "kind": "write_text",
      "role": "episode_nfo",
      "target_path": "/tv/某剧/Season 01/某剧 - S01E01.nfo",
      "confidence": 72,
      "reason": "标题相似度高，但年份缺失",
      "status": "pending"
    }
  ]
}
```

### 9.2 预检

应用前对每个操作检查：

- 源仍存在且指纹未变。
- 目标父目录可创建 / 可写。
- 目标路径不冲突（或允许覆盖且有备份）。
- 端点在线、能力满足、配额 / 空间足够。
- 本地路径在允许的根目录内，无路径穿越。

预检结果写入 `change_ops.error` 或 `preflight_json`；预检失败的条目不进入执行。只读检查按最多 8 个在途并发执行，返回顺序与操作顺序一致。

### 9.3 执行与恢复

- 条目之间按媒体库 `write_concurrency` 并发；同一端点的多个媒体库共享端点级信号量（硬上限 16），端点总并发不超过该上限；同一媒体条目的操作成组、组内保持顺序，组内失败则尽力回滚该组已执行的操作，组间互不影响。
- 计划阶段按目标路径去重 `mkdir`；创建时按目录深度分层，父层完成后同层目录并行创建（撤销时反向）。并发下目标已存在（含 `code=403` / EEXIST）视为成功。
- 每个操作独立短事务与状态 CAS；允许多个 `running` 操作并存。
- 每个操作成功后立即写入 `inverse_json` 与 `applied_at`，避免进程崩溃后无法撤销。
- 进程重启：
  - `running` 的运行标记为 `interrupted`；
  - `applying` 的变更单标记为 `partially_applied`，允许「继续应用」（跳过已完成）或「撤销已完成」。
- **覆盖写与一致性（M0 实测后）**：
  - 覆盖已有 NFO / 海报：备份原文件 → 移除 / 移动到同库备份目录 → 上传新文件 → `get` + `list` + 大小 / 哈希验证。不使用 `rename` 覆盖（三驱动均失败）。
  - 上传：探测 `File-Path` 编码并缓存；失败回退；上传后 `get` + `list` 双验证，QUARK 超时建议 45 秒。
  - 瞬时 500 短重试；不要因一次 `list` 缺失立即重复上传，避免重复文件。
  - 移动进入新建目录前，等待目标目录在 `list` 中可见。
  - 每个操作记录反向信息（原路径、备份路径、新建文件路径），保证撤销可执行。
- 日志同时写 DB 与 stdout，敏感信息脱敏。

### 9.4 撤销

- 同一条目内按相反顺序执行反向操作；条目之间按同一 `write_concurrency` 并发。
- 只撤销仍处于「已知状态」的操作：
  - 重命名 / 移动：目标存在且源不存在 → 可逆；否则跳过并报告。
  - 覆盖写入：从备份恢复。
  - 新建文件：删除（仅限本工具创建且未被外部修改）。
- 撤销结果同样记录审计；支持部分撤销。
- 备份保留策略：默认 30 天或 2 GB，先到先清；清理前提示。

### 9.5 审计

- `change_sets` + `change_ops` 即审计记录。
- 运行日志保留最近 N 次（默认 100），可手动清理。
- UI 提供按库 / 时间 / 状态筛选。

---

## 10. 后端设计

> 详细的后端实现设计（模块、DDL、API、状态机、错误码、测试与实施顺序）见 [`docs/backend-design.md`](backend-design.md)。

### 10.1 目录结构

```
backend/
├── app/
│   ├── main.py                 # FastAPI 入口、静态文件托管
│   ├── api/                    # 路由层
│   │   ├── auth.py
│   │   ├── libraries.py
│   │   ├── runs.py
│   │   ├── changesets.py
│   │   ├── items.py
│   │   ├── settings.py
│   │   └── stream.py           # STRM 重定向（可选）
│   ├── core/                   # 配置、安全、日志、异常
│   ├── db/                     # 引擎、会话、模型、迁移
│   ├── domain/                 # 实体、枚举、值对象
│   ├── pipeline/               # scanner / parser / scraper / planner / executor / strm
│   ├── providers/              # tmdb / bangumi
│   ├── adapters/               # openlist / local / emby
│   ├── services/               # 业务编排
│   └── workers/                # 任务执行器、调度器、SSE 事件总线
├── tests/
├── alembic/
├── pyproject.toml
└── Dockerfile
```

### 10.2 API 设计

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/login` | 单用户登录，返回会话 |
| POST | `/api/auth/logout` | 退出 |
| GET | `/api/libraries` | 媒体库列表 |
| POST | `/api/libraries` | 创建媒体库（含端点、类型、模板、策略、写并发数） |
| PATCH | `/api/libraries/{id}` | 更新配置 |
| POST | `/api/libraries/{id}/test` | 测试端点连通性与能力 |
| POST | `/api/runs` | 创建识别运行（`library_id`；`scan_mode`：`incremental` 默认 / `full`）：扫描 → 解析 → 刮削 |
| GET | `/api/runs` | 识别运行历史 |
| GET | `/api/runs/{id}` | 运行详情 |
| GET | `/api/runs/{id}/events` | SSE 进度流 |
| POST | `/api/runs/{id}/cancel` | 取消 |
| POST | `/api/changesets` | 基于已识别条目生成变更单（`library_id`；可选 `item_ids` 指定单部 / 多部电影或剧集；无变化操作剔除） |
| GET | `/api/changesets` | 变更单列表 |
| GET | `/api/changesets/{id}` | 变更单详情（含操作） |
| PATCH | `/api/changesets/{id}/operations/{op_id}` | 修改目标路径 / 启用禁用 |
| POST | `/api/changesets/{id}/apply` | 应用（可指定操作子集） |
| POST | `/api/changesets/{id}/undo` | 撤销 |
| GET | `/api/items` | 条目列表（默认仅顶层 `movie` / `tv` 且排除 `missing`；支持 `library_id`、`status`、`kind`、`include_children`） |
| GET | `/api/items/{id}` | 媒体条目详情（剧集含季 / 单集子条目、解析、候选、特征） |
| POST | `/api/items/{id}/scan` | 单条目扫描运行（电影 / 剧集；剧集含其全部单集，默认增量） |
| POST | `/api/items/{id}/match` | 人工指定匹配 |
| GET | `/api/settings` | 设置（密钥脱敏） |
| PUT | `/api/settings/providers` | Provider 配置 |
| PUT | `/api/settings/templates` | 命名模板 |
| DELETE | `/api/settings/templates/{id}` | 删除命名模板 |
| PUT | `/api/settings/emby` | Emby 配置 |
| GET | `/api/health` | 健康检查 |

约定：
- 统一分页 `?page=1&page_size=50`。
- 错误响应：`{ "code": "...", "message": "...", "detail": {...}, "request_id": "..." }`。
- 所有变更类接口要求 CSRF（会话模式）或 Bearer Token。
- OpenAPI 由 FastAPI 生成；响应 DTO 契约见 `docs/backend-design.md` 7.11。每个路由声明 `response_model`，前端用 `openapi-typescript` 生成 `src/api/schema.d.ts`，不手写 DTO。

### 10.3 任务执行器

- 单进程 asyncio 执行器，DB 持久化任务状态。
- 启动时恢复 / 标记中断任务；MVP 全局单运行（同一媒体库的识别运行与应用天然串行），后续可提高为按库串行。
- 识别运行按扫描 / 解析 / 刮削阶段执行，阶段内按条目 / 刮削单元并发；Provider 请求受 semaphore 限制，写操作按媒体库 `write_concurrency` 在条目之间并发、条目内保序，并受端点级 semaphore 限制。
- `scan_mode=incremental` 时解析 / 刮削只处理变化条目；`scan_mode=full` 时处理全部条目，Provider 缓存仍然生效。
- 进度写入 DB + 内存事件总线；SSE 订阅者按 `run_id` 接收。
- 取消标志在阶段与条目之间检查。
- 调度器（v1.0）：APScheduler，按库配置 cron / interval；轮询监控目录变化。

**为什么不用 Celery / Redis**：单用户、单机、任务量有限；引入消息队列只会增加部署与排障成本。未来需要横向扩展时，执行器接口已隔离，可替换。

### 10.4 认证与密钥

- 单用户：首次启动设置管理员密码（环境变量或初始化页面），Argon2 哈希存储。
- 会话：HttpOnly Cookie + SameSite=Lax；变更请求校验 CSRF Token。
- 登录限流（按 IP，简单内存计数 + 退避）。
- 密钥存储：OpenList Token、TMDB Key、Bangumi Token、Emby Key 使用 Fernet 加密；密钥来自 `MEDIASPIDER_SECRET_KEY`，未设置时自动生成并写入 `/data/secret.key`（0600）并告警。
- API 响应永不返回明文密钥，只返回「已配置 / 掩码」。
- 日志与错误信息中统一脱敏。

### 10.5 错误处理与日志

- 领域错误用异常类 + 错误码，路由层转 HTTP 状态码。
- Provider / 端点错误分「可重试」与「不可重试」；重试带退避与上限。
- 结构化日志（JSON）输出到 stdout；运行日志入 DB，单次运行限制条数。
- 敏感字段（token、api_key、cookie）在日志中替换为 `***`。

### 10.6 测试策略

- **解析器**：真实文件名黄金语料，快照测试；每修一个解析 bug 增加一个用例。
- **匹配器**：录制 Provider 响应，固定输入 → 固定分数与候选排序；电视剧 / 动漫按剧集单元断言每部剧只发起一次搜索，详情可按季批量，单集不产生独立请求。
- **适配器**：本地 FS 用临时目录做真集成测试；OpenList 用 respx 模拟，另设需要环境变量的 live smoke test。
- **扫描对账**：新增 / 修改 / 删除文件后重跑扫描，断言 `media_files`、条目状态与父子层级同步；模拟列目录失败 / OpenList 暂不可见，断言不误标 `missing`。
- **扫描模式**：增量只处理变化条目、全量处理全部条目；断言 processed / skipped 统计与 Provider 缓存命中。
- **单条目扫描**：只处理该条目子树，未变化文件跳过；库内其他条目状态不变。
- **重命名合并**：唯一内容匹配合并为原条目；多候选 / 季集冲突不合并；整目录移动整组更新；合并后不重复刮削。
- **计划剔除**：无变化文件不产生操作；已应用后重新生成变更单为空；多选剧集时子条目正确展开、未选条目不受影响。
- **变更单 / 撤销**：状态机测试 + 幂等 / 中断恢复测试；用属性测试生成操作序列。
- **API**：httpx AsyncClient 集成测试，覆盖鉴权、分页、错误码。
- **前端**：Vitest 覆盖 stores / composables；Playwright 覆盖「创建库 → 运行识别 → 纠正匹配 → 生成变更单 → 审核 → 应用 → 撤销」主路径（可选）。

---

## 11. 前端设计

> 实现状态（2026-12-11）：前端位于 `frontend/`，页面与交互以 `frontend-prototype.html` 为准；
> 技术栈为 Vue 3 + TypeScript + Vite + Vue Router + Pinia + TanStack Query + Tailwind CSS + DaisyUI。
> FastAPI 通过 `MEDIASPIDER_STATIC_DIR` 托管构建产物并提供 SPA 回退。

### 11.1 技术栈

- Vue 3 + `<script setup lang="ts">` + TypeScript。
- Vite + Vue Router + Pinia。
- TanStack Query for Vue：服务端状态、缓存、失效。
- Tailwind CSS + DaisyUI：原子化布局与主题令牌；DaisyUI 提供表格、表单、对话框、暗色主题，使用 `data-theme` 切换主题。
- SSE：`EventSource` 封装为 `useRunStream`，断线重连 + `Last-Event-ID`。
- `openapi-typescript` 生成 API 类型，避免手写 DTO。

### 11.2 页面

| 页面 | 内容 |
|---|---|
| **概览** | 媒体库卡片、最近运行、待审条目与变更数、失败告警 |
| **媒体库列表** | 库名、端点、类型、上次运行、状态 |
| **媒体库编辑** | 三步：端点 → 路径与类型 → 规则（模板、Provider 优先级、阈值、STRM 落点） |
| **运行详情** | 扫描范围、扫描模式、阶段时间线、进度、统计、日志、取消 |
| **识别结果** | 电影一卡一片；电视剧 / 动漫一卡一剧（剧名、年份、海报、季 / 集数、匹配状态）；单集不独立成卡，进入剧集详情查看；支持勾选单部 / 多部生成变更单 |
| **变更单审核** | 操作 diff、置信度徽章、筛选、批量选择、逐项编辑、应用、撤销 |
| **条目详情** | 电影：单片解析、候选、特征、手动匹配、NFO / STRM 预览；电视剧 / 动漫：剧集级信息 + 季 / 单集列表（单集复用剧集匹配） |
| **设置** | 端点（测试连接）、Provider 密钥、命名模板（实时预览）、阈值、Emby |

### 11.3 关键交互

- **运行**：提供「增量识别」（默认）与「全量识别」两种模式；增量只处理变化文件，全量重新处理全部条目。点击后立即返回 `run_id`，页面进入实时进度；完成后进入识别结果页，不自动生成变更单。
- **单条目扫描**：卡片菜单与条目详情提供「扫描本条目」；剧集扫描覆盖其全部单集，默认只处理变化文件，不触发整库遍历。
- **识别结果展示**：电影按单片卡片展示；电视剧 / 动漫按剧集卡片展示，不显示单集卡片；卡片显示剧名、年份、海报、季 / 集数、匹配状态，点击进入剧集详情查看季与单集。
- **生成变更单**：识别结果确认后手动触发，可勾选单部 / 多部电影或剧集（默认全部）；剧集自动展开到单集，无变化文件剔除；修正匹配后可按条目重新生成。
- **审核**：
  - 默认按「低置信度优先」排序。
  - 支持按状态 / 类型 / 置信度区间筛选。
  - 批量启用 / 禁用 / 应用。
  - 修改目标路径时做前端校验（非法字符、冲突提示）。
  - 应用前二次确认，展示操作数量与影响范围。
- **撤销**：应用完成后提供「撤销本次应用」，展示将恢复的条目；撤销结果逐项反馈。
- **解释性**：每个操作可展开「为什么」——命中标题、年份、Provider ID、特征分数。
- **空状态 / 错误态**：端点未配置、无媒体文件、Provider 限流、部分应用失败，都要有明确下一步。

### 11.4 状态管理

- Pinia：认证状态、当前库、UI 偏好（主题 / 筛选）。
- TanStack Query：库、运行、变更单、条目；SSE 事件触发局部失效。
- 运行中的进度不进全局 store，放在页面级 composable，避免无谓重渲染。

---

## 12. 部署与运维

### 12.1 Docker

多阶段构建：

```
node:22-alpine  → 构建 frontend/dist
python:3.12-slim → 安装后端依赖（uv sync --frozen）
最终镜像：复制 dist 到 /app/static，FastAPI 托管
```

要求：
- 非 root 用户运行。
- 健康检查 `GET /api/health`。
- 时区可配（影响调度与日志）。
- volume：`/data`（SQLite、备份、密钥）、`/media`（本地媒体，按需）。

挂载媒体写入权限：宿主媒体目录通常属于宿主用户，而镜像内用户 uid 固定。
入口脚本支持 `PUID` / `PGID`（默认 `1000` / `1000`）在启动时把容器用户映射为
宿主媒体所有者（`id -u` / `id -g`），之后以该用户降权运行；只 chown `/data`，
不递归修改 `/media` 的属主。媒体目录由共享组授权时，可额外使用 compose 的
`group_add` 加入该组。

示例：

```yaml
services:
  mediaspider:
    image: mediaspider:latest
    ports:
      - "${MEDIASPIDER_PORT:-8080}:${MEDIASPIDER_PORT:-8080}"
    volumes:
      - ./data:/data
      - /mnt/media:/media
    environment:
      PUID: ${PUID:-1000}
      PGID: ${PGID:-1000}
      MEDIASPIDER_PORT: ${MEDIASPIDER_PORT:-8080}
      MEDIASPIDER_DATA_DIR: /data
      MEDIASPIDER_SECRET_KEY: ${MEDIASPIDER_SECRET_KEY}
    restart: unless-stopped
```

### 12.2 配置

| 配置 | 来源 |
|---|---|
| 服务端口、日志级别、数据目录 | 环境变量 |
| 管理员密码 | 首次启动环境变量或初始化页 |
| OpenList 端点（地址、Token、根路径） | 设置页；可首次从 `openlist-token.toml` 导入 |
| TMDB / Bangumi / Emby | 设置页，密钥加密存储 |
| 命名模板、阈值、Provider 优先级 | 设置页 / 媒体库页 |

注意：仓库中的 `openlist-token.toml` 已被 `.gitignore` 忽略，**不要提交真实 Token**；导入后建议从磁盘删除或妥善保管。

### 12.3 备份与升级

- SQLite 使用 WAL；每日自动备份到 `/data/backups/db/`，保留最近 7 份。
- 文件备份与数据库备份分开管理；文件备份默认 30 天 / 2 GB。
- Alembic 迁移在启动时执行；失败则拒绝启动并保留旧库。
- 升级前自动备份数据库；镜像版本号与迁移版本记录在 `/data/version.json`。

### 12.4 安全

- 默认仅内网使用；公网暴露必须加反向代理认证 / TLS。
- 路径穿越防护：所有路径基于媒体库根路径解析，拒绝 `..` 与根外路径。
- 符号链接：本地端点不跟随；如必须支持，需显式开关。
- SSRF：端点 / Provider 地址由管理员配置，普通接口不可改。
- XML：生成 NFO 时严格转义；读取仅作文本备份。
- 上传：校验大小与图片类型；不执行任何下载内容。
- 依赖：锁定版本，定期 `pip-audit` / `npm audit`。

---

## 13. 里程碑

| 阶段 | 内容 | 验收标准 |
|---|---|---|
| **M0 验证周** | 解析器离线评测（✅ 174 个视频，最佳策略 100%）、OpenList 写操作压测（✅ 123 / BAIDU 稳定；QUARK 30–45s 最终一致性；三驱动 `rename` 覆盖均失败，改用备份 + 移除 + 上传）、STRM → Emby 播放验证 | 三个核心假设有明确结论；不通过则调整范围 |
| **M1a 识别引擎** | 本地 FS 扫描 / 解析 / 刮削（含新增 / 修改 / 删除对账；支持增量 / 全量扫描）；CLI 可跑；识别结果可查询；黄金语料测试 | 增量只处理变化文件；全量重新处理全部条目；删除文件下次扫描后标记 `missing` |
| **M1b 计划引擎** | 按当前已识别条目生成变更单；支持单部 / 多部选择与无变化剔除；预检；变更单模型；CLI 可跑 | 选中单部 / 多部可生成计划；无变化文件不进入变更单 |
| **M2 变更单 + 本地应用** | 应用、撤销、审计；Vue 审核界面 | 本地库可完成「运行识别 → 生成变更单 → 审核 → 应用 → 撤销」 |
| **M3 OpenList 适配** | 列目录、重命名、移动、上传、能力探测；集成测试 | 真实 OpenList 端点完成同等流程 |
| **M4 元数据与 STRM** | NFO、海报、STRM、Emby 刷新 | Emby 能识别并播放 STRM，元数据正确 |
| **M5 置信度门控** | 打分、阈值、自动应用、例外队列 | 稳定库可一键自动整理，低置信度进队列 |
| **M6 自动化** | 定时 / 轮询监控（默认增量扫描）、失败队列、通知 | 新文件自动处理，失败可重试 |

> MVP 定义为 M0–M4；M5–M6 是 v1.0 的便利性与闭环。

---

## 14. 风险与开放问题

| 风险 / 问题 | 影响 | 应对 |
|---|---|---|
| **STRM 播放地址稳定性** | Emby 播放失败 / 过期 | M0 实测；必要时加服务端重定向端点，STRM 写固定地址 |
| **OpenList 驱动写能力差异** | 重命名 / 上传失败；`rename` 覆盖在三驱动均失败；QUARK 有 30s+ 最终一致性 | 探测上传编码；备份 → 移除 → 上传；`get` + `list` 轮询；瞬时 500 重试 |
| **Bangumi 限流 / 认证** | 批量刮削中断 | 缓存、限速、退避；Token 可选 |
| **动漫季 / 集映射** | 集数错位 | 用真实样本定规则；支持手动纠正与 override |
| **TMDB 中文数据缺失** | NFO 信息不全 | `zh-CN` → `en-US` 回退；Bangumi 补标题 / 简介 |
| **大库性能** | 扫描 / 刮削慢 | 增量扫描、分页、索引、Provider 并发上限 |
| **撤销不完整** | 用户不信任 | 组内回滚、备份、明确报告无法撤销的条目 |
| **外部并发修改** | 应用时文件已变 | 预检 + 指纹校验；失败条目重新扫描 |
| **并发写冲突** | 条目之间按 `write_concurrency` 并发导致同目标竞争 | 同一条目内保序；端点级信号量封顶；每操作 CAS + 幂等；mkdir 去重/已存在视为成功 |
| **扫描误判删除** | 文件被临时标记 `missing` | 仅成功完整列出的目录做删除判定；OpenList `stat` 二次确认；软删除可恢复 |
| **外部重命名误合并** | 不同文件被并成同一条目 | 内容键 + 扩展名 + 季集号 + 一对一约束；有歧义时不合并，回退为删除 + 新增 |
| **全量扫描耗时 / Provider 限流** | 大库全量识别慢、触发限流 | 默认增量；全量用于首次 / 修复；Provider 缓存 + 并发上限 + 进度提示 |
| **云盘改名触发同步 / 风控** | 账号风险 | 限速、批量分批、提示用户；必要时只改本地镜像 |
| **备份增长** | 磁盘占满 | TTL + 容量上限 + 清理提示 |
| **元数据落点选择** | Emby 看不到 NFO / 海报 | 默认 `both`；设置页提供「按 Emby 指向选择」的引导 |

**构建前需要拍板的问题：**

1. STRM 内容用 OpenList 直链还是本服务固定重定向？→ M0 实验后定。
2. NFO / 海报写源目录、镜像目录还是两者？→ 默认两者，按 Emby 实际指向收敛。
3. 动漫的季 / 绝对集数如何映射？→ 用真实库样本定，保留手动纠正。
4. Emby 监控的是本地 STRM 镜像库，还是直接挂载的 OpenList 库？→ 直接影响 STRM 与元数据落点。
5. 多版本（1080p / 4K）、合集、花絮是否首版支持？→ 首版只记录不拆分。

---

## 15. 决策记录（ADR）

| 编号 | 决策 | 理由 |
|---|---|---|
| ADR-001 | 单用户，不做多租户 | 个人 NAS 自建，权限体系收益低 |
| ADR-002 | 所有写操作必须经过变更单 | 预览、审核、撤销、审计共用一套模型 |
| ADR-003 | OpenList 走 REST API，不做 WebDAV 挂载 | 不依赖挂载，能力更完整，错误可观测 |
| ADR-004 | SQLite + 进程内任务执行器 | 单机单用户，避免 Redis / Celery 运维成本 |
| ADR-005 | Vue 3 + TS + Tailwind CSS + DaisyUI；FastAPI + SQLAlchemy 2.0 | 类型贯通、组件与主题可控、单镜像部署 |
| ADR-006 | 置信度门控执行，MVP 先全审核 | 平滑从 A 演进到 C，不锁死架构 |
| ADR-007 | 元数据默认双落点（源 + 镜像） | 兼容两种 Emby 接入方式，成本低 |
| ADR-008 | 不自动删除源文件 | 破坏性操作与首版价值无关 |
| ADR-009 | 元数据覆盖写采用「备份 → 移除/移动 → 上传 → 验证」，不使用 `rename` 覆盖 | M0 实测 123 / BAIDU / QUARK 的 `rename overwrite` 均失败；`remove + upload` 三驱动均成功 |
| ADR-010 | 删除文件采用 `missing` 软删除；计划生成剔除无变化操作 | 保留审计 / 撤销链路，避免误删记录；重复计划保持幂等 |
| ADR-011 | 外部重命名 / 移动按内容键一对一合并；有歧义不合并 | 避免产生重复条目与重复刮削，同时不让低置信匹配污染原条目 |
| ADR-012 | 扫描分为全量 / 增量，默认增量；增量只处理变化文件 | 日常运行低开销；全量用于规则升级与数据修复 |

---

## 16. 附：首个垂直切片的验收脚本（示例）

1. 在设置页添加本地端点 `/media`，测试通过。
2. 创建媒体库「测试电影」：类型电影，根路径 `/media/movies`，模板默认，策略「全部审核」。
3. 放入 3 个命名混乱的电影文件。
4. 点击运行 → 选择「增量识别」，观察扫描 / 解析 / 刮削进度，完成后查看识别结果：3 个条目均已匹配，其中 1 条标题模糊、展示候选与理由。
5. 手动修正低置信度条目的候选 → 匹配更新；确认其余条目无误。
6. 生成变更单 → 3 条记录进入审核（默认全部审核）；检查置信度与目标路径后应用全部。
7. 检查本地目录：视频已改名、`movie.nfo` 与 `poster.jpg` 存在。
8. 点击撤销 → 文件名恢复，生成的 NFO / 海报被清理，日志可查。
9. 重复一次，接 OpenList 端点，验证同样流程。
10. 生成 STRM，在 Emby 中扫描并播放。
11. 放入一部电视剧的多集文件，重跑识别 → 识别结果只有一张剧集卡片，单集在剧集详情中展开。
12. 检查请求日志：该剧只发起一次刮削单元任务（一次搜索 + 一次剧集详情，季信息按需批量补拉），不产生逐集刮削请求。
13. 删除本地库中一个视频文件，重跑识别 → 该条目从识别结果消失（标记 `missing`）；父剧集在无剩余单集时同样隐藏。
14. 对一部已整理好的剧集再次生成变更单 → 变更单为空（无变化文件被剔除）；同时勾选两部剧生成 → 只包含未整理或有变化的条目。
15. 在外部重命名一部电影文件（或移动整个剧集目录），重跑识别 → 条目路径更新、无重复卡片、未重新刮削；多候选歧义时回退为删除 + 新增。
16. 再放入 1 个新视频文件，执行增量识别 → 仅该文件进入解析 / 刮削，其余条目跳过；统计显示 processed / skipped。
17. 执行全量识别 → 全部条目重新评估，Provider 缓存命中，未过期数据不重复请求。
18. 在卡片菜单或条目详情对单部剧集执行扫描 → 只检查该剧文件，其他条目不变；无变化时跳过解析与刮削。

**这个切片跑通，才算设计成立。**

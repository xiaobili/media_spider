# MediaSpider 设计文档

> 面向个人 NAS 的 OpenList / 本地媒体库元数据刮削与重命名工具
> 前端 Vue 3 + TypeScript，后端 Python + FastAPI
> 版本：v0.1 设计稿 · 2026-12-06

---

## 0. 一页纸摘要

### 问题陈述

**我们如何为 OpenList 与本地磁盘上的电影 / 电视剧 / 动漫，构建一条可预览、可回滚的「扫描 → 解析 → 刮削 → 重命名 → NFO/海报 → STRM」流水线，让 Emby / Jellyfin 看到整齐且信息完整的媒体库？**

### 推荐方向

**置信度门控的双模式（方向 C）**：引擎为每个变更打分，高置信度自动应用，低置信度进入审核队列。用户点一次「运行」仍是一条龙，但只需要看引擎没把握的条目。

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

```
① 选择媒体库 → 点击「运行」
② 扫描：列出媒体源端点下的视频与伴随文件
③ 解析：文件名 → 标题 / 年份 / 季 / 集 / 版本信息
④ 刮削：Provider 搜索 + 候选打分 + 拉取详情
⑤ 计划：生成变更单（重命名、写 NFO、传海报、生成 STRM），逐项附置信度
⑥ 审核 / 自动应用
⑦ 预检 → 执行 → 记录反向操作
⑧ 可选：重新扫描校验 + 刷新 Emby
```

### 2.3 媒体条目状态机

```
discovered → parsed → matched → planned → applied
     │           │         │         │
     │           │         │         └─→ failed（可重试）
     │           │         └─→ needs_review（低置信度 / 多候选）
     │           └─→ rejected（无法识别）
     └─→ ignored（样本、花絮、非视频）
```

`needs_review` 的条目不会阻塞其他条目；应用完成后，运行报告按状态汇总。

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

  U->>UI: 点击「运行」
  UI->>API: POST /api/runs
  API->>R: 持久化并入队
  R->>E: 扫描 → 解析 → 刮削
  E->>A: 列目录 / 读文件信息
  E->>P: 搜索 + 拉取详情
  E->>E: 生成变更单 + 置信度
  E-->>API: 进度事件
  API-->>UI: SSE 推送
  U->>UI: 审核 / 批量确认
  UI->>API: POST /api/changesets/{id}/apply
  API->>R: 预检 → 执行
  R->>A: 重命名 / 上传 NFO / 写 STRM
  R-->>API: 结果 + 反向操作
  API-->>UI: 完成，可撤销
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
| **媒体条目（MediaItem）** | 电影、剧集、季、单集；父子关系表达层级 |
| **媒体文件（MediaFile）** | 视频、NFO、海报、字幕、STRM，带角色标记 |
| **刮削候选（Candidate）** | Provider 返回的候选项，含分数与原始数据 |
| **变更单（ChangeSet）** | 一次运行产生的全部变更，包含操作列表、置信度、状态 |
| **变更操作（ChangeOp）** | 单个原子操作：重命名 / 移动 / 上传 / 写文本 / 建目录，含反向操作 |
| **运行（Run）** | 一次流水线执行，含阶段进度、日志、统计 |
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

Library >── NamingTemplate
ProviderConfig（全局）
Override（按 Library + 指纹）
```

### 4.3 数据库表（SQLite）

| 表 | 关键字段 |
|---|---|
| `endpoints` | id, name, kind, base_url, root_path, credentials_enc, enabled, created_at |
| `libraries` | id, name, endpoint_id, root_path, media_type, naming_template_id, provider_priority_json, apply_policy, auto_threshold, review_threshold, scan_options_json, strm_options_json, enabled |
| `media_items` | id, library_id, parent_id, kind, source_path, parsed_title, year, season, episode_start, episode_end, fingerprint, status, confidence, match_provider, match_id, metadata_json, updated_at |
| `media_files` | id, item_id, path, role, size, mtime, hash |
| `candidates` | id, item_id, provider, provider_id, score, feature_json, raw_json, selected |
| `runs` | id, library_id, kind, status, stage, stats_json, error, started_at, finished_at |
| `run_logs` | id, run_id, level, message, context_json, created_at |
| `change_sets` | id, library_id, run_id, status, policy, stats_json, created_at, applied_at, undone_at |
| `change_ops` | id, changeset_id, item_id, kind, role, source_path, target_path, payload_json, inverse_json, confidence, status, error, applied_at |
| `naming_templates` | id, name, media_type, template, is_default |
| `provider_configs` | id, provider, enabled, credentials_enc, priority |
| `overrides` | id, library_id, fingerprint, provider, provider_id, payload_json, created_at |
| `settings` | key, value |
| `backups` | id, op_id, original_path, backup_path, size, created_at, expires_at |

索引：`media_items(library_id, status)`、`media_items(fingerprint)`、`change_ops(changeset_id, status)`、`runs(library_id, started_at)`。

---

## 5. 流水线设计

### 5.1 扫描（Scan）

**输入**：Endpoint + 根路径 + 媒体类型 + 扫描选项。

**行为**：
- 递归列目录（OpenList 分页；本地 `os.scandir`）。
- 按扩展名识别视频：`mkv, mp4, avi, ts, m2ts, mov, wmv, webm, flv, iso`。
- 默认忽略：`Sample`、`Trailers`、`Featurettes`、隐藏文件、`@eaDir`、`.mediaspider_backup`、小于阈值的文件（默认 50 MB）。
- 关联伴随文件：同目录 / 同文件名下的 `.nfo`、`.srt`、`.ass`、`poster.jpg`、`fanart.jpg`、`-thumb.jpg`。
- 计算指纹：`library_id + 归一化路径 + size + mtime`；有 hash 能力的驱动可加 hash。
- 增量扫描：未变化的条目跳过解析与刮削，但保留在库中。
- 防环：不跟随符号链接（本地），深度上限可配；路径必须落在媒体库根路径内。

**输出**：`MediaItem` / `MediaFile` 草稿列表。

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

**流程**：
1. 用解析结果构造查询：标题 + 年份 + 类型。
2. 调 Provider 搜索接口，拿到候选列表。
3. 候选打分（见第 6 节），选出最高分。
4. 拉取详情：标题、原名、简介、年份、评分、类型、海报、背景、演职员、外部 ID、剧集列表。
5. 写入候选缓存（TTL 默认 7 天），失败重试 + 退避。

**输出**：`MediaItem.metadata_json` + 选中的 `Candidate`。

### 5.4 计划（Plan / ChangeSet）

**目标**：把「识别结果 + 命名模板 + 落点配置」翻译成一组可审阅、可执行的原子操作。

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

**预检**（生成计划时 + 应用前各做一次）：
- 源文件仍存在且未被外部修改（指纹比对）。
- 目标目录可写 / 可创建。
- 目标路径无冲突；有冲突时按规则加后缀或标记失败。
- 路径长度、非法字符、Windows / 云盘兼容性。
- 端点在线、驱动支持所需操作（见 8.4）。
- 本地磁盘空间足够（写备份与海报）。

**冲突策略**：默认「不覆盖」；同名文件存在时生成 ` (1)` 后缀。NFO / 海报需要覆盖时，先备份再写。

**输出**：`ChangeSet` + `ChangeOp[]`，状态 `planned`。

### 5.5 应用（Apply）

**执行顺序**（按条目）：
1. `mkdir` 目标目录。
2. `move` / `rename` 视频与关联字幕。
3. 备份已存在的 NFO / 海报。
4. `upload` 海报、`write_text` NFO。
5. 生成并写入 STRM。
6. 更新条目状态与统计。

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

**元数据落点**：见 7.1，可配置为「源目录」「镜像目录」或「两者」。

### 5.7 后处理（Emby / Jellyfin）

- 配置 Emby 地址、API Key、媒体库映射（库名或 ItemId）。
- 应用成功后可选调用：
  - `POST /Library/Refresh`（全库刷新，简单）
  - `POST /Items/{ItemId}/Refresh`（定向刷新，推荐）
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
- 缓存：搜索与详情分别缓存；图片只存 URL，应用时再下载。
- 注意：TMDB 的动漫数据常按「季」组织，与 Bangumi 的「作品」粒度不同，需要映射策略。

### 6.3 Bangumi

- 认证：公开接口需要合法 `User-Agent`；可选 Access Token 提升限额。
- 接口：`/v0/search/subjects`（关键词搜索）、`/v0/subjects/{id}`、`/v0/episodes`。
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
  + 0.10 × episode_score      # 季集数结构匹配
  + 0.10 × popularity_score   # Provider 热度 / 评分归一化
)
```

硬规则：
- 类型不匹配 → 直接淘汰。
- 年份相差 > 2 → 分数上限 79（进入审核）。
- 无候选 → `rejected` 或 `needs_review`（可配置）。

**可解释性**：每个候选保存特征明细与一句话理由，UI 展示「为什么选它 / 为什么不确定」。例如：

> 标题相似度 96%，年份一致，TMDB 类型为电视剧，季集结构一致 → 置信度 93。

### 6.5 人工纠正与缓存

- 用户在条目详情中手动选择候选或输入 Provider ID。
- 纠正结果写入 `overrides`，键为解析指纹（归一化标题 + 年份 + 季 + 集 + 文件大小档位）。
- 下次扫描优先命中 override，不再走搜索；Provider 数据变化时可手动失效。
- 手动纠正的条目置信度记为 100，可按策略自动应用。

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
  - 每个端点独立并发上限（默认 4）。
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
  "run_id": "run_01HX...",
  "status": "planned",
  "policy": "review_all",
  "stats": { "total": 128, "auto": 0, "review": 128, "rejected": 0 },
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

预检结果写入 `change_ops.error` 或 `preflight_json`；预检失败的条目不进入执行。

### 9.3 执行与恢复

- 顺序执行操作；同一媒体条目的操作成组，组内失败则回滚该组已执行的操作（尽力而为），组间互不影响。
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

- 逆序执行反向操作。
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
| POST | `/api/libraries` | 创建媒体库（含端点、类型、模板、策略） |
| PATCH | `/api/libraries/{id}` | 更新配置 |
| POST | `/api/libraries/{id}/test` | 测试端点连通性与能力 |
| POST | `/api/runs` | 创建运行（`library_id`, `mode`） |
| GET | `/api/runs` | 运行历史 |
| GET | `/api/runs/{id}` | 运行详情 |
| GET | `/api/runs/{id}/events` | SSE 进度流 |
| POST | `/api/runs/{id}/cancel` | 取消 |
| GET | `/api/changesets` | 变更单列表 |
| GET | `/api/changesets/{id}` | 变更单详情（含操作） |
| PATCH | `/api/changesets/{id}/operations/{op_id}` | 修改目标路径 / 启用禁用 |
| POST | `/api/changesets/{id}/apply` | 应用（可指定操作子集） |
| POST | `/api/changesets/{id}/undo` | 撤销 |
| GET | `/api/items/{id}` | 媒体条目详情（解析、候选、特征） |
| POST | `/api/items/{id}/match` | 人工指定匹配 |
| GET | `/api/settings` | 设置（密钥脱敏） |
| PUT | `/api/settings/providers` | Provider 配置 |
| PUT | `/api/settings/templates` | 命名模板 |
| PUT | `/api/settings/emby` | Emby 配置 |
| GET | `/api/health` | 健康检查 |

约定：
- 统一分页 `?page=1&page_size=50`。
- 错误响应：`{ "code": "...", "message": "...", "detail": {...} }`。
- 所有变更类接口要求 CSRF（会话模式）或 Bearer Token。
- OpenAPI 由 FastAPI 生成，前端用 `openapi-typescript` 生成类型。

### 10.3 任务执行器

- 单进程 asyncio 执行器，DB 持久化任务状态。
- 启动时恢复 / 标记中断任务；同一媒体库默认串行，避免并发改同一目录。
- 每个运行分阶段执行，阶段内按条目并发（Provider 请求受 semaphore 限制，文件操作按端点串行或低并发）。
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
- **匹配器**：录制 Provider 响应，固定输入 → 固定分数与候选排序。
- **适配器**：本地 FS 用临时目录做真集成测试；OpenList 用 respx 模拟，另设需要环境变量的 live smoke test。
- **变更单 / 撤销**：状态机测试 + 幂等 / 中断恢复测试；用属性测试生成操作序列。
- **API**：httpx AsyncClient 集成测试，覆盖鉴权、分页、错误码。
- **前端**：Vitest 覆盖 stores / composables；Playwright 覆盖「创建库 → 运行 → 审核 → 应用 → 撤销」主路径（可选）。

---

## 11. 前端设计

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
| **概览** | 媒体库卡片、最近运行、待审变更数、失败告警 |
| **媒体库列表** | 库名、端点、类型、上次运行、状态 |
| **媒体库编辑** | 三步：端点 → 路径与类型 → 规则（模板、Provider 优先级、阈值、STRM 落点） |
| **运行详情** | 阶段时间线、进度、统计、日志、取消 |
| **变更单审核** | 操作 diff、置信度徽章、筛选、批量选择、逐项编辑、应用、撤销 |
| **条目详情** | 原文件名、解析结果、候选列表、特征解释、手动匹配、NFO / STRM 预览 |
| **设置** | 端点（测试连接）、Provider 密钥、命名模板（实时预览）、阈值、Emby |

### 11.3 关键交互

- **运行**：点击后立即返回 `run_id`，页面进入实时进度；完成后跳转变更单。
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

示例：

```yaml
services:
  mediaspider:
    image: mediaspider:latest
    ports:
      - "8080:8080"
    volumes:
      - ./data:/data
      - /mnt/media:/media
    environment:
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
| **M1 引擎** | 本地 FS 扫描 / 解析 / 刮削 / 计划；CLI 可跑；黄金语料测试 | 对真实目录生成合理的变更计划 |
| **M2 变更单 + 本地应用** | 预检、应用、撤销、审计；Vue 审核界面 | 本地库可完成「运行 → 审核 → 应用 → 撤销」 |
| **M3 OpenList 适配** | 列目录、重命名、移动、上传、能力探测；集成测试 | 真实 OpenList 端点完成同等流程 |
| **M4 元数据与 STRM** | NFO、海报、STRM、Emby 刷新 | Emby 能识别并播放 STRM，元数据正确 |
| **M5 置信度门控** | 打分、阈值、自动应用、例外队列 | 稳定库可一键自动整理，低置信度进队列 |
| **M6 自动化** | 定时 / 轮询监控、失败队列、通知 | 新文件自动处理，失败可重试 |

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

---

## 16. 附：首个垂直切片的验收脚本（示例）

1. 在设置页添加本地端点 `/media`，测试通过。
2. 创建媒体库「测试电影」：类型电影，根路径 `/media/movies`，模板默认，策略「全部审核」。
3. 放入 3 个命名混乱的电影文件。
4. 点击运行 → 观察扫描 / 解析 / 刮削进度。
5. 变更单出现 3 条记录：
   - 2 条高置信度（≥ 90）；
   - 1 条低置信度（标题模糊），显示候选与理由。
6. 手动修正低置信度条目 → 应用全部。
7. 检查本地目录：视频已改名、`movie.nfo` 与 `poster.jpg` 存在。
8. 点击撤销 → 文件名恢复，生成的 NFO / 海报被清理，日志可查。
9. 重复一次，接 OpenList 端点，验证同样流程。
10. 生成 STRM，在 Emby 中扫描并播放。

**这个切片跑通，才算设计成立。**

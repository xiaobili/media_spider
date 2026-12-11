# MediaSpider 元数据生成规格（Emby/Kodi NFO 与图片）

> 参照基准：`docs/examples/绝命毒师/`（Emby 风格真实产出，含 tvshow.nfo / season.nfo / S01E01–E03.nfo 与全部图片命名）
> 现状代码：`backend/app/pipeline/nfo.py`（Kodi 最小子集）、`backend/app/pipeline/planner.py`（元数据操作落点）
> 上位文档：`docs/backend-design.md` §8.5–8.6（计划与应用）、§12.5（XML 安全）
> 文档状态：已实现 v0.2 · 2026-12-11（`nfo.py` / `planner.py` / providers / scraper / tests）
> 本文档负责：四种 NFO 的字段清单与映射、图片命名、路径约定、可配置开关与验收标准。实施时按 §7 的差距清单改动。

---

## 0. 一页纸摘要

### 目标

生成的 NFO 与图片**逐文件对齐** `docs/examples/绝命毒师/` 的格式，使 Emby / Jellyfin / Kodi 直接识别，无需二次整理：

- **剧集**：`tvshow.nfo`（剧集级）+ 每季 `season.nfo` + 每集 `SxxEyy.nfo`（与视频同 stem）。
- **电影**：`movie.nfo`（与视频同目录）。
- **图片**：`folder.jpg` / `poster.jpg` / `backdrop.jpg` / `fanart.jpg` / `landscape.jpg` / `logo.png` / `season{NN}-poster.jpg` / 单集 `SxxEyy-thumb.jpg`。
- 字段来源优先 TMDB（`zh-CN` 回退 `en-US`），Bangumi 补齐动漫；缺失字段按 §6 规则省略或占位，**绝不输出空值假数据**。

### 关键决策

| 决策 | 选择 | 理由 |
|---|---|---|
| XML 声明 | `<?xml version="1.0" encoding="utf-8" standalone="yes"?>` + 换行 + 两空格缩进 | 与示例逐字节一致（现状声明为 `UTF-8` 且无缩进） |
| 字段顺序 | 按示例文件顺序输出 | Emby/Kodi 不敏感，但 diff 友好、便于 golden 对照 |
| `uniqueid` 与扁平 id | **同时输出**：扁平 `imdb_id`/`tmdbid`/`tvdbid` + Kodi `uniqueid` | 示例用扁平标签（Emby 识别）；`uniqueid` 保留兼容 Kodi，默认属性跟随当前 provider |
| 演员 thumb | 使用 **在线地址**：TMDB `profile_path` 拼 `{image_base}/w185{profile_path}` | 与 Provider 头像原图一致；Emby/Kodi 直接拉取，无需本地头像文件 |
| `runtime` | 剧集顶层按示例写 `0`；电影写实际分钟数 | 示例顶层 `<runtime>0</runtime>`，由 Emby 自行汇总 |
| `dateadded` | 本地时区（`MEDIASPIDER_TZ`）`YYYY-MM-DD HH:MM:SS` | 与示例一致（示例为 +08:00 本地时间） |
| NFO 图片引用 | **不写 `<art>`** | Emby/Jellyfin 按规范图片文件名自动识别，避免路径绑定 |
| 图片下载失败 | 对应操作 `failed`，不阻塞 NFO 与视频操作 | 同 M4 既有策略（docs/backend-design.md §13） |

### 不做（本规格范围外）

- 抓取 / 落地演员头像本地文件（`thumb` 直接写在线 URL，不缓存到 `/config/metadata/People/...`）。
- `theme.mp3`、预告片、`extrafanart` 等多余产物。
- NFO 中的 `<art>` 引用：图片按规范文件名落盘，由播放器自动发现。
- 电影 `set`（合集）标签、动漫 `anidb` 等示例未出现的扩展标签。

---

## 1. 目录与文件命名规格

对齐齐名示例文件；所有路径为相对媒体库根的逻辑路径（POSIX、NFC），目标目录由命名模板渲染（现状 `_show_dir` / `target_video_dir`，见 `planner.py`）。

### 1.1 剧集（`media_type = tv / anime`）

```
{Show}/
├── tvshow.nfo               # 剧集级 NFO（每剧一份）
├── folder.jpg               # 剧集海报（poster，Emby 命名）
├── poster.jpg               # 剧集海报（poster，Kodi/旧播放器命名）
├── backdrop.jpg             # 剧集背景（fanart，Emby 命名）
├── fanart.jpg               # 剧集背景（fanart，Kodi/旧播放器命名）
├── landscape.jpg            # 剧集横幅（thumb/landscape）
├── logo.png                 # 剧集 logo（clearlogo）
├── season{NN}-poster.jpg    # 每季海报，NN 为两位季号（如 season01-poster.jpg）
└── Season {NN}/
    ├── season.nfo           # 季级 NFO（每季一份）
    ├── {SxxEyy}.nfo         # 单集 NFO，stem 与目标视频文件一致
    └── {SxxEyy}-thumb.jpg   # 单集剧照
```

- 海报与背景各写两份：`folder.jpg` + `poster.jpg`（同一 `poster_url`）、`backdrop.jpg` + `fanart.jpg`（同一 `backdrop_url`），兼容只认旧文件名的播放器；执行器按 URL 缓存，重复上传不会重复下载。
- `{SxxEyy}` 与视频文件命名模板渲染的 stem 完全一致（现状：`join_logical_path(target_video_dir, target_video_stem + ".nfo")`，thumb 为 `target_video_stem + "-thumb.jpg"`）。
- 季目录名沿用命名模板（示例为 `Season 01`）；`season{NN}-poster.jpg` 位于**剧目录**而非季目录（与示例一致）。
- 季号补齐两位：`season=1` → `season01-poster.jpg`；`season=0`（SP）→ `season00-poster.jpg`。

### 1.2 电影（`media_type = movie`）

```
{Movie}/
├── movie.nfo                # 固定名 movie.nfo（现状，见 planner.py:464）
├── folder.jpg               # 海报（Emby 命名）
├── poster.jpg               # 海报（Kodi/旧播放器命名）
├── backdrop.jpg             # 背景（Emby 命名）
├── fanart.jpg               # 背景（Kodi/旧播放器命名）
├── landscape.jpg            # 横幅（有图才生成）
└── logo.png                 # logo（有图才生成）
```

- 电影不生成 `season*.jpg` / `tvshow.nfo` / `season.nfo`。
- 海报与背景同样各写两份（`folder`/`poster`、`backdrop`/`fanart`），与剧集保持一致。

### 1.3 命名冲突

- 图片 / NFO 目标已存在且内容 hash 不同 → 按既有覆盖策略：先备份再替换（docs/backend-design.md §8.5.6、§8.6.3）。
- `landscape.jpg` / `logo.png` Provider 无图时不生成对应操作（不占位、不报错）。

---

## 2. tvshow.nfo 字段规格

根元素 `<tvshow>`。逐字段对照示例 `docs/examples/绝命毒师/tvshow.nfo`；顺序即输出顺序。

| # | 标签 | 示例值 | 来源（`media_items.metadata_json` / Provider） | 缺失策略 |
|---|---|---|---|---|
| 1 | `plot` | 中文剧情 | `overview` | 缺失则连同 `outline` 一起省略 |
| 2 | `outline` | 同 plot | `overview`（与 plot 同值） | 同上 |
| 3 | `lockdata` | `false` | 常量 `false` | 恒输出 |
| 4 | `dateadded` | `2026-12-11 07:14:25` | 生成时刻，本地时区 `YYYY-MM-DD HH:MM:SS` | 恒输出 |
| 5 | `title` | 绝命毒师 | `title` | 恒输出（无 title 不生成 NFO） |
| 6 | `originaltitle` | Breaking Bad | `original_title` | 省略 |
| 7 | `originallanguage` | en | `original_language`（新增，TMDB `original_language`） | 省略 |
| 8 | `rating` | 8.96 | `rating`，原样格式化（保留 provider 精度） | 省略 |
| 9 | `year` | 2008 | `year` | 省略 |
| 10 | `mpaa` | TV-MA | `content_rating`（新增，TMDB `content_ratings` 取 US） | 省略 |
| 11 | `imdb_id` | tt0903747 | `external_ids.imdb` | 省略 |
| 12 | `tmdbid` | 1396 | provider=tmdb 时 `provider_id`；或 `external_ids.tmdb` | 省略 |
| 13 | `premiered` | 2008-01-20 | `first_air_date`（新增；现状无 premiered 来源） | 省略 |
| 14 | `releasedate` | 2008-01-20 | 同 `premiered` | 省略 |
| 15 | `enddate` | 2013-09-29 | `last_air_date`（新增） | 省略 |
| 16 | `runtime` | 0 | 常量 `0`（剧集顶层） | 恒输出 |
| 17 | `genre` ×N | 犯罪 / 剧情 | `genres[]`，每个一行 | 无则省略 |
| 18 | `studio` ×N | AMC … | `networks[]`（新增，TMDB `networks[].name`）→ 追加制作公司 `studios[]`（可选） | 无则省略 |
| 19 | `tag` ×N | albuquerque… | `keywords[]`（新增，TMDB `keywords.results[].name`，原样小写英文） | 无则省略 |
| 20 | `tvrageid` | 18164 | `external_ids.tvrage` | 省略 |
| 21 | `tvdbid` | 81189 | `external_ids.tvdb` | 省略 |
| 23 | `actor` ×N | 见 §2.2 | `credits.cast[]` + `credits.crew[]`（新增） | 无则省略 |
| 24 | `id` | 81189 | 默认 provider id：tvdb 优先，否则当前 `provider_id` | 省略 |
| 25 | `uniqueid` ×N | （示例无） | 现状保留：`external_ids` + provider 默认 | 无则省略 |
| 26 | `episodeguide` | 见 §2.3 | tvdb id 存在时按模板生成 | 省略 |
| 27 | `season` | -1 | 常量 `-1` | 恒输出 |
| 28 | `episode` | -1 | 常量 `-1` | 恒输出 |
| 29 | `status` | Ended | `status`（新增，TMDB `status`：Ended/Returning Series/Canceled…） | 省略 |

### 2.1 图片引用（不写入 NFO）

NFO **不输出 `<art>`**。Emby / Jellyfin 会按规范文件名自动发现同目录图片：

- 剧目录：`folder.jpg` / `poster.jpg`（poster）、`backdrop.jpg` / `fanart.jpg`（fanart）、`landscape.jpg`、`logo.png`
- 季海报：`season{NN}-poster.jpg`
- 单集剧照：`{stem}-thumb.jpg`

`mirror` 端点与源目录保持相同文件名，播放器同样可自动识别。

### 2.2 `<actor>` 子元素（tvshow / season 共用结构）

```xml
<actor>
  <name>布莱恩·克兰斯顿</name>
  <role>Walter White</role>
  <type>Actor</type>
  <sortorder>0</sortorder>
  <thumb>https://image.tmdb.org/t/p/w185/7yn9FZmx0ieMKJ9QFBKSR1C2j9I.jpg</thumb>
</actor>
```

| 子标签 | 取值 |
|---|---|
| `name` | 演员 / 职员本地化姓名（TMDB `credits` 的 `name`，zh-CN 详情） |
| `role` | `character`；crew 为 `job`（Producer / Creator…）。Actor 恒有 role；crew 的 role 即工种名 |
| `type` | `Actor` / `GuestStar` / `Producer` / `Creator` / `Director` / `Writer`（由 crew job 映射，见 §6.2） |
| `sortorder` | cast 按 TMDB `order`；crew **不写** sortorder（与示例一致：示例中 Producer/Creator 无 sortorder） |
| `thumb` | **在线地址**：TMDB `credits` 中的 `profile_path` 拼接为 `{image_base}/w185{profile_path}`；`image_base` 默认 `https://image.tmdb.org/t/p`（可由 settings 覆盖，Bangumi 用其头像原图 URL）。**无头像（`profile_path` 为 null）时省略 `<thumb>`**（对齐示例中无 thumb 的 actor，如 Roberta Marquez Seret） |

排序规则（与示例一致）：先 `sortorder` 升序的主演（Actor），穿插 crew 不影响；crew 排在对应位置。简化实现：**cast 按 order 输出全部，crew（Producer/Creator 等）按 TMDB 返回顺序输出**，整体按示例的「主演 0–9 → 客串 500+ → crew」序。MVP 实现：cast（order 升序）→ crew（Producer → Creator → 其他）。

### 2.3 `<episodeguide>` 子元素

```xml
<episodeguide>
  <url cache="{tvdbid}.xml">http://www.thetvdb.com/api/{TVDB_API_KEY}/series/{tvdbid}/all/zh-cn.zip</url>
</episodeguide>
```

- 仅当存在 `external_ids.tvdb` 时输出。
- `{TVDB_API_KEY}` 使用示例中的公开 Kodi 刮削器 key `1D62F2F90030C444`（示例原样）；做成常量，允许 settings 覆盖。
- `cache` 属性 = `{tvdbid}.xml`。

---

## 3. season.nfo 字段规格

根元素 `<season>`。对照示例 `Season 01/season.nfo`。

| # | 标签 | 来源 | 缺失策略 |
|---|---|---|---|
| 1 | `plot` | 季 overview（TMDB `season/{n}.overview`，zh-CN）→ 缺失时回退剧集 `overview` | 两者皆无则连同 outline 省略 |
| 2 | `outline` | 同 plot | 同上 |
| 3 | `lockdata` | 常量 `false` | 恒输出 |
| 4 | `dateadded` | 同 §2 | 恒输出 |
| 5 | `title` | `第 {n} 季`（示例格式："第 1 季"）；Provider 有季名（`season.name`）时用季名 | 恒输出（至少有「第 n 季」） |
| 6 | `year` | 季首播年（`season.air_date` 年）→ 回退剧集 `year` | 省略 |
| 7 | `tvdbid` | 季级 tvdb id（示例 30272）；无季级时**省略**（不写剧集级 id） | 省略 |
| 8 | `tmdbid` | 季级 tmdb id（示例 3572，TMDB `season/{n}.id`） | 省略 |
| 9 | `premiered` / `releasedate` | 季 `air_date` | 省略 |
| 10 | `studio` | 空标签 `<studio />`（示例为空）；有季级制作方时填 | 输出 `<studio />`（对齐示例） |
| 12 | `actor` ×N | 季级 cast（TMDB `season/{n}.credits`）→ 回退剧集 cast；结构同 §2.2 | 无则省略 |
| 13 | `seasonnumber` | 季号整数 | 恒输出 |

- 现状 `season_nfo(season_number, title)` 仅输出两标签；扩展为接收完整季 metadata payload。
- 示例季 plot 与剧集 plot 不同（季级简介），实现时优先季级。

---

## 4. 单集 NFO（SxxEyy.nfo）字段规格

根元素 `<episodedetails>`。对照示例 `S01E01.nfo`。文件名 = 目标视频 stem + `.nfo`。

| # | 标签 | 来源（单集 `metadata_json`，由 scraper 分发时扩展） | 缺失策略 |
|---|---|---|---|
| 1 | `plot` | 集 overview（TMDB 集级 `overview`，zh-CN） | 省略 |
| 2 | `lockdata` | 常量 `false` | 恒输出 |
| 3 | `dateadded` | 同 §2 | 恒输出 |
| 4 | `title` | 集标题（本地化） | 恒输出 |
| 5 | `originaltitle` | 集原始标题（en） | 省略 |
| 6 | `showtitle` | 所属剧集 `title`（示例「绝命毒师」） | 恒输出（剧集必有 title） |
| 7 | `season` / `episode` | 集号整数 | 恒输出 |
| 8 | `aired` | 集 `air_date` | 省略 |
| 9 | `year` | `air_date` 年份 | 省略 |
| 10 | `rating` | 集级评分（TMDB 集 `vote_average`） | 省略 |
| 11 | `mpaa` | 继承剧集 `content_rating`（示例无集级时省略） | 省略 |
| 12 | `imdb_id` / `tvdbid` / `tmdbid` / `tvrageid` | 集级 external_ids（TMDB 集 `external_ids`） | 各标签独立省略 |
| 13 | `director` ×N | 集 `crew` 中 job=Director（中文名） | 省略 |
| 14 | `writer` ×N | 集 `crew` 中 job=Writer | 省略 |
| 15 | `credits` ×N | 同 writer（示例 director/writer/credits 同人） | 省略 |
| 16 | `studio` | 空标签 `<studio />` | 输出 `<studio />`（对齐示例） |
| 18 | `actor` ×N | 集级 cast（`type=Actor`，sortorder 0–5…）+ 客串（`type=GuestStar`，sortorder 500+）；结构同 §2.2 | 无则省略 |
| 19 | `fileinfo` | `<fileinfo><streamdetails /></fileinfo>` 空结构 | 恒输出空（对齐示例；不内置媒体探测） |
| 20 | `uniqueid` ×N | 集级 external_ids + provider 默认 | 省略 |

- 客串与主演合并在一个 actor 列表，`type` 区分（示例主演为 `Actor`、本集客串为 `GuestStar`）。
- NFO 不写图片引用；剧照按 `{stem}-thumb.jpg` 落盘，由播放器自动识别。

---

## 5. movie.nfo 字段规格

根元素 `<movie>`。示例未含电影，按同一风格 + Kodi 电影标签推导；字段来源与剧集一致。

| # | 标签 | 来源 | 缺失策略 |
|---|---|---|---|
| 1 | `plot` / `outline` | `overview` | 省略 |
| 2 | `lockdata` / `dateadded` | 常量 / 生成时刻 | 恒输出 |
| 3 | `title` / `originaltitle` | `title` / `original_title` | title 恒输出 |
| 4 | `originallanguage` | `original_language` | 省略 |
| 5 | `rating` / `year` | `rating` / `year` | 省略 |
| 6 | `mpaa` | `content_rating`（TMDB movie `release_dates` US） | 省略 |
| 7 | `premiered` / `releasedate` | `release_date` | 省略 |
| 8 | `runtime` | `runtime_minutes`（实际分钟数，非 0） | 省略 |
| 9 | `genre` ×N / `studio` ×N / `tag` ×N | `genres[]` / 制作公司 / `keywords[]` | 无则省略 |
| 10 | `imdb_id` / `tmdbid` | `external_ids.imdb` / provider_id | 省略 |
| 12 | `actor` ×N | `credits`，结构同 §2.2 | 省略 |
| 13 | `director` / `writer` / `credits` | `credits.crew` | 省略 |
| 14 | `id` / `uniqueid` | 同 §2 #24/#25 | 省略 |
| 15 | `fileinfo` | 空结构 | 恒输出空 |

---

## 6. 通用规则

### 6.1 XML 输出

- 声明：`<?xml version="1.0" encoding="utf-8" standalone="yes"?>`，后随 `\n`。
- 缩进两空格；标签顺序固定（§2–§5 表序）；空元素写作 `<tag />`。
- 全部文本经 XML 转义（现状 `ElementTree` 已保证）；不解析外部实体（防 XXE，docs/backend-design.md §12.5）。
- 换行符 `\n`；文件末尾一个换行。编码 UTF-8（无 BOM）。

### 6.2 空值策略

- 标量：`None` / 空字符串 / 空列表 → **整个标签省略**（除 §2/§3/§4 标注「恒输出」或「输出 `<studio />`」者）。
- `rating` 原样输出 provider 浮点（示例 `8.96` / `8.51`，不强制两位）。
- 日期一律 `YYYY-MM-DD`；`dateadded` 为 `YYYY-MM-DD HH:MM:SS` 本地时区。
- crew job → `type` 映射：`Director`→Director、`Writer`→Writer、`Producer`→Producer、`Creator`→Creator、其余 crew → 按 job 原样作 `type`；cast → `Actor`（剧/季/电影）或 `GuestStar`（单集中非主演）。

### 6.3 id 与默认 uniqueid

- 扁平标签优先 `external_ids`（imdb/tvdb/tvrage）；`tmdbid` 在 provider=tmdb 时取 `provider_id`。
- 顶层 `<id>`：tvdb 优先，缺省当前 `provider_id`。
- `uniqueid` 默认属性 = 当前 `match_provider`（现状逻辑保留）。

### 6.4 可配置开关（写入 `libraries.scan_options_json` 或独立 `metadata_options`）

| 开关 | 默认 | 说明 |
|---|---|---|
| `nfo_style` | `emby_full` | `emby_full`（本规格）/ `kodi_minimal`（现状子集），保留旧行为可回退 |
| `include_episodeguide` | `true` | 有 tvdb 时输出 episodeguide |
| `actor_thumb_size` | `w185` | TMDB 头像尺寸档位（`w45`/`w185`/`h632`/`original`）；`thumb` 恒为在线地址，无头像时省略标签 |
| `movie_poster_name` | `folder.jpg` | 电影海报文件名（旧行为 `poster.jpg` 可选） |

### 6.5 数据来源扩展需求（对 Provider 的增量）

现状 `Metadata`/`EpisodeMeta`（`providers/base.py`）缺：actors/crew（含 `profile_path` 头像）、networks、keywords、content_rating、status、original_language、first/last_air_date、季/集级 external_ids、季/集 overview 与评分、图片的 landscape/logo URL。

实施时按 §7 扩展 `Metadata` 与 TMDB `_tv_metadata`/`_movie_metadata`/`fetch_season`/`fetch_episodes`，Bangumi 尽力映射（无 keywords/mpaa 时省略）。所有新字段入库 `metadata_json`，供 planner/nfo 消费。

---

## 7. 与现状的差距清单（实施索引）

> 状态（2026-12-11）：下表各模块已按规格实现。`nfo_style` 开关位于
> `scan_options.nfo_style`，默认 `emby_full`，可回退 `kodi_minimal`。

| 模块 | 实现前 | 目标（本规格） |
|---|---|---|
| `nfo.py` 声明/格式 | `UTF-8`、无缩进 | `utf-8 standalone="yes"`、两空格缩进、末尾换行 |
| `tvshow_nfo` | 6 个基础标签 + uniqueid | §2 全部 29 项 |
| `season_nfo` | seasonnumber + title | §3 全部（含 ids/actor） |
| `episode_nfo` | title/season/episode/aired/plot | §4 全部（含 showtitle/actor/fileinfo/ids） |
| `movie_nfo` | 基础子集 | §5 全部 |
| `planner.py` 电影海报 | `poster.jpg`（:538） | `folder.jpg` + `poster.jpg` + `backdrop.jpg` + `fanart.jpg` + 可选 landscape/logo |
| `planner.py` 剧集图片 | 仅 `poster.jpg`（:503） | `folder`/`poster`/`backdrop`/`fanart`/`landscape`/`logo`/`season{NN}-poster`/`-thumb` |
| `providers/base.py` | 无 actors/keywords/networks 等 | §6.5 字段扩展 |
| `providers/tmdb.py` | `append_to_response=external_ids` | 追加 credits/keywords/content_ratings/release_dates/images |
| 配置 | 无 | §6.4 开关 |
| 测试 | `tests/unit/test_nfo.py` 最小子集 | §8 golden 对照 |

实现备注：

- 演员 thumb 使用 TMDB `profile_path` 在线地址；无头像时省略标签。
- 集级 imdb/tvdb 需逐集外部 ID 请求，按"不逐集请求 Provider"的既有约束，仅写入季接口已返回的集 `tmdb` id；其余集级 id 缺失时省略。
- Bangumi 不逐条目拉取演职员；`credits` 为空时 NFO 省略 actor 标签。
- 新图片操作用的 role 为既有枚举：`poster`（folder/poster/季海报/剧照）、`fanart`（backdrop/fanart）、`other`（landscape/logo）。
- NFO 不输出 `<art>`；图片按规范文件名落盘，由 Emby/Jellyfin/Kodi 自动发现。
- 海报/背景同时写 Emby 命名（`folder`/`backdrop`）与旧播放器命名（`poster`/`fanart`）；执行器按 URL 缓存下载结果，成对上传不增加网络请求。

---

## 8. 验收标准

1. **Golden 对照**：以 `docs/examples/绝命毒师/` 的 4 个 NFO 为 golden，构造同内容 metadata 调用生成器，逐字段比对（允许 `dateadded` 差异）。新增 `tests/golden/nfo/`。
2. **播放器识别**：生成的绝命毒师目录被 Emby 直接识别为剧集，海报/背景/季海报/单集剧照就位，演员表可见且头像来自 TMDB 在线地址（无头像的演员显示默认头像，不裂图）。
3. **单测**：`test_nfo.py` 覆盖四种类型全字段 + 缺失省略 + XML 转义 + 在线 thumb 拼接（含 `profile_path=null` 时省略 thumb）+ episodeguide；既有测试全部更新通过。
4. **集成**：`tests/integration/test_metadata_planning.py` 断言 movie 海报落点为 `folder.jpg` 与 `poster.jpg`、背景含 `backdrop.jpg` 与 `fanart.jpg`，剧集另含 `season01-poster.jpg` 操作。
5. **回归**：`uv run pytest` 全绿；ruff/mypy 通过。
6. **可回退**：`nfo_style=kodi_minimal` 时输出与现状一致。

---

## 9. 实施建议（顺序）

1. 扩展 `providers/base.py` 数据类 + TMDB provider 抓取（§6.5），入 `metadata_json`。
2. 重写 `nfo.py` 四函数 + 格式化（§6.1），先加 golden 测试再实现（TDD）。
3. 更新 `planner.py` 图片/NFO 落点与命名。
4. 加 §6.4 开关，默认 `emby_full`。
5. 跑 §8 验收，更新 `docs/backend-design.md` §8.5.3 与 M4 记录。

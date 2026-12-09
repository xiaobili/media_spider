# M0 解析评测索引

- 样本来源：OpenList `/BAIDU/Test`、`/BAIDU/Test1`、`/BAIDU/Test2`
- 解析器：guessit `4.5.5`
- 性质：只读评测，不修改 OpenList 上的任何文件

| 报告 | 样本 | 结论 |
|---|---|---|
| [guessit-report.md](guessit-report.md) | 106 个平铺剧集文件 | 仅文件名标题 0/106；父目录 + 分隔符归一化 + 前导数字兜底 106/106 |
| [guessit-seasons-report.md](guessit-seasons-report.md) | 12 个季结构文件（S1/S2） | 完整相对路径 12/12；`剧名 + S1 + 集数` 合成会被当成多季 |
| [guessit-movies-report.md](guessit-movies-report.md) | 4 个电影文件 | 父目录 + 文件名命中目录名 4/4；`4KSDR`、`杜比视界`、`中英字幕` 需自定义规则 |
| [guessit-anime-report.md](guessit-anime-report.md) | 52 个动漫视频（2 套发布组） | 顶层剧名 + 文件名 52/52；发布组目录 `[01-26]` 会污染 guessit |

## 写操作压测（M0）

| 报告 | 范围 | 结论 |
|---|---|---|
| [openlist-write-report.md](openlist-write-report.md) | `/123/Test`、`/BAIDU/Test`、`/QUARK/Test` | 123 / BAIDU 70/71；QUARK 71/74；三驱动 `rename` 覆盖同名文件均失败；`remove + upload` 全部成功 |
| [quark-file-probe.md](quark-file-probe.md) | `/QUARK/Test` | 扩展名 / 大小 / 二进制内容均不限制；30 秒最终一致性 |

写操作关键结论：

1. **HTTP 200 不等于成功**：必须检查业务 `code`。`403 file exists`、`500 object not found` 都可能伴随 HTTP 200。
2. **`rename` 的 `overwrite=true` 在三驱动全部失败**：覆盖写必须用「备份 → 移除 / 移动到备份 → 上传 → 验证」。
3. **QUARK 最终一致性窗口约 30 秒**：上传、`mkdir`、`move` 后要 `get` + `list` 双验证，超时建议 45 秒。
4. **`File-Path` 编码按驱动探测**：123 / BAIDU 用 `quote(path, safe="")`；QUARK 有时需 `quote(path, safe="/")` 或 raw。
5. 所有测试目录已清理，未触碰现有媒体文件。

## 核心结论

1. **标题以目录为准**：文件名通常不含剧名 / 片名；电影的父目录、剧集的上级目录、动漫的顶层作品目录才是可靠标题源。
2. **按布局选择输入**：
   - 电影：`父目录 + 文件名`
   - 季结构：真实相对路径，或 `剧名 SxxExx`
   - 动漫：`顶层剧名 + 文件名`，或 `文件名 + expected_title`
3. **不要喂发布组目录**：`[喵萌奶茶屋][...][01-26]` 会让 guessit 解析出 `title=LIAR GAME 01-26`、`episode=[1..26]`。
4. **release_group 自行提取**：取文件名第一个括号组；guessit 会把 `ASSx2` / `JPSC` 当成发布组。
5. **自定义标签**：`4K` / `4KSDR` → 2160p；`杜比视界` / `HDR` → 动态范围；`中英字幕` / `简日双语` → 字幕标记。
6. **兜底与置信度**：目录提取剧名/季 + 前导数字兜底集数；结构不完整的条目进入人工审核。

## 复跑

```bash
# 1. 只读列出 OpenList 目录（--refresh 强制刷新缓存）
python3 scripts/openlist_list.py --config openlist-token.toml --root /BAIDU/Test  --refresh --out /tmp/mediaspider_m0/tv.json
python3 scripts/openlist_list.py --config openlist-token.toml --root /BAIDU/Test1 --refresh --out /tmp/mediaspider_m0/movies.json
python3 scripts/openlist_list.py --config openlist-token.toml --root /BAIDU/Test2 --refresh --out /tmp/mediaspider_m0/anime.json

# 2. 分布局评测
uv run --with guessit python scripts/guessit_eval.py         --input /tmp/mediaspider_m0/tv.json
uv run --with guessit python scripts/guessit_eval_seasons.py --input /tmp/mediaspider_m0/tv.json
uv run --with guessit python scripts/guessit_eval_movies.py  --input /tmp/mediaspider_m0/movies.json
uv run --with guessit python scripts/guessit_eval_anime.py   --input /tmp/mediaspider_m0/anime.json

# 3. 写操作压测（务必先 dry-run；测试目录会自动清理）
python3 scripts/openlist_write_test.py --config openlist-token.toml \
  --roots /123/Test,/BAIDU/Test,/QUARK/Test --iterations 5
python3 scripts/openlist_write_test.py --config openlist-token.toml \
  --roots /123/Test,/BAIDU/Test,/QUARK/Test --iterations 5 --execute
```

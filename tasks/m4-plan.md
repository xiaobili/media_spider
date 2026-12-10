# Implementation Plan: MediaSpider M4 元数据与 STRM

Source spec: `docs/backend-design.md` §8.7、§8.8、§7.1–7.5、附录 A.2/A.3；`docs/design.md` §5.6、§5.7、§7.3–7.5
前置计划：`tasks/plan.md`、`tasks/m1b-plan.md`、`tasks/m2-plan.md`、`tasks/m3-plan.md`

## Overview

在计划/执行链路上补齐元数据产物：Kodi NFO、海报/背景图、STRM，并接入 Emby 刷新。
计划阶段按 `metadata_target` 与 `strm_targets` 生成 `write_text` / `upload` 操作；
执行阶段下载图片、写 NFO/STRM 到源目录或镜像端点，刷新 Emby 失败只告警。

## Assumptions

1. NFO 只生成播放器可识别子集；UTF-8 + XML 转义，不解析外部实体。
2. 海报来源为 Provider 元数据中的 poster_url；下载上限 20 MB，失败标记操作 failed 不阻塞主流程。
3. `metadata_target`：source / mirror / both；source 写库内目标目录，mirror 写镜像端点。
4. STRM：每电影/单集一个；`url_strategy=resolver` 写 `/api/stream/{token}`；`direct` 调用端点解析播放地址。
5. Emby 刷新在应用完成后异步执行，失败只记日志；配置为全局 Emby 地址 + API Key（加密）。

## Architecture Decisions

- `pipeline/nfo.py`：纯函数生成 movie/tvshow/season/episode NFO 与 STRM 内容。
- `pipeline/strm.py`：播放地址策略（resolver/direct）与 STRM 内容模板渲染。
- `services/playback_service.py`：签名 token（HMAC，含 endpoint_id/logical_path/expires_at）与播放地址解析。
- `api/stream.py`：`GET /api/stream/{token}` 校验后 302。
- `adapters/base.py` 增加 `playback_url(path)`；OpenList 实现，本地返回 None。
- Planner 增加元数据操作：payload 带 `target: {endpoint_id, root_path}` 与 `content` / `source_url`。
- Executor 支持按 payload 目标端点选择适配器写 mirror；`upload` 支持从 URL 下载后上传。
- `adapters/emby.py` + `services/emby_service.py`：应用完成后 `POST /Items/{id}/Refresh` 或 `/Library/Refresh`。

## Task List

### Phase 1: 生成器

- [x] Task 1: NFO 与 STRM 生成器
  - Verify: `cd backend && uv run pytest tests/unit/test_nfo.py tests/unit/test_strm.py`
  - Deps: None

### Phase 2: 计划与执行

- [x] Task 2: 计划器生成元数据操作
  - Verify: `uv run pytest tests/integration/test_metadata_planning.py`
  - Deps: 1
- [x] Task 3: 执行器多端点与图片下载
  - Verify: `uv run pytest tests/integration/test_metadata_apply.py`
  - Deps: 2

#### Checkpoint: 元数据
- [x] 生成、计划、应用、撤销元数据操作全绿

### Phase 3: 播放与 Emby

- [x] Task 4: 播放 token 与 /api/stream
  - Verify: `uv run pytest tests/api/test_stream.py tests/unit/test_playback.py`
  - Deps: 1
- [x] Task 5: Emby 刷新与设置
  - Verify: `uv run pytest tests/contracts/test_emby.py tests/api/test_settings_emby.py`
  - Deps: 3

### Phase 4: 验收与收尾

- [ ] Task 6: M4 验收、文档、Docker 与全量验证
  - Verify: `uv run pytest tests/integration/test_m4_acceptance.py`；ruff/mypy/pytest；容器 healthy
  - Deps: 4, 5

#### Checkpoint: M4
- [ ] 设计文档 8.7 / 8.8 / 7.3–7.5 验收有自动化证据
- [ ] 工作区可提交

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| XML 注入 / 非法字符 | High | ElementTree 生成 + 严格控制字符 |
| 图片下载失败阻塞应用 | Med | 操作失败不阻塞其他操作；大小/MIME 校验 |
| 镜像端点路径错位 | High | 统一 payload target root；镜像路径测试 |
| STRM token 泄漏 | High | HMAC 签名 + 过期；不含凭据 |
| Emby 不可用拖慢应用 | Med | 异步、短超时、只记日志 |

## Open Questions

- STRM 播放地址稳定性依赖 OpenList raw_url；token 方案便于过期后重取。
- 海报“优先中文”依赖 Provider 语言，M4 直接使用已刮削元数据中的 poster_url。

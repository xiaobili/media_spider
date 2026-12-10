# Implementation Plan: MediaSpider M3 OpenList 适配

Source spec: `docs/backend-design.md` §9.3、§8.6.3、§7.11；M0 `docs/m0/openlist-write-report.md`、`docs/m0/quark-file-probe.md`
前置计划：`tasks/plan.md`、`tasks/m1b-plan.md`、`tasks/m2-plan.md`

## Overview

**状态：M3 已交付（2026-12-10）。**

实现 OpenList 端点适配器，使扫描、计划、应用、撤销在 OpenList 上完成与本地库同等的流程：
`fs/list/get/mkdir/rename/move/put/remove`、能力探测、上传编码缓存、快照一致性验证、
覆盖写与备份恢复。默认使用 respx 契约测试，真实端点 smoke 由环境变量门控。

## Assumptions

1. API Token 直接作为 `Authorization` 头；用户名/密码通过 `/api/auth/login` 换取 token。
2. 能力探测只读：`fs/list` 成功即认为端点在线/已认证；写能力按 OpenList 驱动能力置为 true。
3. 上传编码按 `all → slashes → raw` 探测并缓存；覆盖写由执行器先备份，再 `remove + put`。
4. QUARK 一致性：`get` + `list` 同时可见才算完成，默认 45s，可配置。
5. 不实现播放地址解析（M4）；不默认访问真实 OpenList。

## Architecture Decisions

- `adapters/openlist.py`：`OpenListEndpoint` 实现 `MediaEndpoint`；内部 HTTP 重试、登录、分页、编码缓存、一致性轮询。
- `core/secrets.py`：进程级 secret 供 `build_adapter` 解密端点凭据（单用户单进程）。
- `endpoint_service.build_adapter`：OpenList 解密 creds 并构造适配器；能力探测走适配器。
- `MediaEndpoint.upload/write_text` 增加 `overwrite` 关键字；本地忽略，OpenList 执行覆盖流程。
- 测试：respx 契约 + 内存 OpenList 后端集成；live smoke 环境变量门控。

## Task List

### Phase 1: 适配器

- [x] Task 1: 认证、能力探测、读操作
  - Acceptance: token / 用户名密码登录；fs/list/get 分页；raw_url 下载；能力模型
  - Verify: `uv run pytest tests/contracts/test_openlist_adapter.py`
  - Deps: None
- [x] Task 2: 写操作、编码探测与一致性
  - Acceptance: mkdir/rename/move/put/remove；File-Path 编码缓存；45s get+list 一致性；覆盖 remove+put
  - Verify: `uv run pytest tests/contracts/test_openlist_adapter.py`
  - Deps: 1

#### Checkpoint: 适配器
- [x] 读/写/编码/一致性契约测试全绿

### Phase 2: 接线

- [x] Task 3: 端点构建、凭据解密与端点 API
  - Acceptance: OpenList 端点创建/测试/能力刷新；本地端点不受影响；错误码映射
  - Verify: `uv run pytest tests/api/test_endpoints.py tests/contracts/test_openlist_adapter.py`
  - Deps: 2

### Phase 3: 端到端

- [x] Task 4: 内存 OpenList 后端集成 + live smoke
  - Acceptance: 扫描→计划→应用→撤销在模拟 OpenList 上通过；live smoke 默认跳过
  - Verify: `uv run pytest tests/integration/test_openlist_flow.py`
  - Deps: 3

### Phase 4: 收尾

- [x] Task 5: 文档、OpenAPI、Docker 与全量验证
  - Verify: `uv run ruff check . && uv run mypy app && uv run pytest`；容器 healthy
  - Deps: 4

#### Checkpoint: M3
- [x] 设计文档 9.3 / 8.6.3 的验收有自动化证据
- [x] 工作区可提交（377 passed、1 live skipped、ruff/mypy、OpenAPI 28 paths、容器 healthy）

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| 业务 code 200 误判 | High | 每个响应检查 `code==200` |
| 覆盖写不可靠 | High | 禁止 rename overwrite；备份→remove→put→验证 |
| QUARK 可见性延迟 | High | get+list 双验证、45s、不立即重传 |
| 编码差异 | Med | all/slashes/raw 探测并缓存 |
| 端点凭据解密 | High | 进程级 secret + 端点 id 记录；解析失败 auth error |

## Open Questions

- 真实驱动名（123/BAIDU/QUARK）无法从 API 直接获取；一致性超时按端点可配置，默认 45s。
- 播放地址解析与 STRM 在 M4 实现。

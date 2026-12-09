# Implementation Plan: MediaSpider M1b 计划引擎

Source spec: `docs/backend-design.md` §8.5、§7.8、§7.11.2/7.11.4；`docs/design.md` §7.2
前置计划：`tasks/plan.md`（P0 + M1a，已完成）

## Overview

**状态：M1b 已交付（2026-12-10）。**

在已交付的识别引擎之上实现 **计划引擎**：把已识别条目 + 命名模板翻译成可审阅的
`mkdir / rename / move` 操作，落为 `change_sets` / `change_ops`，支持单部 / 多部选择、
空操作剔除、冲突后缀与计划时预检。M1b 只生成计划，不写媒体文件。

## Assumptions

1. 只规划已存在文件（video / subtitle / nfo / poster / fanart）的移动与改名；
   NFO/海报生成、STRM、镜像/上传、apply/undo 归 M2/M4。
2. 端点仍限本地；OpenList 计划在 M3。
3. 命名模板使用 Jinja2 Sandbox；内置默认模板在启动时按媒体类型落库。
4. 冲突默认追加 ` (1)`；预检失败的操作保留为 `failed`，全部无可用操作时返回 422。
5. 变更单不绑定运行，按生成时的条目 / 文件快照计算。

## Architecture Decisions

- `domain/naming.py`：纯函数（模板编译、渲染、非法字符清洗、长度限制、默认模板）。
- `pipeline/planner.py`：读取 DB 快照 + 适配器，产出 `OperationDraft` 与统计；预检不写文件。
- `services/changeset_service.py`：事务边界、变更单落库、PATCH 操作与统计重算。
- `api/changesets.py` / `api/settings.py`：契约层，统一 `response_model`。
- `change_ops.payload_json` 保存 `reason`、端点上下文与备份策略；`reason` 映射到 DTO。

## Task List

### Phase 1: 命名模板

- [x] Task 1: 命名模板渲染与清洗
  - Acceptance: 默认电影/剧集/动漫模板可渲染；非法字符清洗；单段 120 字符截断保留扩展名；渲染失败回退默认模板
  - Verify: `uv run pytest tests/unit/test_naming.py`
  - Deps: None
- [x] Task 2: 模板落库、默认模板初始化与设置 API
  - Acceptance: 启动时每种媒体类型恰有一个默认模板；`GET /api/settings` 返回模板；`PUT /api/settings/templates` 可新增/修改/设默认
  - Verify: `uv run pytest tests/api/test_settings_templates.py`
  - Deps: 1

#### Checkpoint: 模板
- [x] 命名模板单测 + 设置 API 全绿

### Phase 2: 计划与预检

- [x] Task 3: 目标态与操作生成
  - Acceptance: 电影 / 剧集展开到季/单集；视频按模板生成目标；字幕跟随视频；NFO/海报随目录；mkdir 按目标目录去重；source==target 剔除；同名目标追加 ` (1)`
  - Verify: `uv run pytest tests/integration/test_planner.py`
  - Deps: 1, 2
- [x] Task 4: 预检与变更单落库
  - Acceptance: 源缺失 / 指纹变化 / 能力不足标记 `failed`；全部失败 422；全部空操作 409 NO_CHANGES；成功生成 planned 变更单与统计
  - Verify: `uv run pytest tests/integration/test_changeset_service.py`
  - Deps: 3

#### Checkpoint: 计划
- [x] 计划 / 预检 / 落库集成测试全绿

### Phase 3: API 与 CLI

- [x] Task 5: 变更单 API 与操作编辑
  - Acceptance: POST/GET/list/detail；PATCH target_path / enabled 后重算预检与统计；非 planned 状态 409
  - Verify: `uv run pytest tests/api/test_changesets.py`
  - Deps: 4
- [x] Task 6: CLI plan 与 OpenAPI 快照
  - Acceptance: `mediaspider plan --library ... [--items ...]` 输出变更单摘要；OpenAPI 快照更新
  - Verify: `uv run pytest tests/integration/test_cli_plan.py tests/contracts/test_openapi_snapshot.py`
  - Deps: 5

#### Checkpoint: API/CLI
- [x] API 与 CLI 契约测试全绿，快照一致

### Phase 4: 验收与收尾

- [x] Task 7: M1b 验收测试
  - Acceptance: 单部/多部选择、TV 展开、字幕跟随、冲突后缀、空操作 NO_CHANGES、预检失败
  - Verify: `uv run pytest tests/integration/test_m1b_acceptance.py`
  - Deps: 6
- [x] Task 8: 文档与全量验证
  - Acceptance: 设计文档实现状态、README、任务清单同步；全量 ruff/mypy/pytest 通过
  - Verify: `uv run ruff check . && uv run mypy app && uv run pytest`
  - Deps: 7

#### Checkpoint: M1b
- [x] 设计文档 8.5 / 7.8 的 M1b 验收全部有自动化证据
- [x] 工作区可提交（321 tests、ruff/mypy 通过、OpenAPI 26 paths）

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| 模板输出非法路径 / 穿越 | High | 每段清洗 + `normalize_logical_path` + 根内校验；单测覆盖 |
| 多版本视频目标同名 | Med | 冲突后缀按已占用目标集合去重；测试双版本 |
| 预检 I/O 让计划变慢 | Med | 仅本地端点；每文件一次 stat；能力探测一次 |
| 模板变量缺失（year/episode） | Med | 默认模板条件渲染；StrictUndefined + fallback |
| 变更单与后续 apply 语义漂移 | Med | payload/DTO 严格按设计；M2 直接消费同一模型 |

## Open Questions

- M2 应用时是否需要把 `failed` 预检操作重新纳入？本计划保持 `failed`，由用户重新生成。
- 模板设置 API 的 Provider/Emby 部分在 M3/M4 前以只读占位返回，不提供写入。

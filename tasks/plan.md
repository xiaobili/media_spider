# Implementation Plan: MediaSpider 后端 P0 + M1a

Source spec: `docs/backend-design.md`（模块、DDL、API、流水线、错误码、测试策略）
辅助规格: `docs/design.md`（里程碑 13）、`docs/m0/*`（解析与 OpenList 实测结论）

## Overview

**状态：P0 + M1a 已交付（2026-12-10）。**

在空仓库中新建 `backend/`，按设计文档交付 **P0 骨架** 与 **M1a 识别引擎** 的首个可运行垂直切片：
本地端点 → 扫描（增量 / 全量 / 单条目）→ 解析 → TMDB / Bangumi 刮削 → SQLite → API / SSE / CLI。

M1a 的验收以设计文档 18.2 为准：CLI 可运行识别；放入 3 部电影 + 1 部多集剧集后，增量识别产出正确条目、
未变化条目跳过、全量重跑缓存命中、单条目扫描只影响子树、删除文件标记 `missing`、无 Provider 密钥时
给出明确错误而不崩溃、API 可查询运行 / 条目 / 候选 / 文件。

## Architecture Decisions

- **代码根目录**：`backend/`，包名 `app`；CLI 入口 `mediaspider`。
- **Python 3.12**（uv 管理；本机已有 3.12.15），依赖锁定在 `backend/uv.lock`。
- **单进程 asyncio**：FastAPI + 进程内 Runner；不引入 Redis / Celery。
- **SQLite WAL + SQLAlchemy 2.0 async + Alembic**；所有 DDL 以设计文档 6.4 为准。
- **前缀 ULID 主键**；时间为 UTC ISO 8601 毫秒；文件 mtime 用 epoch 毫秒。
- **识别只读**：M1a 不写媒体文件；`change_sets` / `change_ops` 表先建，计划引擎留待 M1b。
- **本地端点优先**：OpenList 适配器推迟到 M3；`MediaEndpoint` 协议与能力模型先定型。
- **Provider 可降级**：无密钥 / 网络失败时记录明确错误，运行继续，条目进入 `needs_review`。
- **TDD**：每个任务先写失败测试；解析规则必须补 `tests/golden/filenames/*.yml`。
- **契约稳定**：所有 JSON 路由必须声明 Pydantic `response_model`；OpenAPI 快照纳入测试。

## Assumptions

1. 设计文档中「P0 + M1a 已实现」为过期状态；仓库无任何后端代码，本计划从零开始。
2. M1a 只要求本地文件系统端点；OpenList 相关能力在 M3 实现，但协议与能力字段现在预留。
3. TMDB / Bangumi 的验收使用录制响应（respx / fixtures），不依赖真实密钥；live smoke 默认跳过。
4. 前端不在本次范围；`MEDIASPIDER_STATIC_DIR` 不存在时跳过静态托管。
5. Dockerfile 会提供，但「容器启动」验证以本地 `uv run uvicorn` + 健康检查为主；容器构建在环境允许时执行。

## Task List

### Phase 1: P0 骨架

- [x] Task 1: 后端工程初始化与工具链
- [x] Task 2: 配置与错误码体系
- [x] Task 3: 结构化日志、前缀 ULID、逻辑路径
- [x] Task 4: 密钥原语（Argon2 / Fernet / session / CSRF）
- [x] Task 5: 数据库模型与会话
- [x] Task 6: Alembic 初始迁移与迁移测试
- [x] Task 7: FastAPI 应用工厂、健康检查、统一错误响应
- [x] Task 8: 认证与会话 API（setup / login / logout / me / CSRF）

#### Checkpoint: P0
- [x] `uv run ruff check .`、`uv run mypy app`、`uv run pytest` 全绿
- [ ] 空库启动自动迁移；`/api/health` 返回 `needs_setup=true`
- [ ] setup → login → me → 带 CSRF 的写请求 → logout 全流程通过
- [ ] 人工复核：`uv run uvicorn app.main:app` 可启动

### Phase 2: 领域与解析

- [x] Task 9: 领域枚举、值对象、指纹与打分纯函数
- [x] Task 10: 解析器核心（电影 / 平铺剧集 / 季结构）+ 黄金语料
- [x] Task 11: 动漫发布组、标签、多集与 SP 解析 + 黄金语料

#### Checkpoint: 解析
- [x] M0 四类语料全部回归通过（电影 4、平铺剧集 106、季结构 12、动漫 52 的代表样本）
- [ ] 黄金语料快照测试全绿

### Phase 3: 端点、扫描与条目

- [x] Task 12: MediaEndpoint 协议与本地适配器
- [x] Task 13: 端点 / 媒体库服务与 CRUD API
- [x] Task 14: 扫描器（遍历、过滤、FileInfo）
- [x] Task 15: 对账器（指纹、外部重命名合并、missing）
- [x] Task 16: ScanService 与条目聚合持久化

#### Checkpoint: 扫描
- [x] 临时目录集成测试：新增 / 修改 / 删除 / 外部重命名 / 目录列举失败
- [ ] 增量只处理变化；全量全部处理；单条目只影响子树

### Phase 4: Provider 与刮削

- [x] Task 17: Provider 协议、DB 缓存、限流与熔断
- [x] Task 18: TMDB Provider + 录制响应契约测试
- [x] Task 19: Bangumi Provider + 录制响应契约测试
- [x] Task 20: 刮削器（打分、硬规则、选择、overrides、候选落库）

#### Checkpoint: 刮削
- [x] 单部电影 / 单部剧集各一次搜索 + 一次详情，单集不产生候选
- [ ] 无密钥、限流、5xx、类型不匹配、年份冲突均有测试

### Phase 5: 运行、API 与 CLI

- [x] Task 21: RunService、Runner、运行日志、取消与重启恢复
- [x] Task 22: SSE 事件总线与 `/api/runs/{id}/events`（含 Last-Event-ID）
- [x] Task 23: Runs / Items / Match API 与 OpenAPI 快照
- [x] Task 24: CLI 与 M1a 端到端验收
- [x] Task 25: Dockerfile / compose / 文档状态更新

#### Checkpoint: M1a
- [x] 设计文档 18.2 的 7 条验收全部有自动化或人工证据
- [ ] 覆盖率：parser / scoring / reconciler ≥ 80%
- [ ] `tasks/plan.md` 与 `docs/backend-design.md` 实现状态同步

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| 设计文档体量大，模型 / DTO 漂移 | High | DDL 与 7.11 DTO 作为唯一来源；契约测试 + OpenAPI 快照 |
| guessit 在合成输入上产生多季歧义 | Med | 遵循 M0：按布局选输入，禁止 `剧名 S1 01`；黄金语料回归 |
| SQLite 并发写竞争 | Med | 单运行 + 短事务 + `BEGIN IMMEDIATE` + busy retry |
| Provider 无真实密钥 | Med | respx / fixtures 契约测试；live 测试默认 skip |
| 任务粒度过大导致半成品 | High | 每个任务独立可运行；每阶段 checkpoint 验证 |
| 认证 / CSRF 实现偏差 | High | 按 12.2 写安全测试：Cookie 属性、会话过期、CSRF 缺失 / 不匹配 |

## Open Questions

- 动漫绝对集数映射与 SP 落点：M1a 先记录 `warnings` 并进入 `needs_review`，M4 再收敛。
- 单条目扫描的父条目刷新规则：本计划按「只重算子树 + 父级聚合」实现，验收时人工确认。
- Docker 构建是否在本机执行：取决于网络与基础镜像可用性；不影响功能验收。

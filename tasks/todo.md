# MediaSpider Backend P0 + M1a — Task List

> 计划详情见 `tasks/plan.md`。完成任务后勾选，并在验证命令通过后再标记。

## Phase 1: P0 骨架

- [x] Task 1: 后端工程初始化与工具链
  - Acceptance: `backend/` 可 `uv sync`；`import app` 成功；ruff / mypy 可运行
  - Verify: `cd backend && uv sync --dev && uv run ruff check . && uv run mypy app`
  - Deps: None
- [x] Task 2: 配置与错误码体系
  - Acceptance: 环境变量覆盖默认值；错误码与异常层次符合 13.1 / 13.2
  - Verify: `uv run pytest tests/unit/test_config.py tests/unit/test_errors.py`
  - Deps: 1
- [x] Task 3: 结构化日志、前缀 ULID、逻辑路径
  - Acceptance: JSON 日志脱敏；ID 前缀正确且单调；路径规范化拒绝 `..` / NUL / 越界
  - Verify: `uv run pytest tests/unit/test_ids.py tests/unit/test_paths.py tests/unit/test_logging.py`
  - Deps: 1
- [x] Task 4: 密钥原语（Argon2 / Fernet / session / CSRF）
  - Acceptance: 密码哈希可验证；Fernet 往返；session token 只存 SHA-256
  - Verify: `uv run pytest tests/unit/test_crypto.py`
  - Deps: 1, 2
- [x] Task 5: 数据库模型与会话
  - Acceptance: 6.4 全部表 / 索引 / 约束映射；async session 可用
  - Verify: `uv run pytest tests/unit/test_models.py`
  - Deps: 2, 3, 4
- [x] Task 6: Alembic 初始迁移与迁移测试
  - Acceptance: 空库 `upgrade head` 成功；表清单与 DDL 一致
  - Verify: `uv run pytest tests/integration/test_migrations.py`
  - Deps: 5
- [x] Task 7: FastAPI 应用工厂、健康检查、统一错误响应
  - Acceptance: `/api/health` 无鉴权；所有错误返回 `ApiErrorDTO`
  - Verify: `uv run pytest tests/api/test_health.py tests/api/test_errors.py`
  - Deps: 5, 6
- [x] Task 8: 认证与会话 API
  - Acceptance: setup / login / logout / me / CSRF 全流程；Cookie 属性符合 12.2
  - Verify: `uv run pytest tests/api/test_auth.py`
  - Deps: 7

### Checkpoint: P0
- [x] `uv run ruff check . && uv run mypy app && uv run pytest`
- [x] `uv run uvicorn app.main:app` 启动后健康检查通过
- [x] 人工复核 P0 验收并记录（93 tests；/api/health ok, needs_setup=true）

## Phase 2: 领域与解析

- [x] Task 9: 领域枚举、值对象、指纹与打分纯函数
  - Verify: `uv run pytest tests/unit/test_domain.py tests/unit/test_scoring.py`
  - Deps: 5
- [x] Task 10: 解析器核心 + 黄金语料
  - Acceptance: 电影 / 平铺剧集 / 季结构按 M0 策略 100% 命中代表语料
  - Verify: `uv run pytest tests/golden/test_filenames.py tests/unit/test_parser_core.py`
  - Deps: 9
- [x] Task 11: 动漫发布组、标签、多集与 SP
  - Acceptance: 发布组目录不污染标题；`[01-26]` 不变成集数；第一个括号组为 release_group
  - Verify: `uv run pytest tests/golden/test_filenames_anime.py tests/unit/test_parser_anime.py`
  - Deps: 10

### Checkpoint: 解析
- [x] 四类语料回归全绿（电影 4 / 平铺 3 / 季结构 4 / 动漫 6）

## Phase 3: 端点、扫描与条目

- [x] Task 12: MediaEndpoint 协议与本地适配器
  - Verify: `uv run pytest tests/integration/test_local_adapter.py`
  - Deps: 3, 9
- [x] Task 13: 端点 / 媒体库服务与 CRUD API
  - Acceptance: 凭据加密且只返回掩码；被引用端点删除 409
  - Verify: `uv run pytest tests/api/test_endpoints.py tests/api/test_libraries.py`
  - Deps: 8, 12
- [x] Task 14: 扫描器
  - Verify: `uv run pytest tests/integration/test_scanner.py`
  - Deps: 12
- [x] Task 15: 对账器
  - Acceptance: 新增 / 修改 / 删除 / 外部重命名合并 / 列举失败不误标
  - Verify: `uv run pytest tests/integration/test_reconciler.py`
  - Deps: 14
- [x] Task 16: ScanService 与条目聚合持久化
  - Verify: `uv run pytest tests/integration/test_scan_service.py`
  - Deps: 13, 15

### Checkpoint: 扫描
- [x] 增量 / 全量 / 单条目 / missing 集成测试全绿（11 个 ScanService 集成测试）

## Phase 4: Provider 与刮削

- [x] Task 17: Provider 协议、DB 缓存、限流与熔断
  - Verify: `uv run pytest tests/unit/test_provider_cache.py tests/unit/test_rate_limit.py`
  - Deps: 5, 9
- [x] Task 18: TMDB Provider
  - Verify: `uv run pytest tests/contracts/test_tmdb.py`
  - Deps: 17
- [x] Task 19: Bangumi Provider
  - Verify: `uv run pytest tests/contracts/test_bangumi.py`
  - Deps: 17
- [x] Task 20: 刮削器
  - Acceptance: 每单元一次搜索 + 一次详情；单集无候选；低分进 needs_review；无密钥明确降级
  - Verify: `uv run pytest tests/integration/test_scraper.py tests/unit/test_scoring.py`
  - Deps: 18, 19

### Checkpoint: 刮削
- [x] 电影 / 剧集刮削契约测试全绿（TMDB 10 / Bangumi 7 / Scraper 9）

## Phase 5: 运行、API 与 CLI

- [x] Task 21: RunService / Runner / 日志 / 取消 / 恢复
  - Verify: `uv run pytest tests/integration/test_runner.py`
  - Deps: 16, 20
- [x] Task 22: SSE 事件总线与端点
  - Verify: `uv run pytest tests/api/test_sse.py`
  - Deps: 21
- [x] Task 23: Runs / Items / Match API 与 OpenAPI 快照
  - Verify: `uv run pytest tests/api/test_runs.py tests/api/test_items.py tests/contracts/test_openapi_snapshot.py`
  - Deps: 16, 20, 21, 22
- [x] Task 24: CLI 与 M1a 端到端验收
  - Acceptance: `mediaspider run --library ... --scan-mode incremental|full` 可运行
  - Verify: `uv run pytest tests/integration/test_m1a_acceptance.py`
  - Deps: 21, 23
- [x] Task 25: Dockerfile / compose / 文档状态更新
  - Verify: `uv run pytest`；README / 计划状态同步
  - Deps: 24

### Checkpoint: M1a
- [x] 设计文档 18.2 七条验收有自动化或人工证据
- [x] parser 85% / scoring 95% / reconciler 85%（≥80%）
- [x] 全量验证：ruff 通过、mypy 55 文件通过、pytest 272 passed；Docker 镜像构建成功，容器 healthy，主进程 UID 10001

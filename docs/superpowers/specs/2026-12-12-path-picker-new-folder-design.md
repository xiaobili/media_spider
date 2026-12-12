# 路径选择器：主机路径新建文件夹

> 日期：2026-12-12
> 状态：已确认
> 关联：`frontend/src/components/PathPicker.vue`、`backend/app/api/host.py`、`backend/app/services/path_browse_service.py`
> 决策：只支持主机路径来源；新增直连 mkdir 接口，不走变更单

---

## 1. 意图与目标

新建本地端点时，挂载点目录可能还不存在。用户需要在「本地挂载路径」选择器里就地创建一个目录，再直接选中它，不必切到终端手动 `mkdir`。

成功标准：

1. 在主机路径选择器中，可以在当前浏览的目录下创建一个单层目录。
2. 创建成功后直接进入新目录，点「选择当前目录」即可把它作为挂载点。
3. 目录已存在视为成功（幂等）；同名文件、父目录不存在、非法名字给出可读的中文错误。
4. 端点 / 草稿端点来源的选择器行为不变。

### 非目标

- 不为已保存端点、草稿端点（local / OpenList）增加建目录能力。
- 不支持一次创建多级路径；深层目录逐级创建。
- 不做目录重命名、删除。
- 不引入主机路径访问白名单。沿用现状：登录用户可浏览、也可在服务器进程有写权限的位置建目录。

## 2. 现状与约束

- `PathPicker.vue` 支持三种来源：`endpoint`（已保存端点）、`draft`（未保存端点）、`host`（主机绝对路径）。本地端点的「地址 / 根目录」用的正是 `host`。
- 主机浏览 `GET /api/host/browse` 只要求登录；服务层要求绝对路径并 `resolve()`，没有允许根目录白名单。
- adapter 已有 `mkdir`（本地与 OpenList），但没有 HTTP 路由暴露。
- 写操作统一走 CSRF 依赖；前端 `apiRequest` 会自动附加 `X-CSRF-Token`。
- OpenAPI 快照测试会拦截接口漂移；新增路由后需更新 `backend/tests/contracts/openapi.json` 并运行 `make gen-api`。
- 前端 Vue 3 + daisyUI；`Icon.vue` 已有 `folder`、`plus`，无需新增图标。

## 3. 方案

**A. 只给主机路径加（采用）**：新增 `POST /api/host/mkdir`，`PathPicker` 仅在 `host` 来源显示「新建文件夹」。

**B. 三种来源都支持**：按 `browsePath` 的对称结构加 `createDirectory(source, path)`，同时新增端点与草稿端点两个 mkdir 接口。

选 A 的理由：当前需求只发生在本地挂载点场景，A 的接口面最小；B 多两个接口、草稿 OpenList 还要透传凭据，当前用不到。前端按可扩展的形状实现（`pathPicker.ts` 中独立函数、组件用 `canCreateFolder` 控制入口），以后需要时接 B。

不采用变更单的 `mkdir` 操作：变更单绑定媒体库与规划/应用流程，而挂载点目录属于端点创建阶段，还没有媒体库，语义不符。

## 4. 设计

### 后端

- `backend/app/api/schemas.py`：新增
  - `HostMkdirDTO { path: str }`（`extra="forbid"`, `min_length=1`）
  - `HostMkdirResultDTO { path: str }`
- `backend/app/api/host.py`：新增 `POST /api/host/mkdir`，`Depends(require_csrf)`，返回 `HostMkdirResultDTO`。
- `backend/app/services/path_browse_service.py`：新增 `mkdir_host(path)`，用 `asyncio.to_thread` 执行：
  1. 要求绝对路径，否则 422 `VALIDATION_ERROR`。
  2. `target = Path(path).resolve()`（非严格解析，允许目标尚不存在）。
  3. 父目录必须存在且是目录，否则 422 `父目录不存在：...`。
  4. `target.mkdir(exist_ok=True)`：目录已存在直接成功；同名文件存在时映射为 422 `同名文件已存在`；权限等 `OSError` 映射为 422 并带原因。
  5. 返回解析后的真实路径字符串（避免符号链接导致的路径不一致）。
- 测试：`backend/tests/api/test_path_browse.py` 增补主机建目录用例——成功创建、已存在幂等、父目录缺失、相对路径、同名文件、未登录 401、无 CSRF 403。

### 前端

- `frontend/src/lib/pathPicker.ts`：新增 `createHostDirectory(path): Promise<HostMkdirResultDTO>`，调用 `POST /api/host/mkdir`。
- `frontend/src/components/PathPicker.vue`：
  - `canCreateFolder = source?.kind === 'host' && !disabled`。
  - 路径栏右侧显示「新建文件夹」按钮（`plus` 图标）。
  - 点击后在目录列表上方展开一行输入：`新文件夹名称 [input] [创建] [取消]`，输入框自动聚焦；Enter 提交，Esc 取消。
  - 客户端校验：去首尾空白后非空、单层名字（不含 `/`、`\`、NUL），且不能是 `.` 或 `..`；不通过就地提示，不发请求。
  - 提交时拼出 `current === '/' ? '/' + name : current + '/' + name`，调用 `createHostDirectory`；成功后退出输入态并 `load(返回路径, 1)` 进入新目录。
  - 进入其他目录、翻页或关闭弹窗时取消输入态；创建期间禁用重复提交。
  - 后端错误显示在输入行下方（`role="alert"`）。
- 测试：`frontend/src/components/PathPicker.test.ts` 增补——host 来源显示入口、endpoint 来源不显示；创建流程先 POST 再浏览新目录；名字含 `/` 时不发请求并提示。

## 5. 验证

1. `make test-backend`（含 OpenAPI 快照；先更新 `openapi.json`）。
2. `make gen-api` 后确认 `frontend/src/api/schema.d.ts` 出现新 DTO，`api/types.ts` 增加类型别名。
3. `make test-frontend`。
4. `make lint`（ruff、mypy、vue-tsc）。
5. 浏览器冒烟：新建本地端点 → 挂载路径选择器进入某个可写目录 → 新建文件夹 → 自动进入 → 「选择当前目录」回填。

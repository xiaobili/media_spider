# 路径选择器：主机路径新建文件夹 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 `PathPicker` 在主机路径来源下可以在当前目录创建单层文件夹，并自动进入，用于新建本地端点时不存在的挂载点。

**Architecture:** 后端新增一个直连的 `POST /api/host/mkdir`（登录 + CSRF，绝对路径、父目录必须存在、幂等）；前端在 `pathPicker.ts` 增加调用函数，在 `PathPicker.vue` 的 host 来源下显示内联「新建文件夹」输入行，创建成功后重新浏览并进入新目录。

**Tech Stack:** FastAPI + pytest（后端）、Vue 3 `<script setup lang="ts">` + daisyUI + Vitest（前端）、OpenAPI 快照 + `openapi-typescript`（类型）。

**Spec:** `docs/superpowers/specs/2026-12-12-path-picker-new-folder-design.md`

## Global Constraints

- 仅支持 `source.kind === 'host'`；端点 / 草稿端点来源的 UI 与行为不变。
- 接口：`POST /api/host/mkdir`，body `{"path": "<绝对路径>"}`，返回 `{"path": "<resolve 后的绝对路径>"}`。
- 认证：`Depends(require_csrf)`（未登录 401，缺 CSRF 403 `CSRF_INVALID`）。
- 错误统一 `AppError(code=ErrorCode.VALIDATION_ERROR)`（HTTP 422）；后端文案：`路径必须是绝对路径`、`父目录不存在：{parent}`、`同名文件已存在：{target}`、`无法创建目录：{exc}`。
- 目录已存在视为成功；目标为 `/` 时直接返回 `/`。
- 前端名字校验：`trim()` 后非空、不能是 `.` / `..`、不能包含 `/`、`\`、NUL；违法时不发请求。提示文案：`请输入文件夹名称`、`名称不能是 . 或 ..`、`名称不能包含 /、\ 或空字符`。
- 前端创建失败兜底文案：`创建文件夹失败`。
- 不改主机浏览的权限模型，不引入允许根目录白名单。
- 新增路由后必须更新 `backend/tests/contracts/openapi.json`，再运行 `make gen-api`。
- 仓库当前在 `master`；提交前先建分支 `feat/path-picker-new-folder`。

## Review Focus

- 名字含 `/`（或 `\`、NUL）：界面应就地拒绝且不调用接口，避免意外创建多级目录。
- 目标名已被同名文件占用：应返回可读的 422，且绝不覆盖文件。
- 父目录不存在或不是目录：应 422 并提示，而不是 500。
- 父路径含符号链接：返回值必须 `resolve()` 后的真实路径，保证随后浏览能进入。
- 目标就是根目录 `/`：应幂等成功，不能崩溃。

---

### Task 1: 后端主机目录创建接口

**Files:**
- Create: `backend/tests/api/test_host_mkdir.py`
- Modify: `backend/app/api/schemas.py:160-182`
- Modify: `backend/app/api/host.py`
- Modify: `backend/app/services/path_browse_service.py:215-216`
- Modify: `backend/tests/contracts/openapi.json`

**Interfaces:**
- Produces:
  - `HostMkdirDTO { path: str }`（`extra="forbid"`、`min_length=1`）
  - `HostMkdirResultDTO { path: str }`
  - `path_browse_service.mkdir_host(path: str) -> str`（async；返回 resolve 后的绝对路径）
  - `POST /api/host/mkdir` → `HostMkdirResultDTO`

- [ ] **Step 1: 建分支**

```bash
git switch -c feat/path-picker-new-folder
```

- [ ] **Step 2: 写失败的 API 测试**

新建 `backend/tests/api/test_host_mkdir.py`：

```python
from pathlib import Path

from app.core.config import Settings
from fastapi.testclient import TestClient


def test_mkdir_host_creates_directory(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    target = media_root / "新建文件夹"

    response = client.post(
        "/api/host/mkdir", json={"path": str(target)}, headers=auth_headers
    )

    assert response.status_code == 200, response.text
    assert Path(response.json()["path"]) == target.resolve()
    assert target.is_dir()


def test_mkdir_host_is_idempotent(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    target = media_root / "Existing"
    target.mkdir()

    response = client.post(
        "/api/host/mkdir", json={"path": str(target)}, headers=auth_headers
    )

    assert response.status_code == 200, response.text
    assert Path(response.json()["path"]) == target.resolve()


def test_mkdir_host_allows_root_as_noop(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.post(
        "/api/host/mkdir", json={"path": "/"}, headers=auth_headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["path"] == "/"


def test_mkdir_host_requires_existing_parent(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    response = client.post(
        "/api/host/mkdir",
        json={"path": str(media_root / "missing" / "child")},
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_mkdir_host_rejects_existing_file(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    (media_root / "note.txt").write_bytes(b"x")

    response = client.post(
        "/api/host/mkdir",
        json={"path": str(media_root / "note.txt")},
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_mkdir_host_rejects_relative_path(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.post(
        "/api/host/mkdir", json={"path": "relative/path"}, headers=auth_headers
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_mkdir_host_returns_resolved_path_for_symlinked_parent(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    real = media_root / "real"
    real.mkdir()
    link = media_root / "link"
    link.symlink_to(real, target_is_directory=True)

    response = client.post(
        "/api/host/mkdir", json={"path": str(link / "child")}, headers=auth_headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["path"] == str((real / "child").resolve())
    assert (real / "child").is_dir()


def test_mkdir_host_requires_csrf(
    client: TestClient, media_root: Path
) -> None:
    response = client.post(
        "/api/host/mkdir", json={"path": str(media_root / "child")}
    )

    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"


def test_mkdir_host_requires_session(settings: Settings) -> None:
    from app.main import create_app

    app = create_app(settings)
    with TestClient(app) as anonymous:
        response = anonymous.post("/api/host/mkdir", json={"path": "/tmp/x"})

    assert response.status_code == 401
```

- [ ] **Step 3: 跑测试确认失败**

Run: `cd backend && uv run pytest tests/api/test_host_mkdir.py -v`

Expected: FAIL，全部 404（路由不存在）。

- [ ] **Step 4: 添加 DTO**

在 `backend/app/api/schemas.py` 的 `PathBrowseDTO` 之后加入：

```python
class HostMkdirDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)


class HostMkdirResultDTO(BaseModel):
    path: str
```

- [ ] **Step 5: 添加服务函数**

在 `backend/app/services/path_browse_service.py` 末尾、`browse_host` 之后加入：

```python
def _mkdir_host_sync(path: str) -> str:
    candidate = Path(path)
    if not candidate.is_absolute():
        raise AppError("路径必须是绝对路径", code=ErrorCode.VALIDATION_ERROR)
    target = candidate.resolve()
    if target.parent == target:
        return str(target)
    if not target.parent.is_dir():
        raise AppError(
            f"父目录不存在：{target.parent}", code=ErrorCode.VALIDATION_ERROR
        )
    try:
        target.mkdir(exist_ok=True)
    except FileExistsError as exc:
        raise AppError(
            f"同名文件已存在：{target}", code=ErrorCode.VALIDATION_ERROR
        ) from exc
    except OSError as exc:
        raise AppError(
            f"无法创建目录：{exc}", code=ErrorCode.VALIDATION_ERROR
        ) from exc
    return str(target)


async def mkdir_host(path: str) -> str:
    return await asyncio.to_thread(_mkdir_host_sync, path)
```

- [ ] **Step 6: 添加路由**

修改 `backend/app/api/host.py`：导入 `require_csrf`、`HostMkdirDTO`、`HostMkdirResultDTO`，在浏览路由之后加入：

```python
@router.post("/mkdir", response_model=HostMkdirResultDTO)
async def mkdir_host_directory(
    payload: HostMkdirDTO,
    context: AuthContext = Depends(require_csrf),
) -> HostMkdirResultDTO:
    """Create one directory on the server host for local mount points."""
    path = await path_browse_service.mkdir_host(payload.path)
    return HostMkdirResultDTO(path=path)
```

- [ ] **Step 7: 跑新测试确认通过**

Run: `cd backend && uv run pytest tests/api/test_host_mkdir.py -v`

Expected: PASS（9 passed）。

- [ ] **Step 8: 重新生成 OpenAPI 快照**

```bash
cd backend && uv run python - <<'PY'
import json
import tempfile
from pathlib import Path

from app.core.config import Settings
from app.main import create_app

app = create_app(
    Settings(
        data_dir=Path(tempfile.mkdtemp()),
        secret_key="snapshot-secret",
        log_level="ERROR",
    )
)
current = json.loads(json.dumps(app.openapi(), ensure_ascii=False, sort_keys=True))
Path("tests/contracts/openapi.json").write_text(
    json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
)
PY
```

- [ ] **Step 9: 跑后端全量测试与 lint**

Run: `cd backend && uv run pytest && uv run ruff check . && uv run mypy app`

Expected: 全部通过（含 OpenAPI 快照测试）。

- [ ] **Step 10: 提交**

```bash
git add backend/app/api/schemas.py backend/app/api/host.py \
  backend/app/services/path_browse_service.py \
  backend/tests/api/test_host_mkdir.py backend/tests/contracts/openapi.json
git commit -m "feat(api): 新增主机目录创建接口"
```

---

### Task 2: 前端 API helper 与类型

**Files:**
- Modify: `frontend/src/api/types.ts:13-14`
- Modify: `frontend/src/lib/pathPicker.ts`
- Modify: `frontend/src/lib/pathPicker.test.ts`

**Interfaces:**
- Consumes: Task 1 的 `POST /api/host/mkdir` 与 `HostMkdirResultDTO`。
- Produces:
  - `frontend/src/api/types.ts`：`export type HostMkdirResultDTO = Schemas['HostMkdirResultDTO']`
  - `frontend/src/lib/pathPicker.ts`：`export function createHostDirectory(path: string): Promise<HostMkdirResultDTO>`

- [ ] **Step 1: 用 Task 1 的快照重新生成前端类型**

Run: `make gen-api`

Expected: `frontend/src/api/schema.d.ts` 出现 `HostMkdirDTO` / `HostMkdirResultDTO`。

- [ ] **Step 2: 添加类型别名**

在 `frontend/src/api/types.ts` 的 `PathBrowseDTO` 行后加入：

```ts
export type HostMkdirResultDTO = Schemas['HostMkdirResultDTO']
```

- [ ] **Step 3: 写失败的 helper 测试**

在 `frontend/src/lib/pathPicker.test.ts` 顶部导入改为：

```ts
import { browsePath, createHostDirectory } from './pathPicker'
```

文件末尾加入：

```ts
describe('createHostDirectory', () => {
  beforeEach(() => {
    apiRequestMock.mockReset()
    apiRequestMock.mockResolvedValue({ path: '/mnt/media' })
  })

  it('posts the absolute path to the host mkdir endpoint', async () => {
    const result = await createHostDirectory('/mnt/media')

    expect(apiRequestMock).toHaveBeenCalledWith('/api/host/mkdir', {
      method: 'POST',
      body: { path: '/mnt/media' },
    })
    expect(result).toEqual({ path: '/mnt/media' })
  })
})
```

- [ ] **Step 4: 跑测试确认失败**

Run: `cd frontend && npm run test:run -- src/lib/pathPicker.test.ts`

Expected: FAIL，`createHostDirectory is not a function`。

- [ ] **Step 5: 实现 helper**

在 `frontend/src/lib/pathPicker.ts` 末尾加入（并导入 `HostMkdirResultDTO`）：

```ts
export function createHostDirectory(path: string): Promise<HostMkdirResultDTO> {
  return apiRequest<HostMkdirResultDTO>('/api/host/mkdir', {
    method: 'POST',
    body: { path },
  })
}
```

- [ ] **Step 6: 跑测试确认通过**

Run: `cd frontend && npm run test:run -- src/lib/pathPicker.test.ts`

Expected: PASS。

- [ ] **Step 7: 提交**

```bash
git add frontend/src/api/types.ts frontend/src/api/schema.d.ts \
  frontend/src/lib/pathPicker.ts frontend/src/lib/pathPicker.test.ts
git commit -m "feat(web): 添加主机目录创建 API helper"
```

---

### Task 3: PathPicker 新建文件夹 UI

**Files:**
- Modify: `frontend/src/components/PathPicker.vue`
- Modify: `frontend/src/components/PathPicker.test.ts`

**Interfaces:**
- Consumes: `createHostDirectory(path: string): Promise<HostMkdirResultDTO>`。
- Produces: host 来源下可选择当前目录并内联创建单层文件夹；创建后进入新目录。

- [ ] **Step 1: 写失败的组件测试**

在 `frontend/src/components/PathPicker.test.ts` 的 `mountPicker` 后加入：

```ts
function mountHostPicker(modelValue = '/mnt') {
  return mount(PathPicker, {
    props: {
      modelValue,
      source: { kind: 'host' } as const,
      ariaLabel: '本地挂载路径',
    },
    global: { stubs: { Teleport: true } },
  })
}
```

在 `describe` 末尾加入：

```ts
it('offers folder creation only for host paths', async () => {
  apiRequestMock.mockResolvedValueOnce(page('/Movies', []))

  const endpoint = mountPicker()
  await endpoint.get('button[aria-label="媒体库根路径"]').trigger('click')
  await flushPromises()
  expect(endpoint.text()).not.toContain('新建文件夹')

  apiRequestMock.mockResolvedValueOnce(page('/mnt', []))
  const host = mountHostPicker()
  await host.get('button[aria-label="本地挂载路径"]').trigger('click')
  await flushPromises()
  expect(host.text()).toContain('新建文件夹')
})

it('creates a folder and enters it', async () => {
  apiRequestMock
    .mockResolvedValueOnce(page('/mnt', [{ name: 'Movies', path: '/mnt/Movies' }]))
    .mockResolvedValueOnce({ path: '/mnt/media' })
    .mockResolvedValueOnce(page('/mnt/media', []))

  const wrapper = mountHostPicker()
  await wrapper.get('button[aria-label="本地挂载路径"]').trigger('click')
  await flushPromises()

  await wrapper
    .findAll('button')
    .find((item) => item.text().includes('新建文件夹'))!
    .trigger('click')
  await wrapper.get('input[aria-label="新文件夹名称"]').setValue('media')
  await wrapper.get('form').trigger('submit')
  await flushPromises()

  expect(apiRequestMock).toHaveBeenCalledWith('/api/host/mkdir', {
    method: 'POST',
    body: { path: '/mnt/media' },
  })
  expect(apiRequestMock).toHaveBeenLastCalledWith('/api/host/browse', {
    query: { path: '/mnt/media', page: 1, page_size: 200 },
  })
  expect(wrapper.text()).toContain('/mnt/media')
})

it('rejects names with a path separator without calling the API', async () => {
  apiRequestMock.mockResolvedValueOnce(page('/mnt', []))

  const wrapper = mountHostPicker()
  await wrapper.get('button[aria-label="本地挂载路径"]').trigger('click')
  await flushPromises()

  await wrapper
    .findAll('button')
    .find((item) => item.text().includes('新建文件夹'))!
    .trigger('click')
  await wrapper.get('input[aria-label="新文件夹名称"]').setValue('bad/name')
  await wrapper.get('form').trigger('submit')
  await flushPromises()

  expect(apiRequestMock).toHaveBeenCalledTimes(1)
  expect(wrapper.text()).toContain('名称不能包含')
})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd frontend && npm run test:run -- src/components/PathPicker.test.ts`

Expected: FAIL（找不到「新建文件夹」按钮）。

- [ ] **Step 3: 实现状态与行为**

修改 `frontend/src/components/PathPicker.vue`：

1. `import { computed, nextTick, shallowRef, watch } from 'vue'`；从 `@/lib/pathPicker` 增加导入 `createHostDirectory`。
2. 状态：
   ```ts
   const creatingFolder = shallowRef(false)
   const creatingBusy = shallowRef(false)
   const newFolderName = shallowRef('')
   const createError = shallowRef<string | null>(null)
   const nameInput = shallowRef<HTMLInputElement | null>(null)
   const canCreateFolder = computed(
     () => !props.disabled && props.source?.kind === 'host',
   )
   ```
3. 函数：
   ```ts
   function startCreate(): void {
     if (!canCreateFolder.value) return
     creatingFolder.value = true
     creatingBusy.value = false
     newFolderName.value = ''
     createError.value = null
     void nextTick(() => nameInput.value?.focus())
   }

   function cancelCreate(): void {
     creatingFolder.value = false
     creatingBusy.value = false
     newFolderName.value = ''
     createError.value = null
   }

   function validateFolderName(name: string): string | null {
     if (!name) return '请输入文件夹名称'
     if (name === '.' || name === '..') return '名称不能是 . 或 ..'
     if (name.includes('/') || name.includes('\\') || name.includes('\x00')) {
       return '名称不能包含 /、\\ 或空字符'
     }
     return null
   }

   async function submitCreate(): Promise<void> {
     if (creatingBusy.value) return
     const name = newFolderName.value.trim()
     const message = validateFolderName(name)
     if (message) {
       createError.value = message
       return
     }
     const target = current.value === '/' ? `/${name}` : `${current.value}/${name}`
     creatingBusy.value = true
     createError.value = null
     try {
       const created = await createHostDirectory(target)
       creatingFolder.value = false
       newFolderName.value = ''
       await load(created.path, 1)
     } catch (cause) {
       createError.value =
         cause instanceof Error ? cause.message : '创建文件夹失败'
     } finally {
       creatingBusy.value = false
     }
   }
   ```
4. 在 `enter`、`up`、`goToPage`、`openPicker`、`close` 的开头调用 `cancelCreate()`；`watch(sourceKey, ...)` 回调里也先 `cancelCreate()`。

- [ ] **Step 4: 实现模板**

1. 路径栏 `<span>` 之后加入按钮：
   ```html
   <button
     v-if="canCreateFolder"
     class="btn btn-ghost btn-sm shrink-0"
     type="button"
     :disabled="loading || creatingFolder"
     @click="startCreate"
   >
     <Icon name="plus" :size="14" />
     新建文件夹
   </button>
   ```
2. 路径栏 `<div>` 与目录列表 `<div>` 之间加入：
   ```html
   <form
     v-if="creatingFolder"
     class="flex flex-wrap items-center gap-2 px-5 pb-3"
     @submit.prevent="submitCreate"
   >
     <input
       ref="nameInput"
       v-model="newFolderName"
       class="input input-bordered input-sm min-w-0 flex-1"
       aria-label="新文件夹名称"
       placeholder="新文件夹名称"
       autocomplete="off"
       @keydown.esc.prevent="cancelCreate"
     />
     <button class="btn btn-primary btn-sm" type="submit" :disabled="creatingBusy">
       <span v-if="creatingBusy" class="loading loading-spinner loading-xs"></span>
       创建
     </button>
     <button
       class="btn btn-ghost btn-sm"
       type="button"
       :disabled="creatingBusy"
       @click="cancelCreate"
     >
       取消
     </button>
     <p v-if="createError" class="w-full text-xs text-error" role="alert">
       {{ createError }}
     </p>
   </form>
   ```

- [ ] **Step 5: 跑组件测试确认通过**

Run: `cd frontend && npm run test:run -- src/components/PathPicker.test.ts`

Expected: PASS（原有 3 个 + 新增 3 个）。

- [ ] **Step 6: 跑全量测试、类型检查与构建**

Run: `make test && make lint`

Expected: 后端 pytest、前端 Vitest、ruff、mypy、vue-tsc 全部通过。

- [ ] **Step 7: 浏览器冒烟**

启动 `make dev`，登录后打开「添加端点」→ 类型选 Local → 在「本地挂载路径」中进入一个可写目录 → 新建文件夹 → 确认自动进入新目录 → 点「选择当前目录」→ 输入框回填新路径。

- [ ] **Step 8: 提交**

```bash
git add frontend/src/components/PathPicker.vue frontend/src/components/PathPicker.test.ts
git commit -m "feat(web): 路径选择器支持新建文件夹"
```

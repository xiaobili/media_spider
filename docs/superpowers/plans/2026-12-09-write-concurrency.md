# 媒体库写并发数 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在媒体库配置中增加写并发数，并把 OpenList / 本地重命名等写操作从串行执行改为按该并发数在条目之间并发执行。

**Architecture:** 仅改设计与原型：`docs/backend-design.md` 定义 `libraries.write_concurrency`、执行语义与锁；`docs/design.md` 同步高层设计；`frontend-prototype.html` 的媒体库向导增加并发数字段。没有运行时代码与单元测试，验证用文本断言和浏览器冒烟。

**Tech Stack:** Markdown、单文件 HTML + 原生 JS。

**Spec:** 本次已确认设计（见「Background & Decisions」）；基线文档 `docs/design.md`、`docs/backend-design.md`。

## Global Constraints

- 字段名固定为 `write_concurrency`（数据库 / API），前端状态名固定为 `writeConcurrency`。
- 默认值 `4`，范围 `1–16`。
- 实际并发 = `min(write_concurrency, 端点并发上限)`；端点未声明时按现有默认 4。
- 同一条目内操作顺序不变；并发只发生在条目之间。
- 撤销：同一条目内逆序，条目之间并发，共用同一上限。
- 不修改全局单运行 `MAX_CONCURRENT_RUNS=1`、Provider 并发、SQLite 单写者约束。
- 不统一两份文档已有的“组内失败是否回滚”差异（`design.md` 说组内尽力回滚，`backend-design.md` 说不回滚）。

## Review Focus

- 并发写同一目录时目标冲突：依赖同条目内保序 + 预检 + 幂等；Task 2 的验证断言 8.6.1 顺序仍保留。
- 多库共用同一端点时总并发超限：文档必须写明按端点上限封顶；Task 1 的 A.6 与 Task 2 的 8.6.2 断言。
- 崩溃恢复时多个 `running` 操作：文档必须写明 CAS 与幂等恢复；Task 2 的 8.6.2 断言。
- 撤销并发时的逆序语义：文档必须写明“条目内逆序、条目间并发”；Task 2/3 的撤销断言。
- 原型输入非法值（0、17、空、非整数）：向导必须拦截；Task 4 的浏览器断言。

---

## Background & Decisions

当前两份设计把变更单应用写成全局串行：`docs/backend-design.md` 的关键决策表、5.4、8.6.2、11.2 `endpoint_locks`、测试计划、风险表与 BADR-007；`docs/design.md` 的 9.3、9.4、10.3。媒体库配置里没有任何写并发字段。

已确认的设计选择：

1. 并发范围：所有写操作（`mkdir` / `rename` / `move` / `upload` / `write_text`），撤销同样并发。
2. 配置位置：媒体库新增顶层字段 `write_concurrency`，不放进 `scan_options_json`。
3. 交付范围：`docs/backend-design.md`、`docs/design.md`、`frontend-prototype.html`。

执行语义：条目之间用 `asyncio.Semaphore` 限制并发；同一条目内严格按 8.6.1 顺序串行；每个操作独立短事务 + `pending → running` CAS；条目失败不阻塞其他条目；撤销按条目内逆序、条目间并发。

## File Structure

- Modify `docs/backend-design.md` — 数据模型、API 契约、执行语义、锁、测试计划、风险、BADR。
- Modify `docs/design.md` — 高层数据库字段、执行/撤销语义、API 描述、任务执行器。
- Modify `frontend-prototype.html` — 媒体库向导第 3 步字段、摘要、状态读写、校验。

---

### Task 1: 后端数据模型与 API 契约

**Files:**
- Modify: `docs/backend-design.md`（`libraries` DDL；7.4 媒体库请求 JSON；附录 A.6）

**Interfaces:**
- Produces: 数据库列 `libraries.write_concurrency INTEGER NOT NULL DEFAULT 4 CHECK (write_concurrency BETWEEN 1 AND 16)`；API 创建/更新字段 `write_concurrency`（整数，默认 4，范围 1–16）。

- [ ] **Step 1: 确认字段尚不存在**

Run: `cd /home/billy/Projects/media_spider && rg -n "write_concurrency" docs/backend-design.md`

Expected: 无输出（退出码 1）。

- [ ] **Step 2: 在 `libraries` DDL 增加列**

在 `review_threshold` 行之后、`scan_options_json` 行之前插入：

```sql
  write_concurrency      INTEGER NOT NULL DEFAULT 4 CHECK (write_concurrency BETWEEN 1 AND 16),
```

- [ ] **Step 3: 在 7.4 创建/更新请求 JSON 增加字段**

在 `"review_threshold": 60,` 之后插入：

```json
  "write_concurrency": 4,
```

在 7.4 的 `hash_mode` 说明段之后追加：

```markdown
`write_concurrency`：应用 / 撤销时媒体库内条目之间的写并发数，默认 `4`，范围 `1–16`；实际并发 = `min(write_concurrency, 端点并发上限)`，同一条目内操作仍保持顺序。
```

- [ ] **Step 4: 在附录 A.5 之后、附录 B 之前新增 A.6**

```markdown
### A.6 `write_concurrency`（媒体库）

整数，默认 `4`，范围 `1–16`。应用 / 撤销时条目之间的实际并发 = `min(write_concurrency, 端点并发上限)`；同一条目内的操作顺序不变。
```

- [ ] **Step 5: 验证字段与约束**

Run: `cd /home/billy/Projects/media_spider && rg -n "write_concurrency" docs/backend-design.md && rg -n "CHECK \(write_concurrency BETWEEN 1 AND 16\)" docs/backend-design.md`

Expected: 至少有 DDL、7.4 JSON、7.4 说明、A.6 四处命中；DDL 行命中 `CHECK (write_concurrency BETWEEN 1 AND 16)`。

- [ ] **Step 6: 提交**

```bash
cd /home/billy/Projects/media_spider
git add docs/backend-design.md
git commit -m "docs(backend): add per-library write concurrency field

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 2: 后端执行语义与并发锁

**Files:**
- Modify: `docs/backend-design.md`（关键决策表、2.1、5.4、8.6.1、8.6.2、8.6.5、9.3、11.2、测试计划、风险表、BADR）

**Interfaces:**
- Consumes: Task 1 的 `write_concurrency` 字段。
- Produces: 应用/撤销按条目并发、条目内保序的完整文字契约；锁描述改为 `library_write_semaphores`。

- [ ] **Step 1: 改关键决策表**

把：

```markdown
| 读取与写入 | 识别只读；应用通过 `change_ops` 串行写 |
```

改为：

```markdown
| 读取与写入 | 识别只读；应用按媒体库 `write_concurrency` 并发写，同一条目内保序 |
```

- [ ] **Step 2: 补 2.1 任务域描述**

把：

```markdown
2. **任务域**：一个 asyncio worker 顺序消费 `runs`；同一媒体库的运行与应用互斥。
```

改为：

```markdown
2. **任务域**：一个 asyncio worker 顺序消费 `runs`；同一媒体库的运行与应用互斥。应用阶段按 `write_concurrency` 在条目之间并发，条目内保持顺序。
```

- [ ] **Step 3: 改 5.4 操作状态机说明**

把：

```markdown
- 应用按操作逐个提交；每个 `applied` 操作立即写入 `inverse_json` 与 `applied_at`。
```

改为：

```markdown
- 应用按条目并发调度，同一条目内的操作仍按 8.6.1 顺序执行；每个操作独立提交，`applied` 后立即写入 `inverse_json` 与 `applied_at`。同一变更单允许多个 `running` 操作并存（受 `write_concurrency` 限制）。
```

把：

```markdown
- 撤销按逆序执行；只处理仍处于已知状态的操作。
```

改为：

```markdown
- 撤销在同一条目内按逆序执行，条目之间按同一 `write_concurrency` 并发；只处理仍处于已知状态的操作。
```

- [ ] **Step 4: 补 8.6.1 并发说明**

在 8.6.1 的 6 步列表之后追加：

```markdown
条目之间按 `write_concurrency` 并发；同一条目内严格按上述顺序执行。
```

- [ ] **Step 5: 改 8.6.2 事务与幂等**

把：

```markdown
- 每个操作独立短事务：`running` → 执行 I/O → `applied` + `inverse_json` + `applied_at`。
```

改为：

```markdown
- 每个操作独立短事务：`pending` → `running`（CAS）→ 执行 I/O → `applied` + `inverse_json` + `applied_at`；并发执行时 CAS 防止重复执行。
- 并发上限：实际并发 = `min(library.write_concurrency, 端点并发上限)`；媒体库设置超过端点上限时按端点上限截断并记录警告。
```

- [ ] **Step 6: 改 8.6.5 撤销顺序**

把：

```markdown
- 逆序执行。
```

改为：

```markdown
- 同一条目内逆序执行；条目之间按 `write_concurrency` 并发。
```

- [ ] **Step 7: 明确端点上限是写并发封顶值**

在 9.3 OpenList 的：

```markdown
  - 每个端点独立并发上限（默认 4）。
```

之后追加一行（保持列表层级）：

```markdown
  - 该上限同时作为媒体库 `write_concurrency` 的实际封顶值；`write_concurrency` 超过时按此值截断。
```

- [ ] **Step 8: 改 11.2 锁**

把：

```markdown
- `endpoint_locks`：同一端点的写操作低并发；OpenList 默认串行。
- Provider 信号量独立于端点锁。
```

改为：

```markdown
- `library_write_semaphores: dict[library_id, asyncio.Semaphore]`：应用 / 撤销时在条目之间限制并发，容量 = `min(library.write_concurrency, endpoint.concurrency_limit)`，默认 4。
- 端点读请求仍受各自并发上限约束；写操作不再使用“OpenList 默认串行”的端点锁。
- Provider 信号量独立于端点锁与写并发。
```

- [ ] **Step 9: 改测试计划中的应用/撤销断言**

把：

```markdown
- 顺序执行、按操作提交、逆序撤销。
```

改为：

```markdown
- 条目之间按 `write_concurrency` 并发、同一条目内保序、按操作提交、条目内逆序撤销。
```

- [ ] **Step 10: 改风险表“应用”行**

把：

```markdown
| 应用 | 端点写操作低并发；每操作提交 |
```

改为：

```markdown
| 应用 | 按媒体库 `write_concurrency` 并发；每操作独立事务；端点上限封顶 |
```

- [ ] **Step 11: 更新 BADR-007 并新增 BADR-013**

把：

```markdown
| BADR-007 | MVP 全局单运行 | 避免 SQLite 写竞争与 OpenList 并发写风险；后续按库串行 |
```

改为：

```markdown
| BADR-007 | MVP 全局单运行 | 识别运行仍全局单运行；写操作由媒体库 `write_concurrency` 限流，避免 SQLite 与端点过载 |
```

在 BADR-012 之后追加：

```markdown
| BADR-013 | 写并发由媒体库 `write_concurrency` 控制 | 取代全局串行写；同一条目保序，实际并发受端点上限封顶 |
```

- [ ] **Step 12: 验证旧串行表述已清除**

Run: `cd /home/billy/Projects/media_spider && rg -n "串行写|逐个提交|OpenList 默认串行|顺序执行、按操作提交" docs/backend-design.md`

Expected: 无输出（退出码 1）。

Run: `cd /home/billy/Projects/media_spider && rg -n "write_concurrency|library_write_semaphores" docs/backend-design.md`

Expected: 命中关键决策、5.4、8.6.1、8.6.2、8.6.5、11.2、测试计划、风险表、BADR-013 等处。

- [ ] **Step 13: 提交**

```bash
cd /home/billy/Projects/media_spider
git add docs/backend-design.md
git commit -m "docs(backend): apply per-library write concurrency semantics

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 3: 高层设计文档同步

**Files:**
- Modify: `docs/design.md`（4.3 表、9.3、9.4、10.2、10.3、风险表）

**Interfaces:**
- Consumes: Task 1 的字段名与默认值；Task 2 的执行语义。

- [ ] **Step 1: 确认旧表述存在**

Run: `cd /home/billy/Projects/media_spider && rg -n "文件操作按端点串行或低并发|顺序执行操作|逆序执行反向操作" docs/design.md`

Expected: 3 处命中（10.3、9.3、9.4）。

- [ ] **Step 2: 在 4.3 `libraries` 字段列表加入 `write_concurrency`**

把 `libraries` 行的字段列表改为（在 `review_threshold` 后加入）：

```markdown
| `libraries` | id, name, endpoint_id, root_path, media_type, naming_template_id, provider_priority_json, apply_policy, auto_threshold, review_threshold, write_concurrency, scan_options_json, strm_options_json, enabled |
```

- [ ] **Step 3: 改 9.3 执行语义**

把：

```markdown
- 顺序执行操作；同一媒体条目的操作成组，组内失败则回滚该组已执行的操作（尽力而为），组间互不影响。
```

改为：

```markdown
- 条目之间按媒体库 `write_concurrency` 并发（实际并发受端点上限封顶）；同一媒体条目的操作成组、组内保持顺序，组内失败则尽力回滚该组已执行的操作，组间互不影响。
- 每个操作独立短事务与状态 CAS；允许多个 `running` 操作并存。
```

- [ ] **Step 4: 改 9.4 撤销顺序**

把：

```markdown
- 逆序执行反向操作。
```

改为：

```markdown
- 同一条目内逆序执行反向操作；条目之间按同一 `write_concurrency` 并发。
```

- [ ] **Step 5: 更新 10.2 API 描述**

把：

```markdown
| POST | `/api/libraries` | 创建媒体库（含端点、类型、模板、策略） |
```

改为：

```markdown
| POST | `/api/libraries` | 创建媒体库（含端点、类型、模板、策略、写并发数） |
```

- [ ] **Step 6: 改 10.3 任务执行器**

把：

```markdown
- 识别运行按扫描 / 解析 / 刮削阶段执行，阶段内按条目 / 刮削单元并发（Provider 请求受 semaphore 限制，文件操作按端点串行或低并发）。
```

改为：

```markdown
- 识别运行按扫描 / 解析 / 刮削阶段执行，阶段内按条目 / 刮削单元并发；Provider 请求受 semaphore 限制，写操作按媒体库 `write_concurrency` 在条目之间并发、条目内保序。
```

- [ ] **Step 7: 在风险表新增并发写风险行**

在 `docs/design.md` 的风险表中追加：

```markdown
| **并发写冲突** | 条目之间并发导致同目标竞争 | 同一条目内保序；端点上限封顶；每操作 CAS + 幂等 |
```

- [ ] **Step 8: 验证**

Run: `cd /home/billy/Projects/media_spider && rg -n "文件操作按端点串行或低并发|顺序执行操作|逆序执行反向操作" docs/design.md`

Expected: 无输出（退出码 1）。

Run: `cd /home/billy/Projects/media_spider && rg -n "write_concurrency" docs/design.md`

Expected: 命中 4.3、9.3、9.4、10.3 与风险表。

- [ ] **Step 9: 提交**

```bash
cd /home/billy/Projects/media_spider
git add docs/design.md
git commit -m "docs(design): document per-library write concurrency

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 4: 前端原型媒体库向导

**Files:**
- Modify: `frontend-prototype.html`（`state.wizard`、`openWizard`、`renderWizard` step 2 与摘要、`readWizardForm`、`wizardNext`、`wizardCreate`）

**Interfaces:**
- Consumes: 默认值 4、范围 1–16。
- Produces: 向导字段 `#wiz-write-concurrency`，状态 `state.wizard.writeConcurrency`，创建后的 `lib.writeConcurrency`。

- [ ] **Step 1: 确认前端尚无字段**

Run: `cd /home/billy/Projects/media_spider && rg -n "writeConcurrency|wiz-write-concurrency" frontend-prototype.html`

Expected: 无输出（退出码 1）。

- [ ] **Step 2: 初始化状态**

把：

```javascript
  wizard:{name:'', type:'movie', endpoint:'ep-1', path:'/', policy:'review_all', threshold:'90'},
```

改为：

```javascript
  wizard:{name:'', type:'movie', endpoint:'ep-1', path:'/', policy:'review_all', threshold:'90', writeConcurrency:'4'},
```

- [ ] **Step 3: 重置向导状态**

把：

```javascript
  state.wizard = {name:'', type:'movie', endpoint:'ep-1', path:'/', policy:'review_all', threshold:'90'};
```

改为：

```javascript
  state.wizard = {name:'', type:'movie', endpoint:'ep-1', path:'/', policy:'review_all', threshold:'90', writeConcurrency:'4'};
```

- [ ] **Step 4: 在第 3 步（`step === 2`）“策略与模板”加输入**

在“自动应用阈值”字段之后插入：

```html
      <label class="field"><span>写并发数</span><input class="input" id="wiz-write-concurrency" data-input="wizard-write-concurrency" value="${esc(w.writeConcurrency)}" inputmode="numeric" min="1" max="16"><span class="hint">应用 / 撤销时条目之间的并发数，默认 4；实际受端点上限约束。</span></label>
```

- [ ] **Step 5: 读取表单值**

在 `readWizardForm` 中，`const threshold = document.getElementById('wiz-threshold');` 之后加入：

```javascript
  const writeConcurrency = document.getElementById('wiz-write-concurrency');
```

在 `if (threshold) w.threshold = threshold.value.trim();` 之后加入：

```javascript
  if (writeConcurrency) w.writeConcurrency = writeConcurrency.value.trim();
```

- [ ] **Step 6: 在第 3 步校验 1–16**

在 `wizardNext` 的 `if (state.wizardStep === 1 && !state.wizard.path) { ... }` 之后加入：

```javascript
  if (state.wizardStep === 2) {
    const c = Number(state.wizard.writeConcurrency);
    if (!Number.isInteger(c) || c < 1 || c > 16) {
      if (err) { err.hidden = false; err.textContent = '写并发数必须是 1–16 的整数。'; }
      return;
    }
  }
```

- [ ] **Step 7: 在摘要中展示**

在摘要的 `<dt>策略</dt>...` 之后追加：

```html
<dt>写并发</dt><dd>${esc(w.writeConcurrency || '4')}</dd>
```

- [ ] **Step 8: 创建媒体库时写入对象**

在 `wizardCreate` 的 `const lib = { ... }` 对象中加入：

```javascript
    writeConcurrency:Number(state.wizard.writeConcurrency) || 4,
```

- [ ] **Step 9: 校验内联脚本语法**

Run:

```bash
cd /home/billy/Projects/media_spider
python3 - <<'PY'
import pathlib, re
html = pathlib.Path('frontend-prototype.html').read_text()
scripts = re.findall(r'<script[^>]*>(.*?)</script>', html, re.S)
pathlib.Path('/tmp/prototype-check.js').write_text('\n'.join(scripts))
PY
node --check /tmp/prototype-check.js
```

Expected: 无输出，退出码 0。

- [ ] **Step 10: 浏览器冒烟（Playwright）**

用浏览器打开 `file:///home/billy/Projects/media_spider/frontend-prototype.html`：

1. 点击“添加媒体库” → “下一步”两次，进入第 3 步。
2. 断言 `#wiz-write-concurrency` 的值为 `4`，摘要最终显示“写并发 4”。
3. 把输入改为 `17`，点击“下一步”，断言出现“写并发数必须是 1–16 的整数。”

Expected: 三步都通过。

- [ ] **Step 11: 提交**

```bash
cd /home/billy/Projects/media_spider
git add frontend-prototype.html
git commit -m "feat(prototype): add write concurrency to library wizard

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 5: 全局一致性复查

**Files:**
- Verify: `docs/backend-design.md`、`docs/design.md`、`frontend-prototype.html`

- [ ] **Step 1: 确认没有残留的写串行表述**

Run: `cd /home/billy/Projects/media_spider && rg -n "串行写|逐个提交|OpenList 默认串行|文件操作按端点串行|顺序执行操作" docs`

Expected: 无输出（退出码 1）。

- [ ] **Step 2: 确认字段贯穿三处**

Run: `cd /home/billy/Projects/media_spider && rg -n "write_concurrency" docs && rg -n "writeConcurrency|wiz-write-concurrency" frontend-prototype.html`

Expected: 两份文档与原型均有命中。

- [ ] **Step 3: 查看差异与提交历史**

Run: `cd /home/billy/Projects/media_spider && git diff --stat HEAD~3..HEAD && git log --oneline -4`

Expected: 只有 `docs/backend-design.md`、`docs/design.md`、`frontend-prototype.html` 三处改动；提交信息符合计划。

---

## Self-Review

**1. Spec coverage:** 字段与默认值 → Task 1；执行/撤销/锁/风险/BADR → Task 2；高层文档 → Task 3；原型字段与校验 → Task 4；一致性 → Task 5。无遗漏。

**2. Step scan:** 每个 Step 都有明确文件、锚点与可验证结果；文档复制文本已给出，原型代码改动已给出。无“TBD/适当处理”类空步骤。

**3. Type consistency:** 数据库/API 统一 `write_concurrency`；前端统一 `writeConcurrency`；锁名统一 `library_write_semaphores`；并发上限统一 `min(..., 端点并发上限)`。

**4. Review Focus:** 五个风险点分别落到 Task 2（顺序/CAS/落点）、Task 1（封顶说明）、Task 2/3（撤销语义）、Task 4（非法输入）。

**5. Proportion:** 计划只描述决策与验证，不重写两份设计文档全文；代码块均为必要的精确替换或断言。

---

## Post-Execution Amendments (2026-12-09)

执行后按实际结果修正了以下偏差；以 git 提交为准：

1. Task 4 Step 6 的校验应使用 `state.wizard.writeConcurrency`（`w` 在 `wizardNext` 中不存在）；计划正文已修正。
2. Task 2 Step 8 的 11.2 新文案改为「OpenList 默认的串行端点锁」，避免与验证串 `OpenList 默认串行` 自匹配。
3. Task 2 Step 11 的 BADR-013 改为「取代全局串行应用」，避免与验证串 `串行写` 自匹配。
4. Task 3 Step 4 改为「同一条目内按相反顺序执行反向操作」，避免与验证串 `逆序执行反向操作` 自匹配；风险行补 `write_concurrency`。
5. Task 5 Step 1/2 的 `rg ... docs` 应限定为 `docs/backend-design.md docs/design.md`，避免扫描计划文件自身。
6. 最终审查后补充：端点级写信号量（`endpoint_write_semaphores`）、`EndpointCapabilities.concurrency_limit`（OpenList / Local 默认 4）、并发 `mkdir` 在计划阶段按目标路径去重、已存在响应（`code=403` / EEXIST）与同内容写入失败均视为幂等成功。
7. 浏览器冒烟已扩展到 `0`、`17`、空值、`abc`、`1.5`；均被「写并发数必须是 1–16 的整数。」拦截，`1` 与 `16` 可进入下一步。

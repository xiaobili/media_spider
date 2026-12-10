# MediaSpider M4 — Task List

> 计划详情见 `tasks/m4-plan.md`。

## Phase 1: 生成器

- [x] Task 1: NFO 与 STRM 生成器
  - Verify: `cd backend && uv run pytest tests/unit/test_nfo.py tests/unit/test_strm.py`

## Phase 2: 计划与执行

- [x] Task 2: 计划器生成元数据操作
  - Verify: `uv run pytest tests/integration/test_metadata_planning.py`
- [x] Task 3: 执行器多端点与图片下载
  - Verify: `uv run pytest tests/integration/test_metadata_apply.py`

### Checkpoint: 元数据
- [x] 生成、计划、应用、撤销元数据操作全绿

## Phase 3: 播放与 Emby

- [x] Task 4: 播放 token 与 /api/stream
  - Verify: `uv run pytest tests/api/test_stream.py tests/unit/test_playback.py`
- [x] Task 5: Emby 刷新与设置
  - Verify: `uv run pytest tests/contracts/test_emby.py tests/api/test_settings_emby.py`

## Phase 4: 验收与收尾

- [ ] Task 6: M4 验收、文档、Docker 与全量验证
  - Verify: `uv run pytest tests/integration/test_m4_acceptance.py`；ruff/mypy/pytest

### Checkpoint: M4
- [ ] 设计文档 8.7 / 8.8 / 7.3–7.5 验收有自动化证据
- [ ] 工作区可提交

import asyncio

from app.pipeline.executor import WriteCoordinator


async def test_library_semaphore_is_shared_and_capacity_limited() -> None:
    coordinator = WriteCoordinator()
    semaphore = coordinator.library_semaphore("lib_1", 2)
    assert coordinator.library_semaphore("lib_1", 8) is semaphore

    active = 0
    peak = 0
    guard = asyncio.Lock()

    async def work() -> None:
        nonlocal active, peak
        async with semaphore:
            async with guard:
                active += 1
                peak = max(peak, active)
            await asyncio.sleep(0.01)
            async with guard:
                active -= 1

    await asyncio.gather(*(work() for _ in range(5)))

    assert peak == 2


async def test_endpoint_semaphore_is_separate_from_library() -> None:
    coordinator = WriteCoordinator()

    library = coordinator.library_semaphore("lib_1", 4)
    endpoint = coordinator.endpoint_semaphore("ep_1", 2)

    assert library is not endpoint
    assert coordinator.endpoint_semaphore("ep_1", 9) is endpoint


async def test_fail_with_pending_ops_marks_partially_applied(tmp_path) -> None:
    from app.core.config import Settings
    from app.db.models import ChangeOp, ChangeSet, Endpoint, Library
    from app.db.session import Database
    from app.workers.apply_manager import ApplyManager

    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'manager.db'}")
    await database.create_all()
    try:
        async with database.session_factory() as db:
            endpoint = Endpoint(
                name="local", kind="local", base_url=str(tmp_path / "media"), root_path="/"
            )
            db.add(endpoint)
            await db.flush()
            library = Library(
                name="Movies", endpoint_id=endpoint.id, root_path="/Movies", media_type="movie"
            )
            db.add(library)
            await db.flush()
            changeset = ChangeSet(
                library_id=library.id, status="applying", policy="auto", stats_json={}
            )
            db.add(changeset)
            await db.flush()
            db.add(
                ChangeOp(
                    changeset_id=changeset.id,
                    kind="write_text",
                    target_path="/a.nfo",
                    payload_json={"gate": "review"},
                    status="pending",
                )
            )
            await db.commit()
            changeset_id = changeset.id

        manager = ApplyManager(
            database,
            Settings(data_dir=tmp_path / "data", secret_key="manager-secret", log_level="ERROR"),
        )
        await manager._fail(changeset_id, RuntimeError("boom"))

        async with database.session_factory() as db:
            stored = await db.get(ChangeSet, changeset_id)
        assert stored is not None and stored.status == "partially_applied"
    finally:
        await database.dispose()


async def test_fail_during_undo_restores_running_ops_to_applied(tmp_path) -> None:
    from app.core.config import Settings
    from app.db.models import ChangeOp, ChangeSet, Endpoint, Library
    from app.db.session import Database
    from app.workers.apply_manager import ApplyManager

    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'manager-undo.db'}")
    await database.create_all()
    try:
        async with database.session_factory() as db:
            endpoint = Endpoint(
                name="local", kind="local", base_url=str(tmp_path / "media"), root_path="/"
            )
            db.add(endpoint)
            await db.flush()
            library = Library(
                name="Movies", endpoint_id=endpoint.id, root_path="/Movies", media_type="movie"
            )
            db.add(library)
            await db.flush()
            changeset = ChangeSet(
                library_id=library.id, status="applying", policy="auto", stats_json={}
            )
            db.add(changeset)
            await db.flush()
            operation = ChangeOp(
                changeset_id=changeset.id,
                kind="write_text",
                target_path="/a.nfo",
                payload_json={"gate": "review", "action": "undo"},
                status="running",
            )
            db.add(operation)
            await db.commit()
            changeset_id = changeset.id
            operation_id = operation.id

        manager = ApplyManager(
            database,
            Settings(data_dir=tmp_path / "data", secret_key="manager-secret", log_level="ERROR"),
        )
        await manager._fail(changeset_id, RuntimeError("boom"), action="undo")

        async with database.session_factory() as db:
            stored = await db.get(ChangeSet, changeset_id)
            stored_op = await db.get(ChangeOp, operation_id)
        assert stored is not None and stored.status == "partially_applied"
        assert stored_op is not None
        assert stored_op.status == "applied"
        assert stored_op.error == "撤销失败: boom"
        assert stored_op.payload_json is not None
        assert "action" not in stored_op.payload_json
    finally:
        await database.dispose()


async def test_fail_detects_undo_from_running_operation_payload(tmp_path) -> None:
    from app.core.config import Settings
    from app.db.models import ChangeOp, ChangeSet, Endpoint, Library
    from app.db.session import Database
    from app.workers.apply_manager import ApplyManager
    from sqlalchemy import select

    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'manager-undo-detect.db'}")
    await database.create_all()
    try:
        async with database.session_factory() as db:
            endpoint = Endpoint(
                name="local", kind="local", base_url=str(tmp_path / "media"), root_path="/"
            )
            db.add(endpoint)
            await db.flush()
            library = Library(
                name="Movies", endpoint_id=endpoint.id, root_path="/Movies", media_type="movie"
            )
            db.add(library)
            await db.flush()
            changeset = ChangeSet(
                library_id=library.id, status="applying", policy="auto", stats_json={}
            )
            db.add(changeset)
            await db.flush()
            db.add(
                ChangeOp(
                    changeset_id=changeset.id,
                    kind="write_text",
                    target_path="/a.nfo",
                    payload_json={"gate": "review", "action": "undo"},
                    status="running",
                )
            )
            await db.commit()
            changeset_id = changeset.id

        manager = ApplyManager(
            database,
            Settings(data_dir=tmp_path / "data", secret_key="manager-secret", log_level="ERROR"),
        )
        await manager._fail(changeset_id, RuntimeError("boom"))

        async with database.session_factory() as db:
            [stored_op] = list(
                await db.scalars(
                    select(ChangeOp).where(ChangeOp.changeset_id == changeset_id)
                )
            )
        assert stored_op.status == "applied"
        assert stored_op.error == "撤销失败: boom"
        assert "action" not in (stored_op.payload_json or {})
    finally:
        await database.dispose()


async def test_fail_persists_when_writer_lock_outlives_initial_retries(
    tmp_path,
) -> None:
    """The failure status must not be lost to a transient writer lock.

    If persisting the terminal state gives up early, the change set stays in
    ``applying`` forever and the UI cannot retry it.
    """
    from app.core.config import Settings
    from app.db.models import ChangeOp, ChangeSet, Endpoint, Library
    from app.db.session import Database
    from app.workers.apply_manager import ApplyManager
    from sqlalchemy import text

    database = Database(
        f"sqlite+aiosqlite:///{tmp_path / 'manager-busy.db'}", busy_timeout_ms=30
    )
    await database.create_all()
    release = asyncio.Event()
    lock_held = asyncio.Event()
    try:
        async with database.session_factory() as db:
            endpoint = Endpoint(
                name="local", kind="local", base_url=str(tmp_path / "media"), root_path="/"
            )
            db.add(endpoint)
            await db.flush()
            library = Library(
                name="Movies", endpoint_id=endpoint.id, root_path="/Movies", media_type="movie"
            )
            db.add(library)
            await db.flush()
            changeset = ChangeSet(
                library_id=library.id, status="applying", policy="auto", stats_json={}
            )
            db.add(changeset)
            await db.flush()
            db.add(
                ChangeOp(
                    changeset_id=changeset.id,
                    kind="write_text",
                    target_path="/a.nfo",
                    payload_json={"gate": "review"},
                    status="pending",
                )
            )
            await db.commit()
            changeset_id = changeset.id

        async def hold_lock() -> None:
            async with database.session_factory() as blocker:
                await blocker.execute(text("UPDATE libraries SET name = name"))
                lock_held.set()
                await release.wait()
                await blocker.commit()

        blocker = asyncio.create_task(hold_lock())
        await asyncio.wait_for(lock_held.wait(), timeout=5)

        manager = ApplyManager(
            database,
            Settings(data_dir=tmp_path / "data", secret_key="manager-secret", log_level="ERROR"),
        )
        fail_task = asyncio.create_task(manager._fail(changeset_id, RuntimeError("boom")))
        await asyncio.sleep(0.9)
        release.set()
        await asyncio.wait_for(blocker, timeout=5)
        await asyncio.wait_for(fail_task, timeout=15)

        async with database.session_factory() as db:
            stored = await db.get(ChangeSet, changeset_id)
        assert stored is not None and stored.status == "partially_applied"
    finally:
        release.set()
        await database.dispose()


async def test_start_apply_waits_for_inflight_task(
    tmp_path, monkeypatch
) -> None:
    import asyncio

    from app.core.config import Settings
    from app.db.session import Database
    from app.workers.apply_manager import ApplyManager

    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'manager-start.db'}")
    await database.create_all()
    try:
        manager = ApplyManager(
            database,
            Settings(data_dir=tmp_path / "data", secret_key="s", log_level="ERROR"),
        )
        gate = asyncio.Event()
        calls: list[tuple[str, str, list[str] | None]] = []

        async def existing_job() -> None:
            await gate.wait()

        async def fake_run(action, changeset_id, op_ids) -> None:
            calls.append((action, changeset_id, list(op_ids or [])))

        existing = asyncio.create_task(existing_job())
        manager._tasks["cs_1"] = existing
        monkeypatch.setattr(manager, "_run", fake_run)

        manager.start_apply("cs_1", ["op_1"])
        await asyncio.sleep(0)
        assert calls == []
        gate.set()
        await existing
        await manager._tasks["cs_1"]
        assert calls == [("apply", "cs_1", ["op_1"])]
    finally:
        await database.dispose()


async def test_wait_for_idle_awaits_tasks(tmp_path) -> None:
    import asyncio

    from app.core.config import Settings
    from app.db.session import Database
    from app.workers.apply_manager import ApplyManager

    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'manager-idle.db'}")
    await database.create_all()
    try:
        manager = ApplyManager(
            database,
            Settings(data_dir=tmp_path / "data", secret_key="s", log_level="ERROR"),
        )

        async def work() -> None:
            await asyncio.sleep(0.05)

        task = asyncio.create_task(work())
        manager._tasks["cs_1"] = task
        await manager.wait_for_idle(max_wait_seconds=1.0)
        assert task.done()
    finally:
        await database.dispose()


async def test_fail_on_terminal_changeset_does_not_notify(tmp_path, monkeypatch) -> None:
    from app.core.config import Settings
    from app.db.models import ChangeSet, Endpoint, Library
    from app.db.session import Database
    from app.workers.apply_manager import ApplyManager

    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'manager-notify.db'}")
    await database.create_all()
    try:
        async with database.session_factory() as db:
            endpoint = Endpoint(
                name="local", kind="local", base_url=str(tmp_path / "media"), root_path="/"
            )
            db.add(endpoint)
            await db.flush()
            library = Library(
                name="Movies", endpoint_id=endpoint.id, root_path="/Movies", media_type="movie"
            )
            db.add(library)
            await db.flush()
            changeset = ChangeSet(
                library_id=library.id, status="applied", policy="auto", stats_json={}
            )
            db.add(changeset)
            await db.commit()
            changeset_id = changeset.id

        manager = ApplyManager(
            database,
            Settings(data_dir=tmp_path / "data", secret_key="s", log_level="ERROR"),
        )
        notified: list[str] = []

        async def fake_notify(identifier: str) -> None:
            notified.append(identifier)

        monkeypatch.setattr(manager, "_notify_terminal", fake_notify)
        await manager._fail(changeset_id, RuntimeError("late"))

        assert notified == []
    finally:
        await database.dispose()

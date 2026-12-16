"""Scheduler service, trigger, and pipeline dependency graph tests."""

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from app.core.config import Settings
from app.db.models import Endpoint, Library
from app.db.session import Database
from app.domain.enums import OpKind
from app.domain.target import TargetContext, TargetKey
from app.pipeline.execution.scheduler import (
    DependencyError,
    Node,
    OperationGraph,
    build_operation_graph,
    dependency_node,
)
from app.pipeline.planning.models import OperationDraft
from app.workers.scheduler import SchedulerService, build_trigger


class FakeRunner:
    def wake(self) -> None:
        return None


class FakeApplyManager:
    def start_apply(self, *args: Any, **kwargs: Any) -> None:
        return None


def test_build_trigger_interval_and_cron() -> None:
    interval = build_trigger(
        {"enabled": True, "mode": "interval", "interval_minutes": 15}, "UTC"
    )
    assert interval is not None
    assert interval.interval == timedelta(minutes=15)

    cron = build_trigger(
        {"enabled": True, "mode": "cron", "cron": "*/5 * * * *"}, "Asia/Shanghai"
    )
    assert cron is not None

    assert build_trigger({"enabled": False}, "UTC") is None
    assert build_trigger({"enabled": True, "mode": "cron", "cron": "bad"}, "UTC") is None
    assert (
        build_trigger(
            {"enabled": True, "mode": "interval", "interval_minutes": 0}, "UTC"
        )
        is None
    )


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'scheduler.db'}")
    await database.create_all()
    yield database
    await database.dispose()


async def seed_library(
    database: Database, schedule: dict[str, Any], *, enabled: bool = True
) -> Library:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name="local", kind="local", base_url="/tmp/media", root_path="/"
        )
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="Movies",
            endpoint_id=endpoint.id,
            root_path="/Movies",
            media_type="movie",
            schedule_json=schedule,
            enabled=enabled,
        )
        db.add(library)
        await db.commit()
        return library


async def test_sync_library_adds_and_removes_jobs(
    database: Database, tmp_path: Path
) -> None:
    library = await seed_library(
        database,
        {"enabled": True, "mode": "interval", "interval_minutes": 30},
    )
    service = SchedulerService(
        database,
        runner=FakeRunner(),
        apply_manager=FakeApplyManager(),
        settings=Settings(
            data_dir=tmp_path / "data", secret_key="scheduler-secret", log_level="ERROR"
        ),
    )
    service.sync_library(library)
    assert service.scheduler.get_job(f"library:{library.id}") is not None

    library.schedule_json = {"enabled": False}
    service.sync_library(library)
    assert service.scheduler.get_job(f"library:{library.id}") is None

    library.enabled = False
    library.schedule_json = {"enabled": True, "interval_minutes": 5}
    service.sync_library(library)
    assert service.scheduler.get_job(f"library:{library.id}") is None
    await service.stop()


async def test_start_rebuilds_jobs_and_stop(database: Database, tmp_path: Path) -> None:
    library = await seed_library(
        database, {"enabled": True, "mode": "interval", "interval_minutes": 30}
    )
    service = SchedulerService(
        database,
        runner=FakeRunner(),
        apply_manager=FakeApplyManager(),
        settings=Settings(
            data_dir=tmp_path / "data", secret_key="scheduler-secret", log_level="ERROR"
        ),
    )
    await service.start()
    try:
        assert service.scheduler.running
        assert service.scheduler.get_job(f"library:{library.id}") is not None
    finally:
        await service.stop()
    assert not service.scheduler.running


async def test_start_respects_disabled_setting(
    database: Database, tmp_path: Path
) -> None:
    await seed_library(
        database, {"enabled": True, "mode": "interval", "interval_minutes": 30}
    )
    service = SchedulerService(
        database,
        runner=FakeRunner(),
        apply_manager=FakeApplyManager(),
        settings=Settings(
            data_dir=tmp_path / "data",
            secret_key="scheduler-secret",
            log_level="ERROR",
            scheduler_enabled=False,
        ),
    )
    await service.start()
    try:
        assert not service.scheduler.running
    finally:
        await service.stop()


async def test_sync_library_warns_on_invalid_schedule(
    database: Database, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    library = await seed_library(
        database, {"enabled": True, "mode": "cron", "cron": "bad"}
    )
    service = SchedulerService(
        database,
        runner=FakeRunner(),
        apply_manager=FakeApplyManager(),
        settings=Settings(
            data_dir=tmp_path / "data", secret_key="scheduler-secret", log_level="ERROR"
        ),
    )

    with caplog.at_level("WARNING", logger="app.workers.scheduler"):
        service.sync_library(library)

    assert any("invalid" in record.message.lower() for record in caplog.records)
    await service.stop()


async def test_stop_cancels_tracked_jobs(database: Database, tmp_path: Path) -> None:
    import asyncio

    service = SchedulerService(
        database,
        runner=FakeRunner(),
        apply_manager=FakeApplyManager(),
        settings=Settings(
            data_dir=tmp_path / "data", secret_key="scheduler-secret", log_level="ERROR"
        ),
    )
    task = asyncio.create_task(asyncio.sleep(10))
    service._job_tasks.add(task)

    await service.stop()

    assert task.cancelled()


# --- Pipeline execution dependency scheduler -------------------------------

DEFAULT_CONTEXT = TargetContext(endpoint_id="ep-default", root_path="/lib")


def key(
    path: str,
    *,
    endpoint_id: str = "ep-default",
    root_path: str = "/lib",
) -> TargetKey:
    return TargetKey(endpoint_id=endpoint_id, target_root=root_path, path=path)


def node(
    op_id: str,
    *,
    kind: str,
    source: str | None = None,
    target: str | None = None,
    item_id: str | None = None,
    order: int = 0,
    endpoint_id: str = "ep-default",
    root_path: str = "/lib",
) -> Node:
    return Node(
        id=op_id,
        kind=kind,
        item_id=item_id,
        source=(
            key(source, endpoint_id=endpoint_id, root_path=root_path)
            if source is not None
            else None
        ),
        target=(
            key(target, endpoint_id=endpoint_id, root_path=root_path)
            if target is not None
            else None
        ),
        order=order,
    )


def flattened_layers(graph: OperationGraph, *, reverse: bool = False) -> list[str]:
    return [op_id for layer in graph.layers(reverse=reverse) for op_id in layer]


def test_chain_moves_and_mkdir_order() -> None:
    graph = build_operation_graph(
        [
            node("mkdir", kind="mkdir", target="/A/B", order=0),
            node("m1", kind="rename", source="/A/x", target="/A/y", order=1),
            node("m2", kind="rename", source="/A/y", target="/A/z", order=2),
            node("w", kind="write_text", target="/A/B/n.nfo", order=3),
        ]
    )
    order = flattened_layers(graph)
    assert order.index("mkdir") < order.index("w")
    assert order.index("m2") < order.index("m1")
    reverse_order = flattened_layers(graph, reverse=True)
    assert reverse_order.index("m1") < reverse_order.index("m2")
    assert reverse_order.index("w") < reverse_order.index("mkdir")


def test_cycle_raises_dependency_error() -> None:
    with pytest.raises(DependencyError) as exc_info:
        build_operation_graph(
            [
                node("a", kind="rename", source="/A/a", target="/A/b", order=0),
                node("b", kind="rename", source="/A/b", target="/A/a", order=1),
            ]
        )
    assert exc_info.value.operation_ids == ("a", "b")


def test_selection_expands_dependency_closure() -> None:
    graph = build_operation_graph(
        [
            node("mkdir", kind="mkdir", target="/A/B", order=0),
            node("m1", kind="rename", source="/A/x", target="/A/y", order=1),
            node("m2", kind="rename", source="/A/y", target="/A/z", order=2),
            node("w", kind="write_text", target="/A/B/n.nfo", order=3),
        ]
    )
    assert graph.expand_selection(["w"], action="apply") == ["mkdir", "w"]
    assert graph.expand_selection(["m1"], action="apply") == ["m2", "m1"]
    assert graph.expand_selection(["m2"], action="undo") == ["m1", "m2"]


def test_expand_selection_returns_empty_and_rejects_unknown() -> None:
    graph = build_operation_graph([node("a", kind="mkdir", target="/A", order=0)])
    assert graph.expand_selection([], action="apply") == []
    with pytest.raises(DependencyError) as exc_info:
        graph.expand_selection(["missing"], action="apply")
    assert exc_info.value.operation_ids == ("missing",)
    with pytest.raises(DependencyError) as exc_info:
        graph.expand_selection(["missing"], action="undo")
    assert exc_info.value.operation_ids == ("missing",)


def test_graph_rejects_missing_dependency_and_unknown_dependents() -> None:
    with pytest.raises(DependencyError) as exc_info:
        OperationGraph({"a": frozenset({"ghost"})})
    assert exc_info.value.operation_ids == ("ghost",)

    graph = build_operation_graph(
        [
            node("a", kind="mkdir", target="/A", order=0),
            node("b", kind="write_text", target="/A/f", order=1),
        ]
    )
    assert graph.dependents("a") == frozenset({"b"})
    assert graph.dependents("b") == frozenset()
    with pytest.raises(DependencyError) as exc_info:
        graph.dependents("ghost")
    assert exc_info.value.operation_ids == ("ghost",)


def test_dependency_node_builds_from_draft_with_default_context() -> None:
    draft = OperationDraft(
        kind=OpKind.MKDIR.value,
        item_id="item-1",
        role=None,
        source_path=None,
        target_path="/A/B",
        payload={"target": {"endpoint_id": "ep-default", "root_path": "/lib"}},
    )
    result = dependency_node(draft, 4, DEFAULT_CONTEXT)
    assert result == Node(
        id="op:4",
        kind="mkdir",
        item_id="item-1",
        source=None,
        target=key("/A/B"),
        order=4,
    )


def test_dependency_node_uses_source_and_target_contexts() -> None:
    persisted = SimpleNamespace(
        id="op_rename",
        kind="rename",
        item_id=None,
        source_path="/src/old.mkv",
        target_path="/dst/new.mkv",
        payload_json={
            "source": {"endpoint_id": "ep-src", "root_path": "/srcroot"},
            "target": {"endpoint_id": "ep-dst", "root_path": "/dstroot"},
        },
    )
    result = dependency_node(persisted, 0, DEFAULT_CONTEXT)
    assert result.id == "op_rename"
    assert result.source == key("/src/old.mkv", endpoint_id="ep-src", root_path="/srcroot")
    assert result.target == key("/dst/new.mkv", endpoint_id="ep-dst", root_path="/dstroot")

    fallback = SimpleNamespace(
        id="op_move",
        kind="move",
        item_id=None,
        source_path="/src/old.mkv",
        target_path="/src/new.mkv",
        payload_json={"source": {"endpoint_id": "ep-src", "root_path": "/srcroot"}},
    )
    result = dependency_node(fallback, 0, DEFAULT_CONTEXT)
    assert result.target == key(
        "/src/new.mkv", endpoint_id="ep-src", root_path="/srcroot"
    )

    malformed = SimpleNamespace(
        kind="write_text",
        source_path="/ignored",
        target_path="/lib/doc.nfo",
        payload={"target": {"endpoint_id": "", "root_path": "/bad"}},
    )
    result = dependency_node(malformed, 2, DEFAULT_CONTEXT)
    assert result.id == "op:2"
    assert result.source is None
    assert result.target == key("/lib/doc.nfo")


def test_mkdir_ordering_respects_endpoint_and_root() -> None:
    graph = build_operation_graph(
        [
            node("mkdir", kind="mkdir", target="/A/B", order=1),
            node(
                "other-endpoint",
                kind="write_text",
                target="/A/B/file.nfo",
                order=0,
                endpoint_id="ep-other",
            ),
            node(
                "other-root",
                kind="write_text",
                target="/A/B/file.nfo",
                order=0,
                root_path="/other",
            ),
            node("same", kind="write_text", target="/A/B/file.nfo", order=0),
            node("child-mkdir", kind="mkdir", target="/A/B/C", order=0),
        ]
    )
    assert graph.dependents("mkdir") == frozenset({"same", "child-mkdir"})
    assert graph.dependencies["other-endpoint"] == frozenset()
    assert graph.dependencies["other-root"] == frozenset()
    assert graph.expand_selection(["same"], action="apply") == ["mkdir", "same"]


def test_released_path_orders_before_writer() -> None:
    graph = build_operation_graph(
        [
            node("w", kind="write_text", target="/A/old", order=0),
            node("m", kind="rename", source="/A/old", target="/A/new", order=1),
        ]
    )
    assert "m" in graph.dependencies["w"]
    order = flattened_layers(graph)
    assert order.index("m") < order.index("w")


def test_same_target_and_same_item_are_ordered() -> None:
    graph = build_operation_graph(
        [
            node("first", kind="write_text", target="/A/x", item_id=None, order=1),
            node("second", kind="upload", target="/A/x", item_id=None, order=2),
            node("item-b", kind="mkdir", target="/B", item_id="item-1", order=4),
            node("item-a", kind="write_text", target="/C/y", item_id="item-1", order=3),
        ]
    )
    assert graph.dependencies["second"] == frozenset({"first"})
    assert "item-a" in graph.dependencies["item-b"]
    order = flattened_layers(graph)
    assert order.index("first") < order.index("second")
    assert order.index("item-a") < order.index("item-b")


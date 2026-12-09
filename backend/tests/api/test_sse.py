import json
import sqlite3
from typing import Any

from app.core.ids import new_id
from app.core.time import utc_now_iso
from app.workers.events import EventBus
from fastapi.testclient import TestClient


def _create_library(client: TestClient, headers: dict[str, str], tmp_path) -> str:
    endpoint = client.post(
        "/api/endpoints",
        json={"name": "local", "kind": "local", "base_url": str(tmp_path / "media")},
        headers=headers,
    )
    assert endpoint.status_code == 201, endpoint.text
    library = client.post(
        "/api/libraries",
        json={
            "name": "TV",
            "endpoint_id": endpoint.json()["id"],
            "root_path": "/TV",
            "media_type": "tv",
        },
        headers=headers,
    )
    assert library.status_code == 201, library.text
    return str(library.json()["id"])


def _insert_run(
    db_path,
    library_id: str,
    *,
    status: str = "completed",
    stage: str | None = "done",
) -> str:
    run_id = new_id("run_")
    now = utc_now_iso()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO runs (id, library_id, kind, scan_mode, status, stage, "
            "stats_json, created_at, started_at, finished_at) "
            "VALUES (?, ?, 'identify', 'incremental', ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                library_id,
                status,
                stage,
                json.dumps({"scanned": 1, "processed": 1}),
                now,
                now,
                now if status in {"completed", "failed", "cancelled", "interrupted"} else None,
            ),
        )
        connection.commit()
    finally:
        connection.close()
    return run_id


def _insert_log(db_path, run_id: str, message: str) -> str:
    log_id = new_id("log_")
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO run_logs (id, run_id, level, message, context_json, created_at) "
            "VALUES (?, ?, 'info', ?, '{}', ?)",
            (log_id, run_id, message, utc_now_iso()),
        )
        connection.commit()
    finally:
        connection.close()
    return log_id


def _parse_sse(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in text.strip().split("\n\n"):
        parsed: dict[str, Any] = {}
        for line in block.splitlines():
            if line.startswith("id: "):
                parsed["id"] = line[4:]
            elif line.startswith("event: "):
                parsed["event"] = line[7:]
            elif line.startswith("data: "):
                parsed["data"] = json.loads(line[6:])
        if parsed:
            events.append(parsed)
    return events


def test_terminal_run_streams_snapshot_logs_and_done(
    client: TestClient, auth_headers: dict[str, str], settings, tmp_path
) -> None:
    library_id = _create_library(client, auth_headers, tmp_path)
    run_id = _insert_run(settings.db_path, library_id)
    _insert_log(settings.db_path, run_id, "识别运行开始")
    _insert_log(settings.db_path, run_id, "扫描与解析完成")

    response = client.get(f"/api/runs/{run_id}/events")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    events = _parse_sse(response.text)
    assert events[0]["event"] == "snapshot"
    assert events[0]["data"]["id"] == run_id
    assert events[0]["data"]["stats"]["scanned"] == 1
    logs = [event for event in events if event["event"] == "log"]
    assert [log["data"]["message"] for log in logs] == [
        "识别运行开始",
        "扫描与解析完成",
    ]
    assert events[-1]["event"] == "done"
    assert events[-1]["data"]["status"] == "completed"


def test_last_event_id_replays_only_newer_logs(
    client: TestClient, auth_headers: dict[str, str], settings, tmp_path
) -> None:
    library_id = _create_library(client, auth_headers, tmp_path)
    run_id = _insert_run(settings.db_path, library_id)
    first_log = _insert_log(settings.db_path, run_id, "first")
    _insert_log(settings.db_path, run_id, "second")

    response = client.get(
        f"/api/runs/{run_id}/events", headers={"Last-Event-ID": first_log}
    )

    logs = [
        event for event in _parse_sse(response.text) if event["event"] == "log"
    ]
    assert [log["data"]["message"] for log in logs] == ["second"]


def test_unknown_run_returns_404(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.get("/api/runs/run_missing/events")

    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_events_require_session(settings) -> None:
    from app.main import create_app

    app = create_app(settings)
    with TestClient(app) as anonymous:
        response = anonymous.get("/api/runs/run_missing/events")

    assert response.status_code == 401


async def test_event_bus_drops_oldest_and_sequences_ids() -> None:
    bus = EventBus(queue_size=2)
    queue = bus.subscribe("run_1")

    bus.publish_progress("run_1", "scan", 1, 2, {})
    bus.publish_progress("run_1", "scan", 2, 2, {})
    bus.publish_progress("run_1", "scrape", 1, 1, {})

    events = [queue.get_nowait(), queue.get_nowait()]
    assert [event.id for event in events] == ["progress-2", "progress-3"]
    assert events[-1].data["percent"] == 100

    bus.unsubscribe("run_1", queue)
    bus.publish_done("run_1", {"status": "completed"})
    assert queue.empty()

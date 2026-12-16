"""Command line entry point."""

import asyncio
import json
from typing import Any

import typer
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import __version__
from app.api.schemas import LibraryScheduleDTO
from app.core.config import Settings
from app.core.crypto import SecretCipher, load_or_create_secret_key
from app.core.errors import AppError
from app.core.paths import normalize_logical_path
from app.core.secrets import set_secret_key
from app.db.migrate import upgrade_to_head
from app.db.models import ChangeSet, Endpoint, Library, ProviderConfig, Run
from app.db.session import Database
from app.services import changeset_service
from app.services.run_service import TERMINAL_STATUSES, create_run
from app.workers.apply_manager import ApplyManager
from app.workers.runner import Runner

app = typer.Typer(no_args_is_help=True, help="MediaSpider backend CLI")


@app.callback()
def callback() -> None:
    """MediaSpider backend CLI."""


@app.command()
def version() -> None:
    """Print the application version."""
    typer.echo(__version__)


def _settings() -> Settings:
    settings = Settings()
    for directory in (
        settings.data_dir,
        settings.backups_db_dir,
        settings.backups_files_dir,
        settings.logs_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)
    return settings


async def _prepare(settings: Settings) -> tuple[Database, str]:
    secret = load_or_create_secret_key(settings.data_dir, settings.secret_key_value)
    set_secret_key(secret)
    await asyncio.to_thread(upgrade_to_head, settings.database_url)
    database = Database(settings.database_url, settings.db_busy_timeout_ms)
    return database, secret


def _abort(exc: AppError) -> None:
    typer.echo(f"error: {exc.code.value}: {exc.message}", err=True)
    raise typer.Exit(1)


@app.command("endpoint-add")
def endpoint_add(
    name: str = typer.Option(..., help="Endpoint name"),
    base_url: str = typer.Option(..., help="Local mount point or OpenList base URL"),
    kind: str = typer.Option("local", help="local or openlist"),
    root_path: str = typer.Option("/", help="Endpoint-internal root path"),
    token: str | None = typer.Option(None, help="OpenList API token"),
    username: str | None = typer.Option(None, help="OpenList username"),
    password: str | None = typer.Option(None, help="OpenList password"),
    consistency_timeout: float = typer.Option(
        45.0, help="OpenList get/list consistency timeout (seconds)"
    ),
) -> None:
    """Create a media endpoint."""
    try:
        result = asyncio.run(
            _endpoint_add(
                name,
                base_url,
                kind,
                root_path,
                token,
                username,
                password,
                consistency_timeout,
            )
        )
    except AppError as exc:
        _abort(exc)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, ensure_ascii=False))


async def _endpoint_add(
    name: str,
    base_url: str,
    kind: str,
    root_path: str,
    token: str | None,
    username: str | None,
    password: str | None,
    consistency_timeout: float,
) -> dict[str, Any]:
    if kind not in {"local", "openlist"}:
        raise ValueError("kind must be local or openlist")
    settings = _settings()
    database, secret = await _prepare(settings)
    try:
        async with database.session_factory() as db:
            endpoint = Endpoint(
                name=name,
                kind=kind,
                base_url=base_url,
                root_path=normalize_logical_path(root_path),
            )
            credentials: dict[str, Any] = {
                key: value
                for key, value in {
                    "token": token,
                    "username": username,
                    "password": password,
                }.items()
                if value
            }
            if kind == "openlist" and consistency_timeout > 0:
                credentials["consistency_timeout"] = consistency_timeout
            if credentials:
                endpoint.credentials_enc = SecretCipher(secret).encrypt(
                    json.dumps(credentials, ensure_ascii=False, sort_keys=True)
                )
            db.add(endpoint)
            try:
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                from app.core.errors import ConflictError

                raise ConflictError("端点名称已存在") from exc
            return {"id": endpoint.id, "name": endpoint.name, "kind": endpoint.kind}
    finally:
        await database.dispose()


@app.command("library-add")
def library_add(
    name: str = typer.Option(..., help="Library name"),
    endpoint: str = typer.Option(..., help="Endpoint id"),
    root_path: str = typer.Option(..., help="Library root path inside the endpoint"),
    media_type: str = typer.Option(..., help="movie, tv or anime"),
    apply_policy: str = typer.Option(
        "review_all", help="review_all or auto"
    ),
    auto_threshold: int = typer.Option(90, help="Auto-apply threshold (0-100)"),
    review_threshold: int = typer.Option(60, help="Review threshold (0-100)"),
    schedule_enabled: bool = typer.Option(
        False, "--schedule-enabled", help="Enable the library schedule"
    ),
    schedule_mode: str = typer.Option(
        "interval", help="interval or cron"
    ),
    interval_minutes: int = typer.Option(60, help="Interval in minutes"),
    cron: str | None = typer.Option(None, help="5-field crontab for cron mode"),
) -> None:
    """Create a media library."""
    try:
        result = asyncio.run(
            _library_add(
                name,
                endpoint,
                root_path,
                media_type,
                apply_policy,
                auto_threshold,
                review_threshold,
                schedule_enabled,
                schedule_mode,
                interval_minutes,
                cron,
            )
        )
    except AppError as exc:
        _abort(exc)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, ensure_ascii=False))


async def _library_add(
    name: str,
    endpoint_id: str,
    root_path: str,
    media_type: str,
    apply_policy: str,
    auto_threshold: int,
    review_threshold: int,
    schedule_enabled: bool,
    schedule_mode: str,
    interval_minutes: int,
    cron: str | None,
) -> dict[str, Any]:
    if media_type not in {"movie", "tv", "anime"}:
        raise ValueError("media_type must be movie, tv or anime")
    if apply_policy not in {"review_all", "auto"}:
        raise ValueError("apply_policy must be review_all or auto")
    if not 0 <= auto_threshold <= 100 or not 0 <= review_threshold <= 100:
        raise ValueError("thresholds must be between 0 and 100")
    if auto_threshold < review_threshold:
        raise ValueError("auto_threshold must be >= review_threshold")
    try:
        schedule = LibraryScheduleDTO(
            enabled=schedule_enabled,
            mode=schedule_mode,
            interval_minutes=interval_minutes,
            cron=cron,
        )
    except PydanticValidationError as exc:
        errors = exc.errors()
        message = errors[0].get("msg", "invalid schedule") if errors else "invalid schedule"
        raise ValueError(message) from exc
    settings = _settings()
    database, _ = await _prepare(settings)
    try:
        async with database.session_factory() as db:
            endpoint = await db.get(Endpoint, endpoint_id)
            if endpoint is None:
                from app.core.errors import NotFoundError

                raise NotFoundError("端点不存在")
            library = Library(
                name=name,
                endpoint_id=endpoint_id,
                root_path=normalize_logical_path(root_path),
                media_type=media_type,
                apply_policy=apply_policy,
                auto_threshold=auto_threshold,
                review_threshold=review_threshold,
                scan_options_json={"min_size_mb": 0},
                schedule_json=schedule.model_dump(),
            )
            db.add(library)
            await db.commit()
            return {
                "id": library.id,
                "name": library.name,
                "apply_policy": library.apply_policy,
                "auto_threshold": library.auto_threshold,
                "review_threshold": library.review_threshold,
                "schedule": schedule.model_dump(),
            }
    finally:
        await database.dispose()


@app.command("provider-set")
def provider_set(
    provider: str = typer.Option(..., help="tmdb or bangumi"),
    api_key: str | None = typer.Option(None, help="TMDB API key"),
    access_token: str | None = typer.Option(None, help="TMDB read access token"),
    token: str | None = typer.Option(None, help="Bangumi token"),
) -> None:
    """Store provider credentials encrypted."""
    try:
        result = asyncio.run(
            _provider_set(provider, api_key, access_token, token)
        )
    except AppError as exc:
        _abort(exc)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, ensure_ascii=False))


async def _provider_set(
    provider: str,
    api_key: str | None,
    access_token: str | None,
    token: str | None,
) -> dict[str, Any]:
    if provider not in {"tmdb", "bangumi"}:
        raise ValueError("provider must be tmdb or bangumi")
    credentials = {
        key: value
        for key, value in {
            "api_key": api_key,
            "access_token": access_token,
            "token": token,
        }.items()
        if value
    }
    if not credentials:
        raise ValueError("至少提供一个凭据参数")
    settings = _settings()
    database, secret = await _prepare(settings)
    try:
        async with database.session_factory() as db:
            row = await db.scalar(
                select(ProviderConfig).where(ProviderConfig.provider == provider)
            )
            encrypted = SecretCipher(secret).encrypt(
                json.dumps(credentials, ensure_ascii=False, sort_keys=True)
            )
            if row is None:
                row = ProviderConfig(provider=provider, enabled=True, credentials_enc=encrypted)
                db.add(row)
            else:
                row.enabled = True
                row.credentials_enc = encrypted
            await db.commit()
            return {"provider": provider, "configured": True}
    finally:
        await database.dispose()


@app.command()
def plan(
    library: str = typer.Option(..., help="Library id"),
    items: str | None = typer.Option(
        None, help="Comma separated top-level item ids"
    ),
) -> None:
    """Generate a change set for identified items."""
    item_ids = (
        [item.strip() for item in items.split(",") if item.strip()]
        if items
        else None
    )
    try:
        result = asyncio.run(_plan_command(library, item_ids))
    except AppError as exc:
        _abort(exc)
    typer.echo(json.dumps(result, ensure_ascii=False))


async def _plan_command(
    library_id: str, item_ids: list[str] | None
) -> dict[str, Any]:
    settings = _settings()
    database, _ = await _prepare(settings)
    try:
        async with database.session_factory() as db:
            changeset = await changeset_service.create_changeset(
                db,
                library_id=library_id,
                item_ids=item_ids,
                public_base_url=settings.public_base_url,
            )
            operations = await changeset_service.get_operations(db, changeset.id)
        changeset_id = changeset.id
        auto_ids = changeset_service.auto_operation_ids(operations)
        auto_apply = "none"
        if changeset.policy == "auto" and auto_ids:
            try:
                async with database.session_factory() as db:
                    _, effective_ids = await changeset_service.begin_apply(
                        db, changeset_id=changeset_id, op_ids=auto_ids
                    )
            except AppError:
                auto_apply = "skipped_busy"
            else:
                manager = ApplyManager(database, settings)
                manager.start_apply(changeset_id, effective_ids)
                while True:
                    async with database.session_factory() as db:
                        current = await db.get(ChangeSet, changeset_id)
                    if current is None or current.status != "applying":
                        break
                    await asyncio.sleep(0.05)
                await manager.wait_for_idle()
                auto_apply = "started"

        async with database.session_factory() as db:
            current = await db.get(ChangeSet, changeset_id)
            operations = await changeset_service.get_operations(db, changeset_id)
        if current is None:
            raise ValueError("变更单不存在")
        return {
            "id": current.id,
            "status": current.status,
            "stats": current.stats_json,
            "auto_apply": auto_apply,
            "operations": [
                {
                    "id": operation.id,
                    "kind": operation.kind,
                    "role": operation.role,
                    "source_path": operation.source_path,
                    "target_path": operation.target_path,
                    "status": operation.status,
                    "error": operation.error,
                }
                for operation in operations
            ],
        }
    finally:
        await database.dispose()


@app.command()
def apply(
    changeset: str = typer.Option(..., help="Change set id"),
    ops: str | None = typer.Option(None, help="Comma separated operation ids"),
) -> None:
    """Apply a planned change set."""
    op_ids = [item.strip() for item in ops.split(",") if item.strip()] if ops else None
    try:
        result = asyncio.run(_execute_changeset(changeset, op_ids, undo=False))
    except AppError as exc:
        _abort(exc)
    typer.echo(json.dumps(result, ensure_ascii=False))
    if result["status"] not in {"applied", "partially_applied"}:
        raise typer.Exit(1)


@app.command()
def undo(
    changeset: str = typer.Option(..., help="Change set id"),
    ops: str | None = typer.Option(None, help="Comma separated operation ids"),
) -> None:
    """Undo an applied change set."""
    op_ids = [item.strip() for item in ops.split(",") if item.strip()] if ops else None
    try:
        result = asyncio.run(_execute_changeset(changeset, op_ids, undo=True))
    except AppError as exc:
        _abort(exc)
    typer.echo(json.dumps(result, ensure_ascii=False))
    if result["status"] != "undone":
        raise typer.Exit(1)


async def _execute_changeset(
    changeset_id: str, op_ids: list[str] | None, *, undo: bool
) -> dict[str, Any]:
    settings = _settings()
    database, _ = await _prepare(settings)
    manager = ApplyManager(database, settings)
    try:
        async with database.session_factory() as db:
            if undo:
                _, effective_ids = await changeset_service.begin_undo(
                    db, changeset_id=changeset_id, op_ids=op_ids
                )
            else:
                _, effective_ids = await changeset_service.begin_apply(
                    db, changeset_id=changeset_id, op_ids=op_ids
                )
        if undo:
            manager.start_undo(changeset_id, effective_ids)
        else:
            manager.start_apply(changeset_id, effective_ids)
        while True:
            async with database.session_factory() as db:
                changeset = await db.get(ChangeSet, changeset_id)
            if changeset is None:
                raise ValueError("变更单不存在")
            if changeset.status not in {"applying", "undoing"}:
                break
            await asyncio.sleep(0.05)
        await manager.wait_for_idle()
        async with database.session_factory() as db:
            operations = await changeset_service.get_operations(db, changeset_id)
        return {
            "id": changeset.id,
            "status": changeset.status,
            "operations": [
                {
                    "id": operation.id,
                    "kind": operation.kind,
                    "status": operation.status,
                    "error": operation.error,
                }
                for operation in operations
            ],
        }
    finally:
        await manager.stop()
        await database.dispose()


@app.command()
def run(
    library: str = typer.Option(..., help="Library id"),
    scan_mode: str = typer.Option("incremental", help="incremental or full"),
    scope: str | None = typer.Option(None, help="Optional scope item id"),
) -> None:
    """Run identification (scan → parse → scrape) for a library."""
    try:
        result = asyncio.run(_run_command(library, scan_mode, scope))
    except AppError as exc:
        _abort(exc)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, ensure_ascii=False))
    if result["status"] != "completed":
        raise typer.Exit(1)


async def _run_command(
    library_id: str, scan_mode: str, scope: str | None
) -> dict[str, Any]:
    if scan_mode not in {"incremental", "full"}:
        raise ValueError("scan_mode must be incremental or full")
    settings = _settings()
    database, secret = await _prepare(settings)
    runner: Runner | None = None
    try:
        async with database.session_factory() as db:
            created = await create_run(
                db,
                library_id=library_id,
                scan_mode=scan_mode,
                scope_item_id=scope,
                max_concurrent_runs=settings.max_concurrent_runs,
            )
            run_id = created.id
        runner = Runner(database, secret=secret, poll_interval=0.2)
        runner.start()
        runner.wake()
        while True:
            async with database.session_factory() as db:
                current = await db.get(Run, run_id)
                if current is None or current.status in TERMINAL_STATUSES:
                    break
            await asyncio.sleep(0.2)
        if current is None:
            raise ValueError("运行记录丢失")
        return {
            "id": current.id,
            "status": current.status,
            "stage": current.stage,
            "stats": current.stats_json,
            "error": current.error,
        }
    finally:
        if runner is not None:
            await runner.stop()
        await database.dispose()


def main() -> None:
    app()


if __name__ == "__main__":
    main()

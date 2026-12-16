"""FastAPI application factory."""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app.api.auth import router as auth_router
from app.api.changesets import router as changesets_router
from app.api.endpoints import router as endpoints_router
from app.api.health import router as health_router
from app.api.host import router as host_router
from app.api.items import router as items_router
from app.api.libraries import router as libraries_router
from app.api.runs import router as runs_router
from app.api.schemas import ApiErrorDTO
from app.api.settings import router as settings_router
from app.api.stream import router as stream_router
from app.core.config import Settings
from app.core.crypto import load_or_create_secret_key
from app.core.errors import AppError, ErrorCode
from app.core.ids import new_id
from app.core.rate_limit import SlidingWindowLimiter
from app.core.secrets import set_secret_key
from app.db.migrate import upgrade_to_head
from app.db.session import Database
from app.services.auth_service import bootstrap_admin
from app.services.backup_service import BackupStore
from app.services.changeset_service import recover_interrupted_changesets
from app.services.naming_service import ensure_default_templates
from app.services.run_service import recover_interrupted_runs
from app.workers.apply_manager import ApplyManager
from app.workers.events import EventBus
from app.workers.runner import Runner
from app.workers.scheduler import SchedulerService

logger = logging.getLogger(__name__)

_HTTP_CODE_MAP = {
    401: ErrorCode.UNAUTHORIZED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    409: ErrorCode.CONFLICT,
    422: ErrorCode.VALIDATION_ERROR,
    429: ErrorCode.RATE_LIMITED,
}


def _request_id(request: Request) -> str:
    current = getattr(request.state, "request_id", None)
    if isinstance(current, str):
        return current
    generated = new_id("req_")
    request.state.request_id = generated
    return generated


def _error_response(
    request: Request,
    *,
    status_code: int,
    code: ErrorCode,
    message: str,
    detail: dict[str, Any] | None = None,
) -> JSONResponse:
    request_id = _request_id(request)
    payload = ApiErrorDTO(
        code=code.value,
        message=message,
        detail=detail,
        request_id=request_id,
    )
    return JSONResponse(
        status_code=status_code,
        content=payload.model_dump(),
        headers={"X-Request-ID": request_id},
    )


def _install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        if exc.http_status >= 500:
            logger.error(
                "application error",
                exc_info=True,
                extra={"event": "error.app", "code": exc.code.value},
            )
        return _error_response(
            request,
            status_code=exc.http_status,
            code=exc.code,
            message=exc.message,
            detail=exc.detail or None,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return _error_response(
            request,
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="请求参数不合法",
            detail={"errors": jsonable_encoder(exc.errors())},
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = _HTTP_CODE_MAP.get(exc.status_code, ErrorCode.INTERNAL_ERROR)
        return _error_response(
            request,
            status_code=exc.status_code,
            code=code,
            message=str(exc.detail),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception(
            "unhandled exception",
            extra={"event": "error.unhandled", "request_id": _request_id(request)},
        )
        return _error_response(
            request,
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="内部错误",
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        for directory in (
            settings.data_dir,
            settings.backups_db_dir,
            settings.backups_files_dir,
            settings.logs_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

        app.state.secret_key = load_or_create_secret_key(
            settings.data_dir, settings.secret_key_value
        )
        set_secret_key(app.state.secret_key)
        await asyncio.to_thread(upgrade_to_head, settings.database_url)
        async with app.state.database.session_factory() as session:
            await bootstrap_admin(
                session, settings.admin_user, settings.admin_password_value
            )
            await recover_interrupted_runs(session)
            await recover_interrupted_changesets(session)
            await ensure_default_templates(session)
        try:
            removed = await BackupStore(
                app.state.database, settings.backups_files_dir
            ).cleanup_orphans()
            if removed:
                logger.info(
                    "removed orphan backup files",
                    extra={
                        "event": "backup.cleanup_orphans",
                        "removed": removed,
                    },
                )
        except Exception:
            logger.warning(
                "backup orphan cleanup failed",
                exc_info=True,
                extra={"event": "backup.cleanup_orphans"},
            )
        apply_manager = ApplyManager(app.state.database, settings)
        app.state.apply_manager = apply_manager
        runner = Runner(
            app.state.database, secret=app.state.secret_key, events=app.state.events
        )
        app.state.runner = runner
        runner.start()
        scheduler = SchedulerService(
            app.state.database,
            runner=runner,
            apply_manager=apply_manager,
            settings=settings,
        )
        app.state.scheduler = scheduler
        await scheduler.start()
        app.state.worker_status = "idle"
        try:
            yield
        finally:
            await scheduler.stop()
            await runner.stop()
            await app.state.apply_manager.stop()
            app.state.worker_status = "stopped"
            await app.state.database.dispose()

    app = FastAPI(title="MediaSpider", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.version = __version__
    app.state.database = Database(settings.database_url, settings.db_busy_timeout_ms)
    app.state.worker_status = "stopped"
    app.state.runner = None
    app.state.apply_manager = None
    app.state.scheduler = None
    app.state.events = EventBus()
    app.state.login_limiter = SlidingWindowLimiter(limit=5, window_seconds=60.0)

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.request_id = new_id("req_")
        response = await call_next(request)
        response.headers.setdefault("X-Request-ID", request.state.request_id)
        return response

    _install_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(host_router)
    app.include_router(endpoints_router)
    app.include_router(libraries_router)
    app.include_router(runs_router)
    app.include_router(items_router)
    app.include_router(settings_router)
    app.include_router(changesets_router)
    app.include_router(stream_router)

    index = settings.static_dir / "index.html"
    if index.is_file():
        assets = settings.static_dir / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")
        static_root = settings.static_dir.resolve()

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa_fallback(full_path: str) -> FileResponse:
            if full_path == "api" or full_path.startswith("api/"):
                raise StarletteHTTPException(status_code=404)
            candidate = (settings.static_dir / full_path).resolve()
            if (
                full_path
                and candidate.is_file()
                and candidate.is_relative_to(static_root)
            ):
                return FileResponse(candidate)
            return FileResponse(index)

    return app


app = create_app()

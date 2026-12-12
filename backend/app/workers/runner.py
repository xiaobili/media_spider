"""Single-process asyncio worker consuming queued runs."""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Mapping

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import SecretCipher
from app.core.time import utc_now_iso
from app.db.models import Endpoint, Library, MediaItem, Run, RunLog
from app.db.session import Database
from app.domain.enums import ItemKind, ItemStatus, RunKind, RunStage, RunStatus
from app.pipeline.scraper import ScrapeOutcome, Scraper
from app.providers.base import ScrapeProvider
from app.providers.registry import build_providers
from app.services import notification_service
from app.services.run_service import default_stats
from app.services.scan_service import ScanService
from app.workers.events import EventBus

logger = logging.getLogger(__name__)

ProviderFactory = Callable[[AsyncSession], Awaitable[Mapping[str, ScrapeProvider]]]


class Runner:
    def __init__(
        self,
        database: Database,
        *,
        secret: str,
        provider_factory: ProviderFactory | None = None,
        events: EventBus | None = None,
        poll_interval: float = 1.0,
    ) -> None:
        self.database = database
        self.secret = secret
        self.provider_factory = provider_factory
        self.events = events
        self.poll_interval = poll_interval
        self.status = "stopped"
        self.current_run_id: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._cancel_requested: set[str] = set()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())
            self.status = "idle"

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._task is not None:
            await self._task
            self._task = None
        self.status = "stopped"

    def wake(self) -> None:
        self._wake.set()

    def request_cancel(self, run_id: str) -> None:
        self._cancel_requested.add(run_id)
        self._wake.set()

    async def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            run_id = await self._claim_next()
            if run_id is None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=self.poll_interval)
                continue
            await self._execute(run_id)
        self.status = "stopped"

    async def _claim_next(self) -> str | None:
        async with self.database.session_factory() as db:
            run = await db.scalar(
                select(Run)
                .where(Run.status == RunStatus.QUEUED.value)
                .order_by(Run.created_at)
                .limit(1)
            )
            if run is None:
                return None
            run.status = RunStatus.RUNNING.value
            run.started_at = utc_now_iso()
            run.stage = RunStage.SCAN.value
            await db.commit()
            return run.id

    def _stop_reason(self, run_id: str) -> RunStatus | None:
        if run_id in self._cancel_requested:
            self._cancel_requested.discard(run_id)
            return RunStatus.CANCELLED
        if self._stop.is_set():
            return RunStatus.INTERRUPTED
        return None

    async def _execute(self, run_id: str) -> None:
        self.status = "running"
        self.current_run_id = run_id
        providers: Mapping[str, ScrapeProvider] = {}
        try:
            async with self.database.session_factory() as db:
                run = await db.get(Run, run_id)
                if run is None:
                    return
                library = await db.get(Library, run.library_id)
                endpoint = (
                    await db.get(Endpoint, library.endpoint_id) if library is not None else None
                )
                if library is None or endpoint is None:
                    await self._finish(
                        db, run, RunStatus.FAILED, error="媒体库或端点不存在"
                    )
                    return

                if run.kind == RunKind.RESCRAPE.value:
                    await self._log(db, run_id, "info", "重新刮削开始")
                    await db.commit()
                    await self._execute_rescrape(db, run, library)
                    return

                await self._log(db, run_id, "info", "识别运行开始")
                await db.commit()

                stats = default_stats()
                scan_stats = await ScanService(db).execute(run, library, endpoint)
                for key, value in scan_stats.as_dict().items():
                    stats[key] = value
                run.stats_json = dict(stats)
                run.stage = RunStage.PARSE.value
                if self.events is not None:
                    self.events.publish_progress(
                        run_id,
                        "parse",
                        stats["processed"],
                        max(stats["scanned"], 1),
                        dict(stats),
                    )
                await self._log(
                    db,
                    run_id,
                    "info",
                    "扫描与解析完成",
                    {
                        "scanned": stats["scanned"],
                        "processed": stats["processed"],
                        "missing": stats["missing"],
                        "merged": stats["merged"],
                    },
                )
                await db.commit()

                reason = self._stop_reason(run_id)
                if reason is not None:
                    await self._finish(db, run, reason)
                    return

                providers = await self._build_providers(db)
                run.stage = RunStage.SCRAPE.value
                await db.commit()

                targets = await self._scrape_targets(db, run, library)
                scraper = Scraper(db, providers)
                for index, target in enumerate(targets, start=1):
                    reason = self._stop_reason(run_id)
                    if reason is not None:
                        await self._finish(db, run, reason)
                        return
                    outcome = await scraper.scrape_item(target, library)
                    self._count_outcome(stats, outcome)
                    run.stats_json = dict(stats)
                    if self.events is not None:
                        self.events.publish_progress(
                            run_id, "scrape", index, len(targets), dict(stats)
                        )
                    await self._log(
                        db,
                        run_id,
                        "info",
                        f"刮削 {target.source_path}",
                        {
                            "status": outcome.status.value,
                            "confidence": outcome.confidence,
                            "provider": outcome.provider,
                            "message": outcome.message,
                        },
                    )
                    await db.commit()

                run.stage = RunStage.DONE.value
                run.status = RunStatus.COMPLETED.value
                run.finished_at = utc_now_iso()
                run.error = None
                await self._log(
                    db,
                    run_id,
                    "info",
                    "识别运行完成",
                    {"matched": stats["matched"], "needs_review": stats["needs_review"]},
                )
                await db.commit()
                if self.events is not None:
                    self.events.publish_done(
                        run_id,
                        {"status": run.status, "stats": dict(stats), "error": None},
                    )
                await notification_service.notify(
                    self.database,
                    "run.completed",
                    {
                        "library_id": run.library_id,
                        "run_id": run.id,
                        "status": run.status,
                        "stats": dict(stats),
                    },
                )
        except Exception as exc:
            logger.exception("run failed", extra={"event": "run.failed", "run_id": run_id})
            await self._fail(run_id, exc)
        finally:
            await self._close_providers(providers)
            self.status = "idle"
            self.current_run_id = None
            self.wake()

    @staticmethod
    def _count_outcome(stats: dict[str, int], outcome: ScrapeOutcome) -> None:
        if outcome.status is ItemStatus.MATCHED:
            stats["matched"] += 1
        elif outcome.status is ItemStatus.NEEDS_REVIEW:
            stats["needs_review"] += 1
        elif outcome.status is ItemStatus.REJECTED:
            stats["rejected"] += 1

    async def _execute_rescrape(
        self, db: AsyncSession, run: Run, library: Library
    ) -> None:
        stats = default_stats()
        targets = await self._scrape_targets(db, run, library)
        stats["processed"] = 1 if targets else 0
        run.stage = RunStage.SCRAPE.value
        run.stats_json = dict(stats)
        await db.commit()

        providers = await self._build_providers(db, force_refresh=True)
        try:
            scraper = Scraper(db, providers)
            for index, target in enumerate(targets, start=1):
                reason = self._stop_reason(run.id)
                if reason is not None:
                    await self._finish(db, run, reason)
                    return
                outcome = await scraper.scrape_item(target, library)
                self._count_outcome(stats, outcome)
                run.stats_json = dict(stats)
                if self.events is not None:
                    self.events.publish_progress(
                        run.id, "scrape", index, len(targets), dict(stats)
                    )
                await self._log(
                    db,
                    run.id,
                    "info",
                    f"重新刮削 {target.source_path}",
                    {
                        "status": outcome.status.value,
                        "confidence": outcome.confidence,
                        "provider": outcome.provider,
                        "message": outcome.message,
                    },
                )
                await db.commit()
        finally:
            await self._close_providers(providers)

        run.stage = RunStage.DONE.value
        run.status = RunStatus.COMPLETED.value
        run.finished_at = utc_now_iso()
        run.error = None
        await self._log(
            db,
            run.id,
            "info",
            "重新刮削完成",
            {
                "matched": stats["matched"],
                "needs_review": stats["needs_review"],
                "rejected": stats["rejected"],
            },
        )
        await db.commit()
        if self.events is not None:
            self.events.publish_done(
                run.id,
                {"status": run.status, "stats": dict(stats), "error": None},
            )
        await notification_service.notify(
            self.database,
            "run.completed",
            {
                "library_id": run.library_id,
                "run_id": run.id,
                "status": run.status,
                "stats": dict(stats),
            },
        )

    async def _scrape_targets(
        self, db: AsyncSession, run: Run, library: Library
    ) -> list[MediaItem]:
        if run.scope_item_id:
            item = await db.get(MediaItem, run.scope_item_id)
            if item is None or item.kind not in (ItemKind.MOVIE.value, ItemKind.TV.value):
                return []
            return [item]

        statuses = [
            ItemStatus.PARSED.value,
            ItemStatus.NEEDS_REVIEW.value,
            ItemStatus.FAILED.value,
        ]
        if run.scan_mode == "full":
            statuses.append(ItemStatus.MATCHED.value)
        return list(
            await db.scalars(
                select(MediaItem)
                .where(
                    MediaItem.library_id == library.id,
                    MediaItem.kind.in_([ItemKind.MOVIE.value, ItemKind.TV.value]),
                    MediaItem.status.in_(statuses),
                )
                .order_by(MediaItem.source_path)
            )
        )

    async def _build_providers(
        self, db: AsyncSession, *, force_refresh: bool = False
    ) -> Mapping[str, ScrapeProvider]:
        if self.provider_factory is not None:
            return await self.provider_factory(db)
        if not self.secret:
            return {}
        try:
            return await build_providers(
                self.database, SecretCipher(self.secret), force_refresh=force_refresh
            )
        except Exception:
            logger.exception("failed to build providers", extra={"event": "provider.build"})
            return {}

    async def _close_providers(self, providers: Mapping[str, ScrapeProvider]) -> None:
        for provider in providers.values():
            close = getattr(provider, "aclose", None)
            if close is not None:
                try:
                    await close()
                except Exception:
                    logger.exception("failed to close provider", extra={"event": "provider.close"})

    async def _log(
        self,
        db: AsyncSession,
        run_id: str,
        level: str,
        message: str,
        context: dict[str, object] | None = None,
    ) -> None:
        log = RunLog(
            run_id=run_id,
            level=level,
            message=message,
            context_json=dict(context or {}),
        )
        db.add(log)
        await db.flush()
        if self.events is not None:
            self.events.publish_log(run_id, log)

    async def _finish(
        self,
        db: AsyncSession,
        run: Run,
        status: RunStatus,
        *,
        error: str | None = None,
    ) -> None:
        run.status = status.value
        run.finished_at = utc_now_iso()
        if error is not None:
            run.error = error
        level = "warn" if status is not RunStatus.COMPLETED else "info"
        await self._log(db, run.id, level, f"运行结束：{status.value}")
        await db.commit()
        if self.events is not None:
            self.events.publish_done(
                run.id,
                {
                    "status": run.status,
                    "stats": dict(run.stats_json or {}),
                },
            )
        if status is RunStatus.FAILED:
            await notification_service.notify(
                self.database,
                "run.failed",
                {
                    "library_id": run.library_id,
                    "run_id": run.id,
                    "status": run.status,
                    "stats": dict(run.stats_json or {}),
                },
            )

    async def _fail(self, run_id: str, exc: Exception) -> None:
        try:
            async with self.database.session_factory() as db:
                run = await db.get(Run, run_id)
                if run is None:
                    return
                run.status = RunStatus.FAILED.value
                run.finished_at = utc_now_iso()
                run.error = str(exc) or exc.__class__.__name__
                await self._log(
                    db,
                    run_id,
                    "error",
                    f"运行失败：{run.error}",
                )
                await db.commit()
                if self.events is not None:
                    self.events.publish_done(
                        run_id,
                        {
                            "status": run.status,
                            "stats": dict(run.stats_json or {}),
                            "error": run.error,
                        },
                    )
                await notification_service.notify(
                    self.database,
                    "run.failed",
                    {
                        "library_id": run.library_id,
                        "run_id": run.id,
                        "status": run.status,
                        "stats": dict(run.stats_json or {}),
                    },
                )
        except Exception:
            logger.exception("failed to mark run failed", extra={"event": "run.fail.persist"})

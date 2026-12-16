"""SQLAlchemy models mirroring the DDL in ``docs/backend-design.md`` §6.4."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    desc,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.ids import new_id
from app.core.time import utc_now_iso
from app.db.base import Base


def _id(prefix: str) -> Callable[[], str]:
    return lambda: new_id(prefix)


ITEM_STATUSES = (
    "'discovered','parsed','matched','planned','applied',"
    "'needs_review','rejected','ignored','failed','missing'"
)
OP_STATUSES = "'pending','running','applied','failed','skipped','undone'"


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("usr_"))
    username: Mapped[str] = mapped_column(Text, unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    updated_at: Mapped[str] = mapped_column(Text, default=utc_now_iso, onupdate=utc_now_iso)


class SessionRow(Base):
    __tablename__ = "sessions"
    __table_args__ = (Index("idx_sessions_expires", "expires_at"),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    csrf_token: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    last_seen_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    expires_at: Mapped[str] = mapped_column(Text)


class Endpoint(Base):
    __tablename__ = "endpoints"
    __table_args__ = (
        CheckConstraint("kind IN ('openlist','local')", name="ck_endpoints_kind"),
        CheckConstraint(
            "kind <> 'openlist' OR base_url IS NOT NULL", name="ck_endpoints_base_url"
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("ep_"))
    name: Mapped[str] = mapped_column(Text, unique=True)
    kind: Mapped[str] = mapped_column(Text)
    base_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    root_path: Mapped[str] = mapped_column(Text, default="/")
    credentials_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    capabilities_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    capabilities_checked_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    updated_at: Mapped[str] = mapped_column(Text, default=utc_now_iso, onupdate=utc_now_iso)


class NamingTemplate(Base):
    __tablename__ = "naming_templates"
    __table_args__ = (
        CheckConstraint("media_type IN ('movie','tv','anime')", name="ck_templates_media_type"),
        Index(
            "uq_naming_default",
            "media_type",
            unique=True,
            sqlite_where=text("is_default = 1"),
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("tpl_"))
    name: Mapped[str] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(Text)
    template: Mapped[str] = mapped_column(Text)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    updated_at: Mapped[str] = mapped_column(Text, default=utc_now_iso, onupdate=utc_now_iso)


class Library(Base):
    __tablename__ = "libraries"
    __table_args__ = (
        CheckConstraint("media_type IN ('movie','tv','anime')", name="ck_libraries_media_type"),
        CheckConstraint(
            "apply_policy IN ('review_all','auto')", name="ck_libraries_apply_policy"
        ),
        CheckConstraint("auto_threshold >= review_threshold", name="ck_libraries_thresholds"),
        CheckConstraint(
            "write_concurrency BETWEEN 1 AND 16", name="ck_libraries_write_concurrency"
        ),
        Index("idx_libraries_endpoint", "endpoint_id"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("lib_"))
    name: Mapped[str] = mapped_column(Text)
    endpoint_id: Mapped[str] = mapped_column(ForeignKey("endpoints.id", ondelete="RESTRICT"))
    root_path: Mapped[str] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(Text)
    naming_template_id: Mapped[str | None] = mapped_column(
        ForeignKey("naming_templates.id", ondelete="SET NULL"), nullable=True
    )
    provider_priority_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    apply_policy: Mapped[str] = mapped_column(Text, default="review_all")
    auto_threshold: Mapped[int] = mapped_column(Integer, default=90)
    review_threshold: Mapped[int] = mapped_column(Integer, default=60)
    write_concurrency: Mapped[int] = mapped_column(Integer, default=4)
    scan_options_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    strm_options_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    schedule_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    updated_at: Mapped[str] = mapped_column(Text, default=utc_now_iso, onupdate=utc_now_iso)


class ProviderConfig(Base):
    __tablename__ = "provider_configs"
    __table_args__ = (
        CheckConstraint("provider IN ('tmdb','bangumi')", name="ck_provider_configs_provider"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("prov_"))
    provider: Mapped[str] = mapped_column(Text, unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    credentials_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    options_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[str] = mapped_column(Text, default=utc_now_iso, onupdate=utc_now_iso)


class ProviderCache(Base):
    __tablename__ = "provider_cache"
    __table_args__ = (
        CheckConstraint("provider IN ('tmdb','bangumi')", name="ck_provider_cache_provider"),
        CheckConstraint(
            "cache_kind IN ('search_movie','search_tv','search_anime','detail_movie',"
            "'detail_tv','detail_anime','season','episodes')",
            name="ck_provider_cache_kind",
        ),
        UniqueConstraint("provider", "cache_kind", "query_hash", name="uq_provider_cache_key"),
        Index("idx_provider_cache_expires", "expires_at"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("pc_"))
    provider: Mapped[str] = mapped_column(Text)
    cache_kind: Mapped[str] = mapped_column(Text)
    query_hash: Mapped[str] = mapped_column(Text)
    payload_json: Mapped[Any] = mapped_column(JSON, default=dict)
    fetched_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    expires_at: Mapped[str] = mapped_column(Text)


class MediaItem(Base):
    __tablename__ = "media_items"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('movie','tv','season','episode')", name="ck_items_kind"
        ),
        CheckConstraint(f"status IN ({ITEM_STATUSES})", name="ck_items_status"),
        CheckConstraint(
            "confidence IS NULL OR confidence BETWEEN 0 AND 100",
            name="ck_items_confidence",
        ),
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_items_parent_self"),
        Index("idx_items_library_status", "library_id", "status"),
        Index("idx_items_parent", "parent_id"),
        Index("idx_items_fingerprint", "fingerprint"),
        Index(
            "uq_items_live_path",
            "library_id",
            "source_path",
            unique=True,
            sqlite_where=text("status <> 'missing'"),
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("item_"))
    library_id: Mapped[str] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"))
    parent_id: Mapped[str | None] = mapped_column(
        ForeignKey("media_items.id", ondelete="CASCADE"), nullable=True
    )
    kind: Mapped[str] = mapped_column(Text)
    source_path: Mapped[str] = mapped_column(Text)
    parsed_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    season: Mapped[int | None] = mapped_column(Integer, nullable=True)
    episode_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    episode_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fingerprint: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text)
    status_before_ignore: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    match_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    match_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    updated_at: Mapped[str] = mapped_column(Text, default=utc_now_iso, onupdate=utc_now_iso)


class MediaFile(Base):
    __tablename__ = "media_files"
    __table_args__ = (
        CheckConstraint(
            "role IN ('video','subtitle','nfo','poster','fanart','strm','other')",
            name="ck_files_role",
        ),
        UniqueConstraint("item_id", "path", name="uq_files_item_path"),
        Index("idx_files_item", "item_id"),
        Index("idx_files_path", "path"),
        Index("idx_files_missing", "missing_since"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("file_"))
    item_id: Mapped[str] = mapped_column(ForeignKey("media_items.id", ondelete="CASCADE"))
    path: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)
    size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mtime_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_seen_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    missing_since: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    updated_at: Mapped[str] = mapped_column(Text, default=utc_now_iso, onupdate=utc_now_iso)


class Candidate(Base):
    __tablename__ = "candidates"
    __table_args__ = (
        CheckConstraint("score BETWEEN 0 AND 100", name="ck_candidates_score"),
        UniqueConstraint(
            "item_id", "provider", "provider_id", name="uq_candidates_provider"
        ),
        Index("idx_candidates_item_score", "item_id", desc("score")),
        Index(
            "uq_candidates_selected",
            "item_id",
            unique=True,
            sqlite_where=text("selected = 1"),
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("cand_"))
    item_id: Mapped[str] = mapped_column(ForeignKey("media_items.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(Text)
    provider_id: Mapped[str] = mapped_column(Text)
    score: Mapped[int] = mapped_column(Integer)
    feature_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    selected: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (
        CheckConstraint("scan_mode IN ('incremental','full')", name="ck_runs_scan_mode"),
        CheckConstraint(
            "status IN ('queued','running','completed','failed','cancelled','interrupted')",
            name="ck_runs_status",
        ),
        CheckConstraint(
            "stage IS NULL OR stage IN ('scan','parse','scrape','done')", name="ck_runs_stage"
        ),
        Index("idx_runs_library_created", "library_id", desc("created_at")),
        Index("idx_runs_status", "status"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("run_"))
    library_id: Mapped[str] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(Text, default="identify")
    scan_mode: Mapped[str] = mapped_column(Text, default="incremental")
    scope_item_id: Mapped[str | None] = mapped_column(
        ForeignKey("media_items.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(Text)
    stage: Mapped[str | None] = mapped_column(Text, nullable=True)
    stats_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    started_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    finished_at: Mapped[str | None] = mapped_column(Text, nullable=True)


class RunLog(Base):
    __tablename__ = "run_logs"
    __table_args__ = (
        CheckConstraint(
            "level IN ('debug','info','warn','error')", name="ck_run_logs_level"
        ),
        Index("idx_run_logs_run_created", "run_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("log_"))
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    level: Mapped[str] = mapped_column(Text)
    message: Mapped[str] = mapped_column(Text)
    context_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)


class ChangeSet(Base):
    __tablename__ = "change_sets"
    __table_args__ = (
        CheckConstraint(
            "status IN ('planned','applying','partially_applied','applied','undone','failed')",
            name="ck_change_sets_status",
        ),
        CheckConstraint("policy IN ('review_all','auto')", name="ck_change_sets_policy"),
        Index("idx_changesets_library_created", "library_id", desc("created_at")),
        Index("idx_changesets_status", "status"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("cs_"))
    library_id: Mapped[str] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(Text)
    policy: Mapped[str] = mapped_column(Text)
    stats_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    applied_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    undone_at: Mapped[str | None] = mapped_column(Text, nullable=True)


class ChangeOp(Base):
    __tablename__ = "change_ops"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('mkdir','rename','move','upload','write_text')", name="ck_change_ops_kind"
        ),
        CheckConstraint(f"status IN ({OP_STATUSES})", name="ck_change_ops_status"),
        CheckConstraint(
            "confidence IS NULL OR confidence BETWEEN 0 AND 100",
            name="ck_change_ops_confidence",
        ),
        Index("idx_ops_changeset_status", "changeset_id", "status"),
        Index("idx_ops_item", "item_id"),
        Index("idx_ops_kind_status_applied", "kind", "status", "applied_at"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("op_"))
    changeset_id: Mapped[str] = mapped_column(
        ForeignKey("change_sets.id", ondelete="CASCADE")
    )
    item_id: Mapped[str | None] = mapped_column(
        ForeignKey("media_items.id", ondelete="SET NULL"), nullable=True
    )
    kind: Mapped[str] = mapped_column(Text)
    role: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    inverse_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    confidence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(Text, default="pending")
    content_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    updated_at: Mapped[str] = mapped_column(Text, default=utc_now_iso, onupdate=utc_now_iso)
    applied_at: Mapped[str | None] = mapped_column(Text, nullable=True)


class TargetArtifact(Base):
    __tablename__ = "target_artifacts"
    __table_args__ = (
        Index("idx_artifacts_endpoint_root", "endpoint_id", "target_root"),
    )

    endpoint_id: Mapped[str] = mapped_column(Text, primary_key=True)
    target_root: Mapped[str] = mapped_column(Text, primary_key=True)
    path: Mapped[str] = mapped_column(Text, primary_key=True)
    content_sha256: Mapped[str] = mapped_column(Text)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mtime_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_op_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_changeset_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[str] = mapped_column(Text, default=utc_now_iso, onupdate=utc_now_iso)


class Override(Base):
    __tablename__ = "overrides"
    __table_args__ = (
        UniqueConstraint("library_id", "fingerprint", name="uq_overrides_library_fingerprint"),
        CheckConstraint("provider IN ('tmdb','bangumi')", name="ck_overrides_provider"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("ovr_"))
    library_id: Mapped[str] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"))
    fingerprint: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    provider_id: Mapped[str] = mapped_column(Text)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    updated_at: Mapped[str] = mapped_column(Text, default=utc_now_iso, onupdate=utc_now_iso)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value_json: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[str] = mapped_column(Text, default=utc_now_iso, onupdate=utc_now_iso)


class Backup(Base):
    __tablename__ = "backups"
    __table_args__ = (
        Index("idx_backups_expires", "expires_at"),
        Index("idx_backups_op", "op_id"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True, default=_id("bak_"))
    op_id: Mapped[str | None] = mapped_column(
        ForeignKey("change_ops.id", ondelete="SET NULL"), nullable=True
    )
    original_path: Mapped[str] = mapped_column(Text)
    backup_path: Mapped[str] = mapped_column(Text)
    size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now_iso)
    expires_at: Mapped[str | None] = mapped_column(Text, nullable=True)

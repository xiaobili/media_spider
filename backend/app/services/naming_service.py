"""Naming template persistence and default seeding."""

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.db.models import Library, NamingTemplate
from app.domain.enums import MediaType
from app.domain.naming import (
    DEFAULT_TEMPLATE_NAMES,
    DEFAULT_TEMPLATES,
    NamingError,
    validate_template,
)


@dataclass(frozen=True, slots=True)
class TemplateInput:
    name: str
    media_type: MediaType
    template: str
    is_default: bool = False
    id: str | None = None


async def ensure_default_templates(db: AsyncSession) -> None:
    created = False
    for media_type, template in DEFAULT_TEMPLATES.items():
        existing = await db.scalar(
            select(NamingTemplate).where(
                NamingTemplate.media_type == media_type.value,
                NamingTemplate.is_default.is_(True),
            )
        )
        if existing is None:
            db.add(
                NamingTemplate(
                    name=DEFAULT_TEMPLATE_NAMES[media_type],
                    media_type=media_type.value,
                    template=template,
                    is_default=True,
                )
            )
            created = True
    if created:
        await db.commit()


async def list_templates(db: AsyncSession) -> list[NamingTemplate]:
    return list(
        await db.scalars(
            select(NamingTemplate).order_by(
                NamingTemplate.media_type, NamingTemplate.created_at, NamingTemplate.name
            )
        )
    )


async def upsert_templates(
    db: AsyncSession, inputs: Sequence[TemplateInput]
) -> list[NamingTemplate]:
    touched: set[str] = set()
    for item in inputs:
        try:
            validate_template(item.template)
        except NamingError as exc:
            raise ValidationError(str(exc)) from exc

        if item.id is not None:
            row = await db.get(NamingTemplate, item.id)
            if row is None:
                raise NotFoundError("命名模板不存在")
        else:
            row = NamingTemplate(
                name=item.name,
                media_type=item.media_type.value,
                template=item.template,
                is_default=False,
            )
            db.add(row)
            await db.flush()

        row.name = item.name
        row.media_type = item.media_type.value
        row.template = item.template
        touched.add(item.media_type.value)
        if item.is_default:
            await db.execute(
                update(NamingTemplate)
                .where(
                    NamingTemplate.media_type == item.media_type.value,
                    NamingTemplate.id != row.id,
                )
                .values(is_default=False)
            )
            row.is_default = True

    await db.flush()
    for media_type in touched:
        has_default = await db.scalar(
            select(NamingTemplate).where(
                NamingTemplate.media_type == media_type,
                NamingTemplate.is_default.is_(True),
            )
        )
        if has_default is None:
            first = await db.scalar(
                select(NamingTemplate)
                .where(NamingTemplate.media_type == media_type)
                .order_by(NamingTemplate.created_at, NamingTemplate.id)
                .limit(1)
            )
            if first is not None:
                first.is_default = True

    await db.commit()
    return await list_templates(db)


async def delete_template(db: AsyncSession, template_id: str) -> None:
    row = await db.get(NamingTemplate, template_id)
    if row is None:
        raise NotFoundError("命名模板不存在")

    replacement: NamingTemplate | None = None
    if row.is_default:
        replacement = await db.scalar(
            select(NamingTemplate)
            .where(
                NamingTemplate.media_type == row.media_type,
                NamingTemplate.id != row.id,
            )
            .order_by(NamingTemplate.created_at, NamingTemplate.id)
            .limit(1)
        )
        if replacement is None:
            raise ConflictError("每种媒体类型至少保留一个命名模板")

    await db.delete(row)
    await db.flush()
    if replacement is not None:
        replacement.is_default = True
    await db.commit()


async def resolve_template(
    db: AsyncSession, library: Library, media_type: MediaType | None = None
) -> str:
    target_type = media_type or MediaType(library.media_type)
    if library.naming_template_id:
        row = await db.get(NamingTemplate, library.naming_template_id)
        if row is not None and row.media_type == target_type.value:
            return row.template
    default = await db.scalar(
        select(NamingTemplate).where(
            NamingTemplate.media_type == target_type.value,
            NamingTemplate.is_default.is_(True),
        )
    )
    if default is not None:
        return default.template
    return DEFAULT_TEMPLATES[target_type]

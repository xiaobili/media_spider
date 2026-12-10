"""Signed playback redirect endpoint (M4 Task 4, design §7.10 / §8.7)."""

from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session
from app.services.playback_service import resolve_playback_url, verify_token

router = APIRouter(tags=["stream"])


@router.get(
    "/api/stream/{token}",
    status_code=302,
    response_class=RedirectResponse,
    summary="Redirect a signed STRM playback token to the current URL",
)
async def stream_redirect(
    token: str, db: AsyncSession = Depends(get_db_session)
) -> RedirectResponse:
    claims = verify_token(token)
    url = await resolve_playback_url(db, claims.endpoint_id, claims.logical_path)
    return RedirectResponse(
        url, status_code=302, headers={"Cache-Control": "no-store"}
    )

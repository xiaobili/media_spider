"""Host filesystem browsing for local endpoint mount points."""

from fastapi import APIRouter, Depends, Query

from app.api.deps import AuthContext, require_csrf, require_user
from app.api.schemas import (
    HostMkdirDTO,
    HostMkdirResultDTO,
    PathBrowseDTO,
    PathEntryDTO,
)
from app.services import path_browse_service

router = APIRouter(prefix="/api/host", tags=["host"])


@router.get("/browse", response_model=PathBrowseDTO)
async def browse_host_directories(
    path: str = Query(default="/"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=200, ge=1, le=1000),
    context: AuthContext = Depends(require_user),
) -> PathBrowseDTO:
    result = await path_browse_service.browse_host(path, page, page_size)
    return PathBrowseDTO(
        path=result.path,
        parent=result.parent,
        entries=[PathEntryDTO(name=entry.name, path=entry.path) for entry in result.entries],
        page=result.page,
        page_size=result.page_size,
        total=result.total,
    )


@router.post("/mkdir", response_model=HostMkdirResultDTO)
async def mkdir_host_directory(
    payload: HostMkdirDTO,
    context: AuthContext = Depends(require_csrf),
) -> HostMkdirResultDTO:
    """Create one directory on the server host for local mount points."""
    path = await path_browse_service.mkdir_host(payload.path)
    return HostMkdirResultDTO(path=path)

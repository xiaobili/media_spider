"""Authentication endpoints: setup, login, logout, current user."""

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, get_db_session, get_settings, require_csrf, require_user
from app.api.schemas import (
    AuthSessionDTO,
    LoginRequestDTO,
    MeDTO,
    SetupRequestDTO,
    UserDTO,
)
from app.core.config import Settings
from app.core.errors import AppError, ConflictError, ErrorCode, UnauthorizedError
from app.core.rate_limit import SlidingWindowLimiter
from app.services import auth_service
from app.services.auth_service import SESSION_COOKIE

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _is_secure(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    forwarded = request.headers.get("x-forwarded-proto", "")
    return forwarded.split(",")[0].strip().lower() == "https"


def _set_session_cookie(
    request: Request, response: Response, token: str, session_days: int
) -> None:
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=session_days * 86_400,
        httponly=True,
        samesite="lax",
        secure=_is_secure(request),
        path="/",
    )


def _session_dto(user_id: str, username: str, csrf_token: str, expires_at: str) -> AuthSessionDTO:
    return AuthSessionDTO(
        user=UserDTO(id=user_id, username=username),
        csrf_token=csrf_token,
        expires_at=expires_at,
    )


@router.post("/setup", response_model=AuthSessionDTO, status_code=201)
async def setup(
    payload: SetupRequestDTO,
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db_session),
) -> AuthSessionDTO:
    if not await auth_service.needs_setup(db):
        raise ConflictError("管理员已存在")

    user = await auth_service.create_user(db, payload.username, payload.password)
    session, raw_token, csrf_token = await auth_service.create_session(
        db, user, settings.session_days
    )
    _set_session_cookie(request, response, raw_token, settings.session_days)
    return _session_dto(user.id, user.username, csrf_token, session.expires_at)


@router.post("/login", response_model=AuthSessionDTO)
async def login(
    payload: LoginRequestDTO,
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db_session),
) -> AuthSessionDTO:
    limiter: SlidingWindowLimiter = request.app.state.login_limiter
    client_key = request.client.host if request.client else "unknown"
    if not limiter.allow(client_key):
        raise AppError(code=ErrorCode.RATE_LIMITED, message="登录尝试过于频繁")

    user = await auth_service.get_user_by_username(db, payload.username)
    if user is None or not auth_service.verify_login(user, payload.password):
        raise UnauthorizedError("用户名或密码错误")

    limiter.reset(client_key)
    session, raw_token, csrf_token = await auth_service.create_session(
        db, user, settings.session_days
    )
    _set_session_cookie(request, response, raw_token, settings.session_days)
    return _session_dto(user.id, user.username, csrf_token, session.expires_at)


@router.post("/logout", status_code=204)
async def logout(
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    await auth_service.delete_session(db, context.session.id)
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@router.get("/me", response_model=MeDTO)
async def me(
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> MeDTO:
    return MeDTO(
        user=UserDTO(id=context.user.id, username=context.user.username),
        csrf_token=context.csrf_token,
        expires_at=context.session.expires_at,
        needs_setup=await auth_service.needs_setup(db),
    )

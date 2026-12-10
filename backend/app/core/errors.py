"""Error codes, HTTP mapping and the application exception hierarchy."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final


class ErrorCode(StrEnum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    UNAUTHORIZED = "UNAUTHORIZED"
    FORBIDDEN = "FORBIDDEN"
    CSRF_INVALID = "CSRF_INVALID"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    RUN_ACTIVE = "RUN_ACTIVE"
    LIBRARY_BUSY = "LIBRARY_BUSY"
    RUN_NOT_CANCELLABLE = "RUN_NOT_CANCELLABLE"
    RUN_STATE_INVALID = "RUN_STATE_INVALID"
    CHANGESET_STATE_INVALID = "CHANGESET_STATE_INVALID"
    NO_CHANGES = "NO_CHANGES"
    PREFLIGHT_FAILED = "PREFLIGHT_FAILED"
    PATH_OUTSIDE_ROOT = "PATH_OUTSIDE_ROOT"
    PATH_CONFLICT = "PATH_CONFLICT"
    ENDPOINT_UNREACHABLE = "ENDPOINT_UNREACHABLE"
    ENDPOINT_AUTH_FAILED = "ENDPOINT_AUTH_FAILED"
    ENDPOINT_UNSUPPORTED = "ENDPOINT_UNSUPPORTED"
    PROVIDER_RATE_LIMITED = "PROVIDER_RATE_LIMITED"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    PROVIDER_AUTH_FAILED = "PROVIDER_AUTH_FAILED"
    UPLOAD_VERIFY_FAILED = "UPLOAD_VERIFY_FAILED"
    CONSISTENCY_TIMEOUT = "CONSISTENCY_TIMEOUT"
    SECRET_KEY_MISSING = "SECRET_KEY_MISSING"
    RATE_LIMITED = "RATE_LIMITED"
    PLAYBACK_TOKEN_INVALID = "PLAYBACK_TOKEN_INVALID"
    PLAYBACK_TOKEN_EXPIRED = "PLAYBACK_TOKEN_EXPIRED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


@dataclass(frozen=True, slots=True)
class ErrorSpec:
    http_status: int
    retryable: bool


ERROR_SPECS: Final[dict[ErrorCode, ErrorSpec]] = {
    ErrorCode.VALIDATION_ERROR: ErrorSpec(422, False),
    ErrorCode.UNAUTHORIZED: ErrorSpec(401, False),
    ErrorCode.FORBIDDEN: ErrorSpec(403, False),
    ErrorCode.CSRF_INVALID: ErrorSpec(403, False),
    ErrorCode.NOT_FOUND: ErrorSpec(404, False),
    ErrorCode.CONFLICT: ErrorSpec(409, False),
    ErrorCode.RUN_ACTIVE: ErrorSpec(409, False),
    ErrorCode.LIBRARY_BUSY: ErrorSpec(409, False),
    ErrorCode.RUN_NOT_CANCELLABLE: ErrorSpec(409, False),
    ErrorCode.RUN_STATE_INVALID: ErrorSpec(409, False),
    ErrorCode.CHANGESET_STATE_INVALID: ErrorSpec(409, False),
    ErrorCode.NO_CHANGES: ErrorSpec(409, False),
    ErrorCode.PREFLIGHT_FAILED: ErrorSpec(422, False),
    ErrorCode.PATH_OUTSIDE_ROOT: ErrorSpec(400, False),
    ErrorCode.PATH_CONFLICT: ErrorSpec(409, False),
    ErrorCode.ENDPOINT_UNREACHABLE: ErrorSpec(502, True),
    ErrorCode.ENDPOINT_AUTH_FAILED: ErrorSpec(502, False),
    ErrorCode.ENDPOINT_UNSUPPORTED: ErrorSpec(422, False),
    ErrorCode.PROVIDER_RATE_LIMITED: ErrorSpec(503, True),
    ErrorCode.PROVIDER_UNAVAILABLE: ErrorSpec(502, True),
    ErrorCode.PROVIDER_AUTH_FAILED: ErrorSpec(502, False),
    ErrorCode.UPLOAD_VERIFY_FAILED: ErrorSpec(502, True),
    ErrorCode.CONSISTENCY_TIMEOUT: ErrorSpec(504, True),
    ErrorCode.SECRET_KEY_MISSING: ErrorSpec(500, False),
    ErrorCode.RATE_LIMITED: ErrorSpec(429, True),
    ErrorCode.PLAYBACK_TOKEN_INVALID: ErrorSpec(400, False),
    ErrorCode.PLAYBACK_TOKEN_EXPIRED: ErrorSpec(410, False),
    ErrorCode.INTERNAL_ERROR: ErrorSpec(500, False),
}

DEFAULT_MESSAGES: Final[dict[ErrorCode, str]] = {
    ErrorCode.VALIDATION_ERROR: "请求参数不合法",
    ErrorCode.UNAUTHORIZED: "未登录或会话已过期",
    ErrorCode.FORBIDDEN: "无权限",
    ErrorCode.CSRF_INVALID: "CSRF token 缺失或不匹配",
    ErrorCode.NOT_FOUND: "资源不存在",
    ErrorCode.CONFLICT: "资源状态冲突",
    ErrorCode.RUN_ACTIVE: "同一媒体库已有运行中的任务",
    ErrorCode.LIBRARY_BUSY: "同一媒体库正在运行或应用变更",
    ErrorCode.RUN_NOT_CANCELLABLE: "运行已结束，无法取消",
    ErrorCode.RUN_STATE_INVALID: "运行状态不允许该操作",
    ErrorCode.CHANGESET_STATE_INVALID: "变更单当前状态不允许该操作",
    ErrorCode.NO_CHANGES: "没有需要执行的变更",
    ErrorCode.PREFLIGHT_FAILED: "预检失败",
    ErrorCode.PATH_OUTSIDE_ROOT: "路径越界",
    ErrorCode.PATH_CONFLICT: "目标路径冲突",
    ErrorCode.ENDPOINT_UNREACHABLE: "端点网络不可达",
    ErrorCode.ENDPOINT_AUTH_FAILED: "端点认证失败",
    ErrorCode.ENDPOINT_UNSUPPORTED: "端点驱动不支持该操作",
    ErrorCode.PROVIDER_RATE_LIMITED: "Provider 限流",
    ErrorCode.PROVIDER_UNAVAILABLE: "Provider 暂不可用",
    ErrorCode.PROVIDER_AUTH_FAILED: "Provider 密钥无效",
    ErrorCode.UPLOAD_VERIFY_FAILED: "上传后验证失败",
    ErrorCode.CONSISTENCY_TIMEOUT: "云盘最终一致性超时",
    ErrorCode.SECRET_KEY_MISSING: "密钥未配置",
    ErrorCode.RATE_LIMITED: "请求过于频繁",
    ErrorCode.PLAYBACK_TOKEN_INVALID: "播放链接无效",
    ErrorCode.PLAYBACK_TOKEN_EXPIRED: "播放链接已过期",
    ErrorCode.INTERNAL_ERROR: "内部错误",
}


class AppError(Exception):
    """Base class for all expected application failures."""

    code: ErrorCode = ErrorCode.INTERNAL_ERROR

    def __init__(
        self,
        message: str | None = None,
        *,
        code: ErrorCode | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        if code is not None:
            self.code = code
        spec = ERROR_SPECS[self.code]
        self.http_status: int = spec.http_status
        self.retryable: bool = spec.retryable
        self.message: str = message or DEFAULT_MESSAGES[self.code]
        self.detail: dict[str, Any] = dict(detail or {})
        super().__init__(self.message)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code.value,
            "message": self.message,
            "detail": self.detail,
        }


class ValidationError(AppError):
    code = ErrorCode.VALIDATION_ERROR


class UnauthorizedError(AppError):
    code = ErrorCode.UNAUTHORIZED


class ForbiddenError(AppError):
    code = ErrorCode.FORBIDDEN


class NotFoundError(AppError):
    code = ErrorCode.NOT_FOUND


class ConflictError(AppError):
    code = ErrorCode.CONFLICT


class EndpointError(AppError):
    code = ErrorCode.ENDPOINT_UNREACHABLE


class ProviderError(AppError):
    code = ErrorCode.PROVIDER_UNAVAILABLE


class PreflightError(AppError):
    code = ErrorCode.PREFLIGHT_FAILED

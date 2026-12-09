import pytest
from app.core.errors import (
    ERROR_SPECS,
    AppError,
    ConflictError,
    EndpointError,
    ErrorCode,
    NotFoundError,
    ProviderError,
    ValidationError,
)


def test_every_error_code_has_a_spec() -> None:
    assert set(ERROR_SPECS) == set(ErrorCode)


def test_app_error_carries_code_status_and_retryability() -> None:
    error = AppError("boom", code=ErrorCode.INTERNAL_ERROR, detail={"x": 1})

    assert error.code is ErrorCode.INTERNAL_ERROR
    assert error.http_status == 500
    assert error.retryable is False
    assert error.message == "boom"
    assert error.detail == {"x": 1}


def test_detail_dicts_are_not_shared() -> None:
    first = AppError("a", code=ErrorCode.CONFLICT)
    second = AppError("b", code=ErrorCode.CONFLICT)

    first.detail["x"] = 1

    assert second.detail == {}


@pytest.mark.parametrize(
    ("error_class", "status", "retryable"),
    [
        (ValidationError, 422, False),
        (NotFoundError, 404, False),
        (ConflictError, 409, False),
        (EndpointError, 502, True),
        (ProviderError, 502, True),
    ],
)
def test_subclasses_use_default_codes(
    error_class: type[AppError], status: int, retryable: bool
) -> None:
    error = error_class()

    assert error.http_status == status
    assert error.retryable is retryable
    assert error.message


def test_subclass_can_override_code() -> None:
    error = EndpointError(code=ErrorCode.ENDPOINT_AUTH_FAILED)

    assert error.code is ErrorCode.ENDPOINT_AUTH_FAILED
    assert error.http_status == 502
    assert error.retryable is False


def test_rate_limited_is_retryable() -> None:
    error = AppError(code=ErrorCode.RATE_LIMITED)

    assert error.http_status == 429
    assert error.retryable is True

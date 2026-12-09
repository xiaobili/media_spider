import asyncio
import time

from app.providers.limiter import CircuitBreaker, ProviderRateLimiter


async def test_rate_limiter_caps_concurrency() -> None:
    limiter = ProviderRateLimiter(max_concurrency=2)
    active = 0
    peak = 0
    guard = asyncio.Lock()

    async def work() -> None:
        nonlocal active, peak
        async with limiter.slot():
            async with guard:
                active += 1
                peak = max(peak, active)
            await asyncio.sleep(0.01)
            async with guard:
                active -= 1

    await asyncio.gather(*(work() for _ in range(6)))

    assert peak == 2


async def test_rate_limiter_enforces_minimum_interval() -> None:
    limiter = ProviderRateLimiter(max_concurrency=5, min_interval=0.03)
    started = time.monotonic()

    for _ in range(3):
        async with limiter.slot():
            pass

    assert time.monotonic() - started >= 0.06


async def test_circuit_breaker_opens_and_recovers() -> None:
    now = [0.0]
    breaker = CircuitBreaker(
        failure_threshold=2, cooldown_seconds=10, clock=lambda: now[0]
    )

    assert breaker.allow() is True
    breaker.record_failure()
    assert breaker.allow() is True
    breaker.record_failure()
    assert breaker.allow() is False

    now[0] = 10.0
    assert breaker.allow() is True
    breaker.record_success()
    assert breaker.allow() is True


def test_circuit_breaker_success_resets_failures() -> None:
    breaker = CircuitBreaker(failure_threshold=2)

    breaker.record_failure()
    breaker.record_success()
    breaker.record_failure()

    assert breaker.allow() is True


def test_provider_limits_are_documented() -> None:
    from app.providers.base import PROVIDER_LIMITS

    assert PROVIDER_LIMITS["tmdb"][0] == 4
    assert PROVIDER_LIMITS["bangumi"] == (1, 1.0)

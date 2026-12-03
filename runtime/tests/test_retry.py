"""
The shared retry helper: retries until success, gives up after ``attempts``
re-raising the last exception, never retries what ``retryable`` refuses, and
bounds every sleep by ``cap`` (full jitter). Sleeps are monkeypatched, so
nothing here waits.
"""

import asyncio
import logging

import pytest
from voice_kit import retry as retry_module
from voice_kit.retry import retry_async, retry_sync


class Throttled(Exception):
    pass


class BadRequest(Exception):
    pass


def is_throttle(exc: BaseException) -> bool:
    return isinstance(exc, Throttled)


@pytest.fixture
def sleeps(monkeypatch):
    """Record every backoff sleep (sync and async) instead of sleeping."""
    recorded = []

    async def fake_async_sleep(seconds):
        recorded.append(seconds)

    monkeypatch.setattr(retry_module.asyncio, "sleep", fake_async_sleep)
    monkeypatch.setattr(retry_module.time, "sleep", recorded.append)
    return recorded


def flaky(failures):
    """A callable that raises each of ``failures`` in turn, then returns 'ok'."""
    remaining = list(failures)
    calls = []

    def fn():
        calls.append(1)
        if remaining:
            raise remaining.pop(0)
        return "ok"

    fn.calls = calls
    return fn


def as_async(fn):
    async def wrapper():
        return fn()

    return wrapper


@pytest.mark.parametrize("variant", ["sync", "async"])
def test_retries_until_success(variant, sleeps):
    fn = flaky([Throttled("1"), Throttled("2")])

    if variant == "sync":
        result = retry_sync(fn, retryable=is_throttle, label="t")
    else:
        result = asyncio.run(retry_async(as_async(fn), retryable=is_throttle))

    assert result == "ok"
    assert len(fn.calls) == 3
    assert len(sleeps) == 2


@pytest.mark.parametrize("variant", ["sync", "async"])
def test_gives_up_after_attempts_and_reraises_the_last(variant, sleeps):
    last = Throttled("third")
    fn = flaky([Throttled("first"), Throttled("second"), last])

    with pytest.raises(Throttled) as exc:
        if variant == "sync":
            retry_sync(fn, retryable=is_throttle, attempts=3)
        else:
            asyncio.run(retry_async(as_async(fn), retryable=is_throttle, attempts=3))

    assert exc.value is last
    assert len(fn.calls) == 3
    # No sleep after the final attempt.
    assert len(sleeps) == 2


@pytest.mark.parametrize("variant", ["sync", "async"])
def test_never_retries_a_non_retryable_exception(variant, sleeps):
    fn = flaky([BadRequest("400")])

    with pytest.raises(BadRequest):
        if variant == "sync":
            retry_sync(fn, retryable=is_throttle)
        else:
            asyncio.run(retry_async(as_async(fn), retryable=is_throttle))

    assert len(fn.calls) == 1
    assert sleeps == []


@pytest.mark.parametrize("variant", ["sync", "async"])
def test_sleep_is_full_jitter_bounded_by_cap(variant, sleeps, monkeypatch):
    # uniform() returns its upper bound, so each sleep is the ceiling itself.
    bounds = []

    def fake_uniform(low, high):
        bounds.append((low, high))
        return high

    monkeypatch.setattr(retry_module.random, "uniform", fake_uniform)
    fn = flaky([Throttled()] * 5)

    kwargs = dict(retryable=is_throttle, attempts=6, base=0.25, cap=2.0)
    if variant == "sync":
        retry_sync(fn, **kwargs)
    else:
        asyncio.run(retry_async(as_async(fn), **kwargs))

    # base * 2**n: 0.25, 0.5, 1.0, 2.0, then capped at 2.0 (not 4.0).
    assert sleeps == [0.25, 0.5, 1.0, 2.0, 2.0]
    assert all(low == 0 for low, _ in bounds)
    assert max(sleeps) <= 2.0


def test_each_retry_logs_a_warning(sleeps, caplog):
    fn = flaky([Throttled("slow down")])

    with caplog.at_level(logging.WARNING, logger="voice_kit.retry"):
        retry_sync(fn, retryable=is_throttle, attempts=3, label="bedrock-chat")

    assert "[retry] bedrock-chat attempt 1/3: slow down" in caplog.text

"""
Jittered exponential backoff for rate-limited calls on a turn's critical path.

One helper, two flavours: ``retry_async`` for coroutine calls (Bedrock /
OpenRouter chat, Transcribe stream start) and ``retry_sync`` for blocking
calls that already run in a worker thread (Inworld TTS, the AgentCore
invoke). The caller decides what is worth retrying with ``retryable(exc)``:
throttling and transient 5xx yes, a 4xx (bad request, auth) never.

Backoff is "full jitter": before retry ``n`` (0-based) sleep
``uniform(0, min(cap, base * 2**n))``. Jitter spreads concurrent sessions
that were throttled together, which matters for providers that send no
``Retry-After``. After the last attempt the last exception is re-raised
unchanged, so each caller's existing failure handling still applies.
"""

import asyncio
import logging
import random
import time
from typing import Awaitable, Callable, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


def backoff_delay(attempt: int, base: float, cap: float) -> float:
    """The full-jitter sleep before retry ``attempt`` (0-based)."""
    return random.uniform(0, min(cap, base * (2**attempt)))


def _log_retry(label: str, attempt: int, attempts: int, exc: BaseException) -> None:
    logger.warning("[retry] %s attempt %d/%d: %s", label, attempt, attempts, exc)


async def retry_async(
    fn: Callable[[], Awaitable[T]],
    *,
    retryable: Callable[[BaseException], bool],
    attempts: int = 3,
    base: float = 0.25,
    cap: float = 2.0,
    label: str = "",
) -> T:
    """Await ``fn()`` up to ``attempts`` times, retrying what ``retryable`` allows."""
    for attempt in range(1, attempts + 1):
        try:
            return await fn()
        except Exception as exc:
            if attempt >= attempts or not retryable(exc):
                raise
            _log_retry(label, attempt, attempts, exc)
            await asyncio.sleep(backoff_delay(attempt - 1, base, cap))
    raise AssertionError("unreachable: attempts must be >= 1")


def retry_sync(
    fn: Callable[[], T],
    *,
    retryable: Callable[[BaseException], bool],
    attempts: int = 3,
    base: float = 0.25,
    cap: float = 2.0,
    label: str = "",
) -> T:
    """Call ``fn()`` up to ``attempts`` times, retrying what ``retryable`` allows."""
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as exc:
            if attempt >= attempts or not retryable(exc):
                raise
            _log_retry(label, attempt, attempts, exc)
            time.sleep(backoff_delay(attempt - 1, base, cap))
    raise AssertionError("unreachable: attempts must be >= 1")

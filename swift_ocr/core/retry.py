"""One bounded attempt budget per batch, including the initial call."""

import asyncio
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any, TypeVar

from swift_ocr.core.exceptions import RateLimitError
from swift_ocr.core.logging import get_logger

logger = get_logger(__name__)
T = TypeVar("T")


async def retry_with_backoff(
    func: Callable[..., Awaitable[T]],
    *args: Any,
    max_retries: int = 10,
    base_delay: float = 1.0,
    max_delay: float = 120.0,
    retryable_exceptions: tuple[type[Exception], ...] = (RateLimitError, TimeoutError),
    **kwargs: Any,
) -> T:
    if max_retries < 1:
        raise ValueError("At least one attempt is required")
    for attempt in range(1, max_retries + 1):
        try:
            return await func(*args, **kwargs)
        except retryable_exceptions as exc:
            if attempt == max_retries:
                raise
            delay = min(base_delay * 2 ** (attempt - 1), max_delay)
            if isinstance(exc, RateLimitError):
                requested = exc.context.get("retry_after")
                if requested is not None:
                    if requested > max_delay:
                        raise
                    delay = requested
            logger.warning(
                "%s, attempt %d/%d. Retrying in %.1fs",
                type(exc).__name__,
                attempt,
                max_retries,
                delay,
            )
            await asyncio.sleep(delay)
    raise AssertionError("Unreachable")


def with_retry(
    max_retries: int = 10,
    base_delay: float = 1.0,
    max_delay: float = 120.0,
    retryable_exceptions: tuple[type[Exception], ...] = (RateLimitError, TimeoutError),
) -> Callable[[Callable[..., Awaitable[T]]], Callable[..., Awaitable[T]]]:
    def decorator(func: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        @wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> T:
            return await retry_with_backoff(
                func,
                *args,
                max_retries=max_retries,
                base_delay=base_delay,
                max_delay=max_delay,
                retryable_exceptions=retryable_exceptions,
                **kwargs,
            )

        return wrapper

    return decorator

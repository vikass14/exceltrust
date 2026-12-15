"""Controlled retries for explicitly retryable operations."""

import logging

from typing import Callable, TypeVar

from tenacity import (
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_random_exponential,
    before_sleep_log,
)

T = TypeVar("T")

logger = logging.getLogger(__name__)


def execute_with_retry(
    operation: Callable[[], T],
    retryable_exceptions: tuple[type[Exception], ...],
    max_retries: int = 3,
    minimum_wait: float = 1.0,
    maximum_wait: float = 60.0,
    idempotent: bool = False,
) -> T:

    if max_retries < 0:
        raise ValueError("Invalid retry count.")

    if not 0 < minimum_wait <= maximum_wait:
        raise ValueError("Invalid retry interval.")

    if not idempotent or max_retries == 0:
        return operation()

    retryer = Retrying(
        stop=stop_after_attempt(max_retries + 1),
        wait=wait_random_exponential(
            multiplier=minimum_wait,
            min=minimum_wait,
            max=maximum_wait,
        ),
        retry=retry_if_exception_type(
            retryable_exceptions
        ),
        before_sleep=lambda state: logger.warning(
            "Retrying operation after attempt %s",
            state.attempt_number,
        ),
        reraise=True,
    )

    return retryer(operation)

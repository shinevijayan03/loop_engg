"""Timeout, retry, payload, and command guardrails for agent operations."""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Callable, TypeVar

from tenacity import Retrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from .parser import HarnessConfig

T = TypeVar("T")


class GuardrailViolation(RuntimeError):
    """An operation was blocked by deterministic policy."""


class HarnessTimeoutError(TimeoutError):
    """An operation exceeded its configured wall-clock timeout."""


@dataclass(frozen=True)
class HarnessTrace:
    timestamp: str
    event: str
    operation: str
    attempt: int
    message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def estimate_tokens(value: str) -> int:
    """Use a deterministic approximation suitable for enforcement and charts."""

    return max(1, len(re.findall(r"\w+|[^\w\s]", value, flags=re.UNICODE))) if value else 0


def truncate_to_tokens(value: str, max_tokens: int) -> tuple[str, bool]:
    pieces = re.findall(r"\w+|[^\w\s]", value, flags=re.UNICODE)
    if len(pieces) <= max_tokens:
        return value, False
    # Character slicing keeps the original payload readable while using the
    # same token approximation as the budget meter.
    ratio = max_tokens / len(pieces)
    cutoff = max(1, int(len(value) * ratio))
    return value[:cutoff].rstrip() + f"\n… [truncated to {max_tokens} tokens]", True


def normalize_tool_payload(payload: Any, max_tokens: int) -> tuple[str, bool]:
    """Repair common payload shapes and apply the context boundary."""

    if isinstance(payload, str):
        raw = payload.strip()
        if raw.startswith("```") and raw.endswith("```"):
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE)
        try:
            decoded = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            decoded = raw
    else:
        decoded = payload

    if isinstance(decoded, (dict, list, tuple)):
        normalized = json.dumps(decoded, ensure_ascii=False, sort_keys=True, default=str)
    else:
        normalized = str(decoded)
    return truncate_to_tokens(normalized, max_tokens)


class DeterministicHarness:
    def __init__(
        self,
        config: HarnessConfig,
        *,
        trace_callback: Callable[[HarnessTrace], None] | None = None,
    ) -> None:
        self.config = config
        self.trace_callback = trace_callback
        self.traces: list[HarnessTrace] = []

    def enforce_command_policy(self, command: str) -> None:
        folded = command.casefold()
        for pattern in self.config.blocked_command_patterns:
            if pattern.casefold() in folded:
                raise GuardrailViolation(f"Blocked command pattern: {pattern!r}")

    def _trace(self, event: str, operation: str, attempt: int, message: str) -> None:
        item = HarnessTrace(
            timestamp=datetime.now(timezone.utc).isoformat(),
            event=event,
            operation=operation,
            attempt=attempt,
            message=message,
        )
        self.traces.append(item)
        if self.trace_callback:
            self.trace_callback(item)

    def _run_once(self, operation: Callable[[], T], timeout: float) -> T:
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="loop-harness")
        future = executor.submit(operation)
        try:
            return future.result(timeout=timeout)
        except FutureTimeoutError as exc:
            future.cancel()
            raise HarnessTimeoutError(f"Operation exceeded {timeout:.3f}s") from exc
        finally:
            # A timed-out foreign SDK call may not be cancellable. Do not let
            # executor shutdown make the timeout wait for that call to finish.
            executor.shutdown(wait=False, cancel_futures=True)

    def execute(
        self,
        operation: Callable[[], T],
        *,
        operation_name: str,
        timeout_seconds: float | None = None,
    ) -> T:
        timeout = timeout_seconds or self.config.timeout_seconds
        retryer = Retrying(
            stop=stop_after_attempt(self.config.max_retries),
            wait=wait_exponential(
                multiplier=self.config.retry_backoff_seconds,
                min=self.config.retry_backoff_seconds,
                max=max(self.config.retry_backoff_seconds, 4.0),
            ),
            retry=retry_if_exception_type((HarnessTimeoutError, OSError, RuntimeError)),
            reraise=True,
        )

        for attempt in retryer:
            number = attempt.retry_state.attempt_number
            with attempt:
                self._trace("attempt_started", operation_name, number, f"timeout={timeout:.3f}s")
                started = time.monotonic()
                try:
                    result = self._run_once(operation, timeout)
                except Exception as exc:
                    self._trace("attempt_failed", operation_name, number, str(exc))
                    raise
                elapsed = time.monotonic() - started
                self._trace("attempt_succeeded", operation_name, number, f"elapsed={elapsed:.3f}s")
                return result
        raise RuntimeError("retry controller exited without a result")

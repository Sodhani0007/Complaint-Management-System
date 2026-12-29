"""
Thin wrapper around the Groq chat models, isolating:
1. Model selection and split connect/read timeouts.
2. Single unified retry loop (SDK max_retries=0) with failure classification,
   Retry-After header support, and bounded exponential backoff with jitter.
3. Workflow-wide call budget and wall-clock deadline enforcement so graph
   retries + per-call retries cannot compound into runaway requests.
4. Bounded in-process concurrency semaphore to prevent burst throttling.
5. Defensive JSON parsing and ContextVar observer hooks for offline/live eval.
"""

import json
import logging
import random
import re
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_groq import ChatGroq

from app.config import settings

logger = logging.getLogger(__name__)


class LLMError(Exception):
    """Base exception for all LLM wrapper failures."""

    category: str = "llm_error"

    def __init__(self, message: str, *, category: str | None = None):
        super().__init__(message)
        if category is not None:
            self.category = category


class LLMJSONError(LLMError):
    """Raised when the LLM response cannot be parsed as valid JSON after retries."""

    category = "invalid_json_structure"


class LLMProviderTransientError(LLMError):
    """Raised when retryable provider/network errors persist past retry limits."""

    category = "transient_provider_error"


class LLMProviderPermanentError(LLMError):
    """Raised for non-retryable config/auth/bad-request provider errors."""

    category = "permanent_provider_error"


class LLMWorkflowBudgetError(LLMError):
    """Raised when a production workflow exceeds its call budget or deadline."""

    category = "workflow_budget_exhausted"


class LLMBudgetExceededError(Exception):
    """Raised when an opt-in evaluation run exceeds its hard provider-call budget.

    Intentionally does NOT subclass LLMError/LLMJSONError so pipeline fallback
    handlers cannot swallow it and evaluation runs short-circuit cleanly.
    """


@dataclass
class WorkflowBudget:
    """Tracks provider calls and wall-clock deadline across one graph invocation."""

    max_calls: int
    deadline_monotonic: float
    calls_used: int = 0

    def remaining_seconds(self) -> float:
        return self.deadline_monotonic - time.monotonic()

    def consume_call(self) -> None:
        if self.remaining_seconds() <= 0:
            raise LLMWorkflowBudgetError(
                "AI workflow deadline exceeded before next provider call",
                category="workflow_deadline_exceeded",
            )
        if self.calls_used >= self.max_calls:
            raise LLMWorkflowBudgetError(
                f"AI workflow provider-call budget ({self.max_calls}) exhausted",
                category="workflow_budget_exhausted",
            )
        self.calls_used += 1


_call_observer: ContextVar[Any | None] = ContextVar("llm_call_observer", default=None)
_workflow_budget: ContextVar[WorkflowBudget | None] = ContextVar("llm_workflow_budget", default=None)

_semaphore_lock = threading.Lock()
_semaphore_limit: int = settings.LLM_MAX_CONCURRENT_REQUESTS
_llm_semaphore = threading.BoundedSemaphore(_semaphore_limit)


def _get_concurrency_semaphore() -> threading.BoundedSemaphore:
    global _llm_semaphore, _semaphore_limit
    configured = settings.LLM_MAX_CONCURRENT_REQUESTS
    if configured != _semaphore_limit:
        with _semaphore_lock:
            if configured != _semaphore_limit:
                _semaphore_limit = configured
                _llm_semaphore = threading.BoundedSemaphore(configured)
    return _llm_semaphore


def set_llm_call_observer(observer: Any | None):
    return _call_observer.set(observer)


def reset_llm_call_observer(token) -> None:
    _call_observer.reset(token)


@contextmanager
def workflow_budget(
    *,
    max_calls: int | None = None,
    deadline_seconds: float | None = None,
):
    """Enforce a shared provider-call cap and wall-clock deadline across a workflow."""
    budget = WorkflowBudget(
        max_calls=settings.LLM_WORKFLOW_MAX_CALLS if max_calls is None else max_calls,
        deadline_monotonic=time.monotonic()
        + (settings.LLM_WORKFLOW_DEADLINE_SECONDS if deadline_seconds is None else deadline_seconds),
    )
    token = _workflow_budget.set(budget)
    try:
        yield budget
    finally:
        _workflow_budget.reset(token)


def get_active_workflow_budget() -> WorkflowBudget | None:
    return _workflow_budget.get()


def _strip_markdown_fences(text: str) -> str:
    """LLMs frequently wrap JSON in ```json ... ``` even when told not to."""
    match = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL)
    return match.group(1) if match else text


def _extract_status_code(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    resp_status = getattr(response, "status_code", None)
    if isinstance(resp_status, int):
        return resp_status
    return None


def _extract_retry_after(exc: BaseException) -> float | None:
    """Parse Retry-After header (delta-seconds or HTTP-date) if present."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None:
        return None
    raw_str = str(raw).strip()
    if not raw_str:
        return None
    try:
        seconds = float(raw_str)
        return seconds if seconds >= 0 else None
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (dt - datetime.now(timezone.utc)).total_seconds()
        return max(0.0, delta)
    except (TypeError, ValueError):
        return None


def classify_provider_exception(exc: BaseException) -> tuple[str, bool]:
    """Return (category, is_retryable) for a provider or transport exception."""
    status = _extract_status_code(exc)
    if status == 429:
        return "rate_limit", True
    if status in {401, 403}:
        return "auth_error", False
    if status in {400, 404, 422}:
        return "permanent_client_error", False
    if status == 408:
        return "timeout", True
    if status is not None and 500 <= status <= 599:
        return "provider_5xx", True

    exc_name = type(exc).__name__.lower()
    if any(k in exc_name for k in ("authentication", "permissiondenied", "badrequest", "notfound")):
        return "permanent_client_error", False
    if any(k in exc_name for k in ("ratelimit",)):
        return "rate_limit", True
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)) or "timeout" in exc_name:
        return "timeout", True
    if isinstance(exc, (ConnectionError, httpx.NetworkError)) or "connection" in exc_name:
        return "network_error", True
    return "transient_provider_error", True


def compute_backoff_seconds(
    attempt: int,
    *,
    retry_after: float | None = None,
    base_seconds: float | None = None,
    max_seconds: float | None = None,
) -> float:
    """Bounded exponential backoff with jitter, honoring Retry-After when larger."""
    base = settings.LLM_BACKOFF_BASE_SECONDS if base_seconds is None else base_seconds
    cap = settings.LLM_BACKOFF_MAX_SECONDS if max_seconds is None else max_seconds
    exp_delay = min(cap, base * (2**attempt))
    jittered = exp_delay * random.uniform(0.5, 1.0)
    if retry_after is not None:
        return min(cap, max(jittered, retry_after))
    return jittered


def get_llm_client(model_name: str, *, timeout_seconds: float | None = None) -> ChatGroq:
    read_timeout = settings.LLM_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    connect_timeout = min(settings.LLM_CONNECT_TIMEOUT_SECONDS, read_timeout)
    timeout = httpx.Timeout(timeout=read_timeout, connect=connect_timeout)
    # Disable hidden SDK retries globally so call_llm_for_json is the single,
    # bounded retry controller (no compounded SDK x app x graph retry loops).
    return ChatGroq(
        api_key=settings.GROQ_API_KEY,
        model=model_name,
        temperature=0.1,
        timeout=timeout,
        max_retries=0,
    )


def call_llm_for_json(
    system_prompt: str,
    user_prompt: str,
    model_name: str = settings.GROQ_EXTRACTION_MODEL,
    max_retries: int = settings.LLM_MAX_RETRIES,
) -> dict:
    """
    Calls the LLM and returns a parsed JSON object.

    Retries only appropriate transient failures (429, 5xx, timeout, network,
    or invalid JSON shape/syntax). Permanent config/auth/4xx errors fail fast.
    Enforces both an active WorkflowBudget (if set) and an active evaluation
    observer hard call cap.
    """
    observer = _call_observer.get()
    budget = _workflow_budget.get()
    semaphore = _get_concurrency_semaphore()
    last_error: Exception | None = None
    last_category = "transient_provider_error"

    for attempt in range(max_retries + 1):
        # Compute per-attempt timeout bounded by remaining workflow deadline.
        remaining_deadline: float | None = None
        if budget is not None:
            remaining_deadline = budget.remaining_seconds()
            if remaining_deadline <= 0:
                raise LLMWorkflowBudgetError(
                    "AI workflow deadline exceeded before provider call",
                    category="workflow_deadline_exceeded",
                )
        if observer is not None:
            observer.before_call(model_name=model_name, attempt=attempt)
        if budget is not None:
            # Re-check remaining deadline after any eval pacing sleep.
            remaining_deadline = budget.remaining_seconds()
            if remaining_deadline <= 0:
                raise LLMWorkflowBudgetError(
                    "AI workflow deadline exceeded before provider call",
                    category="workflow_deadline_exceeded",
                )
            budget.consume_call()

        acquire_timeout = remaining_deadline if remaining_deadline is not None else settings.LLM_TIMEOUT_SECONDS
        acquired = semaphore.acquire(timeout=max(0.05, acquire_timeout))
        if not acquired:
            raise LLMWorkflowBudgetError(
                "AI concurrency slot unavailable before deadline",
                category="concurrency_timeout",
            )

        started = time.perf_counter()
        try:
            # Recompute per-call timeout after waiting on the concurrency permit.
            if budget is not None:
                remaining_after_wait = budget.remaining_seconds()
                if remaining_after_wait <= 0:
                    raise LLMWorkflowBudgetError(
                        "AI workflow deadline exceeded while waiting for concurrency slot",
                        category="workflow_deadline_exceeded",
                    )
                per_call_timeout = min(settings.LLM_TIMEOUT_SECONDS, max(0.2, remaining_after_wait))
            else:
                per_call_timeout = settings.LLM_TIMEOUT_SECONDS
            llm = get_llm_client(model_name, timeout_seconds=per_call_timeout)
            response = llm.invoke(
                [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]
            )
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            content = response.content
            usage = getattr(response, "usage_metadata", None)
            if not isinstance(content, str):
                raise ValueError(f"LLM returned non-text content of type {type(content).__name__}")
            cleaned = _strip_markdown_fences(content.strip())
            parsed = json.loads(cleaned)
            if not isinstance(parsed, dict):
                raise ValueError(f"Expected JSON object from LLM, got {type(parsed).__name__}")
            if observer is not None:
                observer.record_success(
                    model_name=model_name,
                    attempt=attempt,
                    latency_ms=elapsed_ms,
                    parsed=parsed,
                    usage=usage,
                )
            logger.info(
                "llm_call_succeeded | model=%s | attempt=%d | latency_ms=%.1f",
                model_name,
                attempt + 1,
                elapsed_ms,
            )
            return parsed

        except (json.JSONDecodeError, ValueError) as e:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            last_error = e
            last_category = "invalid_json_structure"
            if observer is not None:
                observer.record_failure(
                    model_name=model_name,
                    attempt=attempt,
                    latency_ms=elapsed_ms,
                    error_type="invalid_json_structure",
                    error=type(e).__name__,
                )
            logger.warning(
                "llm_call_invalid_json | model=%s | attempt=%d | latency_ms=%.1f | error_type=%s",
                model_name,
                attempt + 1,
                elapsed_ms,
                type(e).__name__,
            )
        except LLMWorkflowBudgetError:
            raise
        except Exception as e:  # provider/network/rate-limit/timeout errors
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            category, retryable = classify_provider_exception(e)
            status_code = _extract_status_code(e)
            retry_after = _extract_retry_after(e)
            last_error = e
            last_category = category
            if observer is not None:
                observer.record_failure(
                    model_name=model_name,
                    attempt=attempt,
                    latency_ms=elapsed_ms,
                    error_type=category,
                    error=f"{type(e).__name__}(status={status_code})",
                )
            logger.warning(
                "llm_call_failed | model=%s | attempt=%d | category=%s | status=%s "
                "| retryable=%s | retry_after=%s | latency_ms=%.1f | error_type=%s",
                model_name,
                attempt + 1,
                category,
                status_code,
                retryable,
                f"{retry_after:.2f}" if retry_after is not None else "none",
                elapsed_ms,
                type(e).__name__,
            )
            if not retryable:
                raise LLMProviderPermanentError(
                    f"Non-retryable LLM provider error ({category}, status={status_code})",
                    category=category,
                ) from e
            if attempt < max_retries:
                delay = compute_backoff_seconds(attempt, retry_after=retry_after)
                if budget is not None:
                    left = budget.remaining_seconds()
                    # Fail fast if sleeping (or honoring Retry-After) would exceed deadline.
                    if retry_after is not None and retry_after > left:
                        raise LLMWorkflowBudgetError(
                            f"Provider Retry-After ({retry_after:.1f}s) exceeds remaining workflow deadline",
                            category="rate_limit_deadline_exceeded",
                        ) from e
                    if delay >= left:
                        raise LLMWorkflowBudgetError(
                            "Insufficient workflow deadline remaining for retry backoff",
                            category="workflow_deadline_exceeded",
                        ) from e
                if delay > 0:
                    time.sleep(delay)
        finally:
            semaphore.release()

    if last_category == "invalid_json_structure":
        raise LLMJSONError(
            f"LLM failed to return valid JSON after {max_retries + 1} attempts ({last_category})",
            category=last_category,
        ) from last_error
    raise LLMProviderTransientError(
        f"LLM provider unavailable after {max_retries + 1} attempts ({last_category})",
        category=last_category,
    ) from last_error

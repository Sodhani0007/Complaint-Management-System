"""
Thin wrapper around the Groq chat models, isolating three concerns that
would otherwise leak into every node: (1) which model to call, (2) retrying
on transient network/rate-limit failures, (3) safely parsing JSON out of an
LLM response that might include stray prose or markdown fences despite being
told not to.

Why this file exists rather than calling ChatGroq directly in each node:
every node needs the same "call LLM, parse JSON, handle failure" pattern.
Without this wrapper, that logic would be copy-pasted into extract.py,
risk_classify.py, and every bonus-feature node — a classic case where
duplicated code becomes duplicated bugs the moment retry behavior needs to
change.
"""

import json
import logging
import re
import time
from contextvars import ContextVar
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_groq import ChatGroq

from app.config import settings

logger = logging.getLogger(__name__)


class LLMJSONError(Exception):
    """Raised when the LLM response cannot be parsed as valid JSON after all retries."""


class LLMBudgetExceededError(Exception):
    """Raised when an opt-in evaluation run exceeds its configured provider-call budget."""


_call_observer: ContextVar[Any | None] = ContextVar("llm_call_observer", default=None)


def set_llm_call_observer(observer: Any | None):
    return _call_observer.set(observer)


def reset_llm_call_observer(token) -> None:
    _call_observer.reset(token)


def _strip_markdown_fences(text: str) -> str:
    """LLMs frequently wrap JSON in ```json ... ``` even when told not to.
    Strip fences defensively rather than trusting the prompt alone."""
    match = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL)
    return match.group(1) if match else text


def get_llm_client(model_name: str) -> ChatGroq:
    kwargs: dict[str, Any] = {
        "api_key": settings.GROQ_API_KEY,
        "model": model_name,
        "temperature": 0.1,  # low temperature: we want consistent structured extraction, not creativity
        "timeout": settings.LLM_TIMEOUT_SECONDS,
    }
    if _call_observer.get() is not None:
        # Disable hidden SDK retries during evaluation so every HTTP call is
        # accounted for by the observer's hard provider-call budget.
        kwargs["max_retries"] = 0
    return ChatGroq(**kwargs)


def call_llm_for_json(
    system_prompt: str,
    user_prompt: str,
    model_name: str = settings.GROQ_EXTRACTION_MODEL,
    max_retries: int = settings.LLM_MAX_RETRIES,
) -> dict:
    """
    Calls the LLM and returns parsed JSON. Retries on both network failure
    AND malformed-JSON responses — these are different failure modes but
    both are worth one more attempt before giving up, since a single retry
    resolves the large majority of transient issues with either.
    """
    llm = get_llm_client(model_name)
    observer = _call_observer.get()
    last_error: Exception | None = None

    for attempt in range(max_retries + 1):
        if observer is not None:
            observer.before_call(model_name=model_name, attempt=attempt)
        started = time.perf_counter()
        try:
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
            return parsed

        except (json.JSONDecodeError, ValueError) as e:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            last_error = e
            if observer is not None:
                observer.record_failure(
                    model_name=model_name,
                    attempt=attempt,
                    latency_ms=elapsed_ms,
                    error_type="invalid_json_structure",
                    error=str(e),
                )
            logger.warning(f"LLM returned invalid JSON structure on attempt {attempt + 1}: {e}")
        except Exception as e:  # network errors, rate limits, timeouts
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            last_error = e
            if observer is not None:
                observer.record_failure(
                    model_name=model_name,
                    attempt=attempt,
                    latency_ms=elapsed_ms,
                    error_type="provider_error",
                    error=str(e),
                )
            logger.warning(f"LLM call failed on attempt {attempt + 1}: {e}")
            time.sleep(2**attempt)  # exponential backoff: 1s, 2s, 4s...

    raise LLMJSONError(
        f"LLM failed to return valid JSON after {max_retries + 1} attempts. Last error: {last_error}"
    )

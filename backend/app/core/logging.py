"""
Structured logging setup with request correlation IDs, sensitive-data
redaction, and log-injection sanitization. Zero external dependencies.

Emits single-line JSON logs in production (ideal for Render log aggregation)
and readable single-line text logs in local development.
"""

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import datetime, timezone

_request_id: ContextVar[str] = ContextVar("request_id", default="-")

_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"\bgsk_[A-Za-z0-9_-]{8,}"), "gsk_[REDACTED]"),
    (re.compile(r"postgres(?:ql)?(?:\+[a-z0-9]+)?://[^\s'\"@]+@[^\s'\"]+", re.IGNORECASE), "[REDACTED_DB_URL]"),
    (
        re.compile(
            r"(?i)\b(password|passwd|api_key|groq_api_key|access_token|authorization|secret)\s*([=:])\s*['\"]?[^\s'\",;&]+['\"]?"
        ),
        r"\1\2[REDACTED]",
    ),
)

_CONTROL_CHARS = re.compile(r"[\r\n\t\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def get_request_id() -> str:
    return _request_id.get()


def set_request_id(value: str):
    return _request_id.set(value)


def reset_request_id(token) -> None:
    _request_id.reset(token)


def sanitize_log_text(text: str) -> str:
    """Strip control characters (prevent log injection) and redact secrets."""
    cleaned = _CONTROL_CHARS.sub(" ", text)
    for pattern, replacement in _REDACTION_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


class RequestContextRedactingFilter(logging.Filter):
    """Attaches request_id and scrubs secrets/control chars from every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_request_id()
        try:
            rendered = record.getMessage()
        except Exception:  # noqa: BLE001 -- never break logging on formatting bugs
            rendered = str(record.msg)
        record.msg = sanitize_log_text(rendered)
        record.args = ()
        return True


class JsonLogFormatter(logging.Formatter):
    """Single-line JSON formatter suitable for Render / structured log search."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "request_id": getattr(record, "request_id", "-"),
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = sanitize_log_text(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=True)


def configure_logging(debug: bool = False, *, log_format: str = "text") -> None:
    level = logging.DEBUG if debug else logging.INFO
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(RequestContextRedactingFilter())
    if log_format.lower() == "json":
        handler.setFormatter(JsonLogFormatter())
    else:
        handler.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s | %(levelname)-8s | %(request_id)s | %(name)s | %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    root_logger.handlers = [handler]

    # Quiet noisy third-party loggers so operational events stay legible.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

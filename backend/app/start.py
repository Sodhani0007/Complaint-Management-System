"""Single-instance free-tier launcher: migrate, seed, then serve.

For multiple replicas, move migrations and bootstrap into a release job.
"""

import logging
import os
import sys
from pathlib import Path

import uvicorn
from alembic import command
from alembic.config import Config

from app.config import settings
from app.core.logging import configure_logging, sanitize_log_text
from app.seed import seed

_log_format = settings.LOG_FORMAT or ("json" if settings.ENVIRONMENT == "production" else "text")
configure_logging(debug=settings.DEBUG, log_format=_log_format)
logger = logging.getLogger(__name__)


def format_safe_error_diagnostics(exc: BaseException) -> str:
    """Extract safe startup diagnostic fields without exposing secrets or SQL params."""
    orig = getattr(exc, "orig", None)
    orig_type = type(orig).__name__ if orig is not None else "none"
    sqlstate = getattr(orig, "pgcode", None) or getattr(orig, "sqlstate", None) or "none"
    text_source = str(orig) if orig is not None and str(orig) else str(exc)
    raw_reason = text_source.splitlines()[0] if text_source else ""
    safe_reason = sanitize_log_text(raw_reason).strip()[:160]
    return (
        f"error_type={type(exc).__name__} | orig_type={orig_type} "
        f"| sqlstate={sqlstate} | reason={safe_reason}"
    )


if __name__ == "__main__":
    try:
        logger.info("startup_migrations_begin")
        command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "head")
        logger.info("startup_migrations_complete")
    except Exception as exc:  # noqa: BLE001 -- fail startup with sanitized log and non-zero exit
        logger.error("startup_migrations_failed | %s", format_safe_error_diagnostics(exc))
        sys.exit(1)

    try:
        logger.info("startup_seed_begin")
        seed()
        logger.info("startup_seed_complete")
    except Exception as exc:  # noqa: BLE001 -- fail startup with sanitized log and non-zero exit
        logger.error("startup_seed_failed | %s", format_safe_error_diagnostics(exc))
        sys.exit(1)

    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))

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
from app.core.logging import configure_logging
from app.seed import seed

_log_format = settings.LOG_FORMAT or ("json" if settings.ENVIRONMENT == "production" else "text")
configure_logging(debug=settings.DEBUG, log_format=_log_format)
logger = logging.getLogger(__name__)


if __name__ == "__main__":
    try:
        logger.info("startup_migrations_begin")
        command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "head")
        logger.info("startup_migrations_complete")
    except Exception as exc:  # noqa: BLE001 -- fail startup with structured log and non-zero exit
        logger.error("startup_migrations_failed | error_type=%s", type(exc).__name__)
        sys.exit(1)

    try:
        logger.info("startup_seed_begin")
        seed()
        logger.info("startup_seed_complete")
    except Exception as exc:  # noqa: BLE001 -- fail startup with structured log and non-zero exit
        logger.error("startup_seed_failed | error_type=%s", type(exc).__name__)
        sys.exit(1)

    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))

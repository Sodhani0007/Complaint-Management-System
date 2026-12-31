"""
Centralized application configuration.

Why this exists: every mutable, environment-specific value (DB URL, API keys,
CORS origins, upload limits) lives in exactly one place. Nothing in services/,
ai/, or api/ should ever read os.environ directly — they import `settings`
from here. This is what makes it possible to point the whole app at a
different DB or API key just by changing .env, with zero code changes.
"""

from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # --- App ---
    APP_NAME: str = "Complaint Management System"
    ENVIRONMENT: str = "development"
    DEBUG: bool = False
    DEMO_MODE: bool = False
    ADMIN_EMAIL: str = ""
    ADMIN_PASSWORD: str = ""
    SESSION_TTL_MINUTES: int = Field(default=60, ge=5, le=1440)
    EXTRACTION_DRAFT_TTL_MINUTES: int = Field(default=120, ge=5, le=1440)
    PROMPT_VERSION: str = "extraction-v2/risk-v2"
    AI_REQUESTS_PER_DAY: int = Field(default=30, ge=0)
    COMPLAINTS_PER_DAY: int = Field(default=100, ge=0)
    MAX_TEXT_LENGTH: int = Field(default=20000, ge=1, le=100000)
    LOG_FORMAT: str = ""  # "" -> json in production, text otherwise

    @model_validator(mode="after")
    def validate_deployment(self):
        if self.ENVIRONMENT == "production" and self.DEBUG:
            raise ValueError("DEBUG must be false in production")
        if self.ENVIRONMENT == "production" and self.DEMO_MODE and self.ADMIN_EMAIL:
            raise ValueError(
                "DEMO_MODE cannot be enabled alongside ADMIN_EMAIL in production; "
                "use separate deployments and databases for public demo and private data."
            )
        if bool(self.ADMIN_EMAIL) != bool(self.ADMIN_PASSWORD):
            raise ValueError("Set both ADMIN_EMAIL and ADMIN_PASSWORD")
        if self.ADMIN_PASSWORD and len(self.ADMIN_PASSWORD) < 16:
            raise ValueError("ADMIN_PASSWORD must contain at least 16 characters")
        if self.DATABASE_URL.startswith("postgres://"):
            self.DATABASE_URL = self.DATABASE_URL.replace("postgres://", "postgresql://", 1)
        return self

    # --- Database ---
    DATABASE_URL: str = "postgresql+psycopg2://postgres:postgres@localhost:5432/complaints_db"
    DB_POOL_SIZE: int = Field(default=5, ge=1, le=50)
    DB_MAX_OVERFLOW: int = Field(default=5, ge=0, le=50)
    DB_POOL_RECYCLE_SECONDS: int = Field(default=300, ge=30, le=3600)
    DB_POOL_TIMEOUT_SECONDS: int = Field(default=10, ge=1, le=60)
    DB_CONNECT_TIMEOUT_SECONDS: int = Field(default=10, ge=1, le=60)
    DB_STATEMENT_TIMEOUT_MS: int = Field(default=15000, ge=1000, le=120000)

    # --- Groq / LLM ---
    # NOTE: the assignment's originally-specified models (gemma2-9b-it,
    # llama-3.3-70b-versatile) have since been deprecated/scheduled for
    # shutdown by Groq (see https://console.groq.com/docs/deprecations,
    # checked 2026-08-08). Using their currently-recommended, non-deprecated
    # replacements instead. If Groq's lineup changes again, check that page
    # and update these two defaults (or override via .env — nothing else in
    # the codebase needs to change, since llm_client.py takes the model name
    # as a parameter rather than hardcoding it).
    GROQ_API_KEY: str = ""
    GROQ_EXTRACTION_MODEL: str = "openai/gpt-oss-20b"
    GROQ_REASONING_MODEL: str = "openai/gpt-oss-120b"
    LLM_MAX_RETRIES: int = Field(default=2, ge=0, le=5)
    LLM_TIMEOUT_SECONDS: float = Field(default=30.0, gt=0.0, le=120.0)
    LLM_CONNECT_TIMEOUT_SECONDS: float = Field(default=5.0, gt=0.0, le=30.0)
    LLM_BACKOFF_BASE_SECONDS: float = Field(default=0.5, ge=0.0, le=10.0)
    LLM_BACKOFF_MAX_SECONDS: float = Field(default=8.0, gt=0.0, le=30.0)
    LLM_WORKFLOW_MAX_CALLS: int = Field(default=6, ge=1, le=30)
    LLM_WORKFLOW_DEADLINE_SECONDS: float = Field(default=45.0, gt=0.0, le=300.0)
    LLM_MAX_CONCURRENT_REQUESTS: int = Field(default=4, ge=1, le=32)

    # --- Uploads ---
    MAX_UPLOAD_SIZE_MB: int = 10
    MAX_PDF_PAGES: int = Field(default=50, ge=1, le=500)
    MAX_DOCX_UNCOMPRESSED_BYTES: int = Field(default=25 * 1024 * 1024, ge=1024 * 1024)
    MAX_DOCX_ARCHIVE_ENTRIES: int = Field(default=500, ge=10, le=10000)
    ALLOWED_UPLOAD_EXTENSIONS: tuple[str, ...] = (".pdf", ".docx", ".txt", ".eml")
    UPLOAD_STORAGE_DIR: str = "./uploaded_documents"

    # --- CORS ---
    CORS_ORIGINS: list[str] = ["http://localhost:5173", "http://localhost:3000"]


@lru_cache
def get_settings() -> Settings:
    """
    Cached so Settings() — which reads .env and validates types — only runs
    once per process, not on every request that depends on it.
    """
    return Settings()


settings = get_settings()

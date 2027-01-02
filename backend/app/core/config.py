"""
OpsPilot – Centralized Application Configuration
=================================================
All settings are read from environment variables or a .env file at startup.
Secrets are NEVER hardcoded. Required production settings raise a Pydantic
ValidationError immediately if absent, preventing silent misconfiguration.

Usage
-----
Anywhere in the application, obtain the shared Settings singleton via::

    from app.core.config import get_settings
    settings = get_settings()

The lru_cache wrapper ensures environment variables are read exactly once.
In tests, call ``get_settings.cache_clear()`` to reload from a modified env.

Architecture Decisions Implemented
-----------------------------------
ADR-001  Redis 7 + Celery 5.x exclusively (no RabbitMQ).
ADR-002  Async FastAPI + asyncpg driver.
ADR-004  PostgreSQL 16 + Composite Tenant Keys + RLS SET LOCAL.
ADR-010  Argon2id password hashing + HS256 JWT tokens only.
ADR-011  Resource-aware local Docker Compose profiles.
"""

from __future__ import annotations

from functools import lru_cache
from secrets import token_urlsafe
from typing import Literal
from uuid import UUID

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ModelSettings(BaseSettings):
    """Model policy can be validated independently of database configuration."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    OPENAI_API_KEY: SecretStr | None = Field(default=None, repr=False)
    LLM_ROUTINE_MODEL: str = "gpt-4.1-mini"
    LLM_COMPLEX_MODEL: str = "gpt-4.1"
    EMBEDDING_MODEL: str = "text-embedding-3-small"
    EMBEDDING_DIMENSIONS: int = Field(default=1536, ge=1, le=3072)
    LLM_INPUT_TOKEN_BUDGET: int = Field(default=4096, ge=1, le=100000)
    LLM_OUTPUT_TOKEN_BUDGET: int = Field(default=1024, ge=1, le=16384)
    LLM_MAX_TOOL_CALLS: int = Field(default=4, ge=0, le=20)
    LLM_TIMEOUT_SECONDS: float = Field(default=30, ge=1, le=120)
    LLM_MAX_RETRIES: int = Field(default=2, ge=0, le=5)
    EMBEDDING_CACHE_TTL_SECONDS: int = Field(default=86400, ge=60, le=2592000)
    LLM_INPUT_USD_PER_MILLION: float = Field(default=0, ge=0)
    LLM_OUTPUT_USD_PER_MILLION: float = Field(default=0, ge=0)
    EMBEDDING_USD_PER_MILLION: float = Field(default=0, ge=0)


class Settings(ModelSettings):
    """
    Application settings loaded from environment variables or .env.

    Required fields (must be supplied – no defaults):
      - DATABASE_URL   : PostgreSQL connection string.
      - JWT_SECRET_KEY : HS256 signing key for JWT tokens.

    All other settings have safe defaults for local development.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",  # Silently ignore unknown env vars
    )

    # -------------------------------------------------------------------------
    # Application Identity
    # -------------------------------------------------------------------------
    APP_NAME: str = "OpsPilot"
    APP_VERSION: str = "0.1.0"
    APP_ENV: Literal["demo", "development", "test", "staging", "production"] = "development"
    DEBUG: bool = Field(
        default=False,
        validation_alias=AliasChoices("OPSPILOT_DEBUG", "DEBUG"),
    )

    # -------------------------------------------------------------------------
    # API Configuration
    # -------------------------------------------------------------------------
    API_V1_PREFIX: str = "/api/v1"

    # -------------------------------------------------------------------------
    # PostgreSQL (Async – asyncpg driver required)
    #
    # DATABASE_URL must use postgresql+asyncpg:// scheme.
    # A plain postgresql:// URL is automatically upgraded by the validator.
    # TEST_DATABASE_URL isolates automated test runs from the dev database.
    # Alembic migrations use a synchronous URL derived via sync_database_url.
    # -------------------------------------------------------------------------
    DATABASE_URL: str | None = None  # Required outside standalone demo mode
    TEST_DATABASE_URL: str | None = None  # Optional; used in pytest
    MIGRATION_DATABASE_URL: str | None = None  # Optional schema-owner URL for Alembic

    DB_POOL_SIZE: int = Field(default=20, ge=1, le=100)
    DB_MAX_OVERFLOW: int = Field(default=10, ge=0, le=50)
    DB_POOL_PRE_PING: bool = True
    DB_POOL_RECYCLE: int = Field(default=3600, ge=60)  # seconds

    # -------------------------------------------------------------------------
    # Redis (ADR-001: Redis 7 for cache, broker, pub/sub, and stream buffering)
    # -------------------------------------------------------------------------
    REDIS_URL: str = "redis://localhost:6379/0"
    QDRANT_URL: str = "http://localhost:6333"
    QDRANT_API_KEY: SecretStr | None = Field(default=None, repr=False)
    QDRANT_COLLECTION: str = "opspilot_knowledge_base"
    QDRANT_TIMEOUT_SECONDS: int = Field(default=10, ge=1, le=120)
    KNOWLEDGE_MAX_FILE_BYTES: int = Field(default=5242880, ge=1024, le=5242880)
    KNOWLEDGE_CHUNK_WORDS: int = Field(default=512, ge=64, le=2048)
    KNOWLEDGE_CHUNK_OVERLAP: int = Field(default=64, ge=0, le=512)
    KNOWLEDGE_SEMANTIC_CHUNKING: bool = False
    INVESTIGATION_MAX_CYCLES: int = Field(default=3, ge=1, le=5)
    INVESTIGATION_MAX_SECONDS: int = Field(default=85, ge=10, le=90)
    INVESTIGATION_TOOL_TIMEOUT_SECONDS: int = Field(default=12, ge=1, le=30)
    SIMULATED_REMEDIATION_ENABLED: bool = False
    REMEDIATION_EXECUTION_TIMEOUT_SECONDS: float = Field(default=10, ge=1, le=60)
    REMEDIATION_APPROVAL_MINUTES: int = Field(default=30, ge=1, le=120)

    # A Phase 03 local Collector is provisioned for one trusted organization.
    TELEMETRY_ORGANIZATION_ID: UUID | None = None
    TELEMETRY_PROMETHEUS_URL: str = "http://prometheus:9090"
    TELEMETRY_LOKI_URL: str = "http://loki:3100"
    TELEMETRY_TEMPO_URL: str = "http://tempo:3200"

    @field_validator("TELEMETRY_ORGANIZATION_ID", mode="before")
    @classmethod
    def _empty_telemetry_organization(cls, value: object) -> object:
        return None if value == "" else value

    # -------------------------------------------------------------------------
    # JWT Authentication
    # ADR-010: HS256 exclusively. Asymmetric key support is Phase 10 scope.
    # Access tokens are short-lived (15 min default).
    # -------------------------------------------------------------------------
    JWT_SECRET_KEY: str = Field(default_factory=lambda: token_urlsafe(48))
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=15, ge=1, le=60)

    # -------------------------------------------------------------------------
    # CORS
    # -------------------------------------------------------------------------
    CORS_ORIGINS: list[str] = [
        "http://localhost:3000",  # React CRA default
        "http://localhost:5173",  # Vite default
    ]
    CORS_ALLOW_CREDENTIALS: bool = True

    # -------------------------------------------------------------------------
    # Logging
    # -------------------------------------------------------------------------
    LOG_LEVEL: str = "INFO"

    # =========================================================================
    # Field Validators
    # =========================================================================

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def _coerce_database_url(cls, value: object) -> str | None:
        """
        Ensure DATABASE_URL uses the asyncpg driver scheme required by
        SQLAlchemy's create_async_engine.

        Accepts:
          postgresql://...           → rewritten to postgresql+asyncpg://...
          postgresql+asyncpg://...   → accepted as-is

        Rejects all other schemes (MySQL, SQLite, etc.).
        """
        if value is None or value == "":
            return None
        return cls._validate_postgres_async_url(value, field_name="DATABASE_URL")

    @field_validator("TEST_DATABASE_URL", "MIGRATION_DATABASE_URL", mode="before")
    @classmethod
    def _coerce_optional_database_url(cls, value: object, info: object) -> str | None:
        """
        Validate and coerce optional database URLs to postgresql+asyncpg://.
        """
        if value is None or value == "":
            return None
        field_name = getattr(info, "field_name", "DATABASE_URL")
        return cls._validate_postgres_async_url(value, field_name=field_name)

    @staticmethod
    def _validate_postgres_async_url(value: object, *, field_name: str) -> str:
        """Validate a PostgreSQL URL and normalise its driver to asyncpg."""
        if not isinstance(value, str):
            raise ValueError(f"{field_name} must be a string.")
        if value.startswith("postgresql+asyncpg://"):
            return value
        if value.startswith("postgresql://"):
            return value.replace("postgresql://", "postgresql+asyncpg://", 1)
        scheme = value.split("://")[0] if "://" in value else value[:30]
        raise ValueError(
            f"{field_name} scheme '{scheme}://' is not supported. "
            "Use 'postgresql://' or 'postgresql+asyncpg://'."
        )

    @field_validator("JWT_ALGORITHM", mode="before")
    @classmethod
    def _enforce_hs256(cls, value: object) -> str:
        """
        Enforce HS256 per ADR-010.
        Asymmetric algorithms (RS256, ES256) are deferred to Phase 10.
        This guard prevents accidental misconfiguration in deployment.
        """
        if value != "HS256":
            raise ValueError(
                f"JWT_ALGORITHM must be 'HS256' per ADR-010. "
                f"Received: {value!r}. "
                "Asymmetric algorithm support is planned for Phase 10."
            )
        return "HS256"

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def _normalise_log_level(cls, value: object) -> str:
        """Normalise and validate LOG_LEVEL against standard Python logging levels."""
        if not isinstance(value, str):
            raise ValueError("LOG_LEVEL must be a string.")
        normalised = value.upper()
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if normalised not in allowed:
            raise ValueError(f"LOG_LEVEL must be one of {sorted(allowed)}. Received: {value!r}.")
        return normalised

    # =========================================================================
    # Cross-field Validation
    # =========================================================================

    @model_validator(mode="after")
    def _validate_production_secrets(self) -> Settings:
        """
        Enforce minimum security requirements in production.
        A short JWT secret in production is a critical misconfiguration.

        Generate a secure key with:
            python -c "import secrets; print(secrets.token_hex(32))"
        """
        if self.APP_ENV != "demo" and not self.DATABASE_URL:
            raise ValueError("DATABASE_URL is required outside standalone demo mode.")
        if self.APP_ENV != "demo" and "JWT_SECRET_KEY" not in self.model_fields_set:
            raise ValueError("JWT_SECRET_KEY is required outside standalone demo mode.")
        if self.APP_ENV == "production" and (
            len(self.JWT_SECRET_KEY) < 32
            or "CHANGE_ME" in self.JWT_SECRET_KEY.upper()
        ):
            raise ValueError(
                "JWT_SECRET_KEY must be at least 32 characters in production. "
                'Generate one with: python -c "import secrets; print(secrets.token_hex(32))"'
            )
        return self

    # =========================================================================
    # Convenience Properties
    # =========================================================================

    @property
    def is_development(self) -> bool:
        """True when running in local development mode."""
        return self.APP_ENV == "development"

    @property
    def is_test(self) -> bool:
        """True when running in automated test mode."""
        return self.APP_ENV == "test"

    @property
    def is_production(self) -> bool:
        """True when running in production mode."""
        return self.APP_ENV == "production"

    def validate_runtime_integrations(self) -> None:
        """Fail at production startup before any external clients are initialized."""
        if self.APP_ENV != "production":
            return
        missing = []
        if self.OPENAI_API_KEY is None or not self.OPENAI_API_KEY.get_secret_value():
            missing.append("OPENAI_API_KEY")
        if self.TELEMETRY_ORGANIZATION_ID is None:
            missing.append("TELEMETRY_ORGANIZATION_ID")
        if "REDIS_URL" not in self.model_fields_set:
            missing.append("REDIS_URL")
        if "QDRANT_URL" not in self.model_fields_set:
            missing.append("QDRANT_URL")
        if missing:
            raise ValueError("Production integrations require explicit configuration: " + ", ".join(missing))

    @property
    def async_database_url(self) -> str:
        """
        Canonical asyncpg database URL for the active runtime environment.
        When APP_ENV == 'test' and TEST_DATABASE_URL is configured, returns
        TEST_DATABASE_URL to guarantee test/development isolation.
        """
        if self.is_test and self.TEST_DATABASE_URL is not None:
            return self.TEST_DATABASE_URL
        if self.DATABASE_URL is None:
            raise ValueError("DATABASE_URL is unavailable in standalone demo mode.")
        return self.DATABASE_URL

    @property
    def sync_database_url(self) -> str:
        """
        Synchronous PostgreSQL URL for Alembic migration scripts.
        In test mode, always targets TEST_DATABASE_URL; otherwise prefers
        MIGRATION_DATABASE_URL (schema-owner role) when configured.
        """
        if self.is_test and self.TEST_DATABASE_URL is not None:
            source_url = self.TEST_DATABASE_URL
        elif self.MIGRATION_DATABASE_URL is not None:
            source_url = self.MIGRATION_DATABASE_URL
        else:
            source_url = self.DATABASE_URL
        if source_url is None:
            raise ValueError("DATABASE_URL is unavailable in standalone demo mode.")
        return source_url.replace("postgresql+asyncpg://", "postgresql://", 1)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """
    Return the application Settings singleton.

    The lru_cache guarantees that environment variables are read and validated
    exactly once per process lifetime. This avoids redundant I/O on every
    request and prevents subtle timing issues in concurrent startup.

    Testing
    -------
    To reload settings from a modified environment within a test:

        from app.core.config import get_settings
        get_settings.cache_clear()
        # Set new env vars here
        settings = get_settings()   # Fresh instance
    """
    return Settings()

import hashlib
import logging
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "AI Ops Hub"
    APP_VERSION: str = "2.0.0"
    API_V1_PREFIX: str = "/api/v1"

    DATABASE_URL: str = "postgresql+asyncpg://aiops:aiops_change_me_2026@postgres:5432/aiops"
    REDIS_URL: str = "redis://redis:6379/0"

    JWT_SECRET_KEY: str = "change-this-jwt-secret-key-to-32-plus-random-chars-2026"
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 720

    VAULT_MASTER_KEY: str = "change-this-vault-master-key-to-32-plus-random-chars-2026"

    ADMIN_INIT_PASSWORD: str = "Admin!2026"
    ENABLE_DEMO_SEED: bool = False
    DEMO_SSH_USER: str = "opsadmin"
    DEMO_SSH_PASSWORD: str = "OpsDemo!2026"

    CORS_ORIGINS: str = "http://localhost:5173,http://localhost:8080,http://localhost:8090"
    ENABLE_API_DOCS: bool = True
    ENFORCE_REVIEW_SOD: bool = True
    LLM_TIMEOUT_SEC: int = 45

    SSH_CONNECT_TIMEOUT_SEC: int = 10
    BATCH_PROBE_CONCURRENCY: int = 10
    ENABLE_METRIC_SAMPLER: bool = True
    METRIC_SAMPLE_INTERVAL_SEC: int = 30
    ENABLE_SCHEDULER: bool = True
    SCHEDULER_POLL_INTERVAL_SEC: int = 30
    EMBEDDING_MODEL_NAME: str = ""
    PUBLIC_PORTAL_URL: str = ""

    def vault_aes_key(self) -> bytes:
        """Derive a deterministic 32-byte AES-256 key from VAULT_MASTER_KEY."""
        return hashlib.sha256(self.VAULT_MASTER_KEY.encode("utf-8")).digest()

    def cors_origins_list(self) -> list[str]:
        """Parse comma-separated CORS whitelist origins (disallows wildcard)."""
        return [
            origin.strip()
            for origin in self.CORS_ORIGINS.split(",")
            if origin.strip() and origin.strip() != "*"
        ]


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    if "change-this" in s.VAULT_MASTER_KEY:
        logger.warning("VAULT_MASTER_KEY is using a template default; override it in production .env")
    if "change-this" in s.JWT_SECRET_KEY:
        logger.warning("JWT_SECRET_KEY is using a template default; override it in production .env")
    return s


settings = get_settings()

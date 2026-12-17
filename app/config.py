"""
Configuration management for Notify Hub
"""
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import List, Optional
import os


class Settings(BaseSettings):
    """API configuration settings"""

    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
        extra="ignore",
    )

    # ============================================================
    # SQLite Database Settings
    # ============================================================
    sqlite_path: str = os.getenv("SQLITE_PATH", "./notify.db")

    # ============================================================
    # API Settings
    # ============================================================
    api_title: str = "Notify Hub"
    api_version: str = "1.0.0"
    api_description: str = (
        "Self-hosted notification hub - webhook, email and log channels "
        "with delivery log and automatic retries"
    )

    host: str = os.getenv("API_HOST", os.getenv("HOST", "0.0.0.0"))
    port: int = int(os.getenv("API_PORT", os.getenv("PORT", "8000")))
    reload: bool = os.getenv("API_RELOAD", os.getenv("RELOAD", "false")).lower() == "true"

    # ============================================================
    # CORS Settings
    # ============================================================
    cors_origins_raw: str = os.getenv(
        "CORS_ORIGINS",
        "http://localhost,http://127.0.0.1,http://localhost:5500,"
        "http://localhost:3000,http://localhost:8000"
    )
    cors_allow_origin_regex: Optional[str] = os.getenv(
        "CORS_ALLOW_ORIGIN_REGEX",
        r"^https://[a-z0-9-]+\.trycloudflare\.com$"
    )
    cors_allow_credentials: bool = True
    cors_allow_methods: List[str] = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
    cors_allow_headers: List[str] = ["*"]

    @property
    def cors_origins(self) -> List[str]:
        return [o.strip() for o in self.cors_origins_raw.split(",") if o.strip()]

    # ============================================================
    # Authentication Settings
    # ============================================================
    # Empty = open (development). Set API_KEY to require X-API-Key on every call.
    api_key: str = os.getenv("API_KEY", "")

    # ============================================================
    # Delivery worker
    # ============================================================
    worker_enabled: bool = os.getenv("WORKER_ENABLED", "true").lower() == "true"
    worker_interval: float = float(os.getenv("WORKER_INTERVAL", "2"))
    max_attempts: int = int(os.getenv("MAX_ATTEMPTS", "3"))
    retry_backoff_seconds: float = float(os.getenv("RETRY_BACKOFF_SECONDS", "5"))
    webhook_timeout: float = float(os.getenv("WEBHOOK_TIMEOUT", "10"))

    # ============================================================
    # Global test mode
    # ============================================================
    # When true every channel reports success without doing any real I/O.
    # Handy for local demos and CI.
    dry_run: bool = os.getenv("DRY_RUN", "false").lower() == "true"

    # ============================================================
    # SMTP (email channel)
    # ============================================================
    smtp_enabled: bool = os.getenv("SMTP_ENABLED", "false").lower() == "true"
    smtp_host: str = os.getenv("SMTP_HOST", "")
    smtp_port: int = int(os.getenv("SMTP_PORT", "587"))
    smtp_user: str = os.getenv("SMTP_USER", "")
    smtp_password: str = os.getenv("SMTP_PASSWORD", "")
    smtp_from: str = os.getenv("SMTP_FROM", "notifications@localhost")
    smtp_starttls: bool = os.getenv("SMTP_STARTTLS", "true").lower() == "true"
    smtp_ssl: bool = os.getenv("SMTP_SSL", "false").lower() == "true"
    smtp_timeout: float = float(os.getenv("SMTP_TIMEOUT", "15"))

    # ============================================================
    # Pagination
    # ============================================================
    default_page_size: int = 50
    max_page_size: int = 500


settings = Settings()

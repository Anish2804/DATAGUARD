"""Application settings loaded from environment variables (prefix-free, see .env.example)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "DATAGUARD"
    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    log_json: bool = True

    database_url: str = "postgresql+psycopg://dataguard:dataguard_dev_password@localhost:5434/dataguard"
    redis_url: str = "redis://localhost:6381/0"
    task_execution_mode: Literal["celery", "inline"] = "inline"

    data_dir: Path = Path("./var")
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173", "http://localhost:3000"])

    # Resource limits
    max_upload_bytes: int = 512 * 1024 * 1024
    max_record_count: int = 20_000_000
    chunk_size: int = 50_000
    csv_block_size_bytes: int = 8 * 1024 * 1024
    json_max_depth: int = 5
    processing_timeout_seconds: int = 1800
    max_issues_per_rule: int = 5_000
    max_malformed_records_stored: int = 1_000
    artifact_retention_days: int = 30

    # Profiling limits (see DESIGN_DECISIONS.md D14)
    profile_exact_limit: int = 5_000_000
    profile_max_distinct: int = 1_000_000
    profile_max_freq_keys: int = 50_000
    profile_pattern_sample: int = 50_000
    profile_type_threshold: float = 0.95

    null_tokens: list[str] = Field(default_factory=lambda: ["", "NULL", "null", "NA", "N/A", "NaN", "None"])

    worker_metrics_port: int = 9100

    # Single-container deployment: serve the built frontend from the API process
    frontend_dir: Path | None = None
    # Public demo without accounts (app/demo.py)
    public_demo: bool = False
    demo_writes_per_minute: int = 20
    demo_writes_per_hour: int = 200
    demo_max_waiting_jobs: int = 4
    demo_max_visitor_datasets: int = 40
    demo_max_visitor_jobs: int = 100
    demo_retention_hours: int = 24
    # Several instances that share only the database (e.g. Vercel): files go through PostgreSQL, jobs run in the request
    stateless_instances: bool = False

    @field_validator("database_url")
    @classmethod
    def _use_psycopg3(cls, v: str) -> str:
        """Hosting providers hand out postgres:// or postgresql:// URLs."""
        scheme, sep, rest = v.partition("://")
        return f"postgresql+psycopg://{rest}" if sep and scheme in ("postgres", "postgresql") else v

    @field_validator("chunk_size")
    @classmethod
    def _chunk_bounds(cls, v: int) -> int:
        if not 100 <= v <= 1_000_000:
            raise ValueError("chunk_size must be between 100 and 1,000,000")
        return v

    @property
    def storage_dir(self) -> Path:
        return (self.data_dir / "storage").resolve()

    @property
    def artifacts_dir(self) -> Path:
        return (self.data_dir / "artifacts").resolve()

    @property
    def tmp_dir(self) -> Path:
        return (self.data_dir / "tmp").resolve()

    def ensure_dirs(self) -> None:
        for d in (self.storage_dir, self.artifacts_dir, self.tmp_dir):
            d.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()

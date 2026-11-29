"""Test fixtures.

Integration tests use a real PostgreSQL database (`<db>_test`), created on demand and migrated with
Alembic. Tables are truncated between tests. Jobs run inline (TASK_EXECUTION_MODE=inline).
"""

from __future__ import annotations

import io
import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pandas as pd
import pytest

_TMP = Path(tempfile.mkdtemp(prefix="dataguard-tests-"))
_BASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://dataguard:dataguard_dev_password@localhost:5434/dataguard_test"
)
os.environ["DATABASE_URL"] = _BASE_URL
os.environ["DATA_DIR"] = str(_TMP)
os.environ["TASK_EXECUTION_MODE"] = "inline"
os.environ["ENVIRONMENT"] = "test"
os.environ["LOG_JSON"] = "false"
os.environ["LOG_LEVEL"] = "WARNING"

BACKEND = Path(__file__).resolve().parents[1]


def _ensure_database(url: str) -> None:
    import psycopg
    from sqlalchemy.engine import make_url

    u = make_url(url)
    admin = u.set(drivername="postgresql", database="postgres")
    with psycopg.connect(admin.render_as_string(hide_password=False), autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (u.database,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{u.database}"')


@pytest.fixture(scope="session")
def database() -> Iterator[None]:
    from alembic import command
    from alembic.config import Config

    _ensure_database(_BASE_URL)
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield


@pytest.fixture
def db(database: None) -> Iterator[None]:
    from sqlalchemy import text

    from app.db.models import Base
    from app.db.session import get_engine

    yield
    with get_engine().begin() as conn:
        tables = ", ".join(t.name for t in reversed(Base.metadata.sorted_tables) if t.name != "validation_rules")
        conn.execute(text(f"TRUNCATE {tables} CASCADE"))


@pytest.fixture
def client(db: None) -> Iterator[object]:
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture
def settings():  # noqa: ANN201
    from app.core.config import get_settings

    return get_settings()


# ------------------------------------------------------------------------------------- data helpers


def csv_bytes(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False, lineterminator="\n").encode()


@pytest.fixture(scope="session")
def small_customer() -> tuple[pd.DataFrame, dict]:
    from benchmarks.generate_dataset import generate

    return generate(2_000, seed=7)


@pytest.fixture(scope="session")
def labelled_dir() -> Path:
    from benchmarks.generate_dataset import generate, write_all

    out = _TMP / "labelled"
    df, labels = generate(20_000, seed=11)
    write_all(df, labels, out, seed=11)
    return out


def upload(client, data: bytes, name: str, fmt: str | None = None, **form: str):  # noqa: ANN001, ANN201
    files = {"file": (name, io.BytesIO(data), "application/octet-stream")}
    payload = {k: v for k, v in {"file_format": fmt, **form}.items() if v is not None}
    return client.post("/api/v1/datasets/upload", files=files, data=payload)

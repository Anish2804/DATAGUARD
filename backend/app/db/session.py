"""Engine and session factory."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.db import scope as _scope  # noqa: F401 - registers the visitor filter on every Session


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    if settings.stateless_instances:  # many small instances behind a transaction-mode connection pooler
        return create_engine(
            settings.database_url,
            pool_pre_ping=True,
            pool_size=3,
            max_overflow=7,
            connect_args={"prepare_threshold": None},
        )
    return create_engine(settings.database_url, pool_pre_ping=True, pool_size=10, max_overflow=10)


@lru_cache
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


@contextmanager
def session_scope() -> Iterator[Session]:
    session = get_sessionmaker()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db() -> Iterator[Session]:
    """FastAPI dependency."""
    session = get_sessionmaker()()
    try:
        yield session
    finally:
        session.close()

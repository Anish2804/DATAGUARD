"""Share files between instances that have no common disk (STATELESS_INSTANCES=true).

The local data directory stays the working copy. Every uploaded file and artifact is also stored, compressed, in
PostgreSQL, and fetched again by an instance that does not have it. In normal deployments these functions do nothing.
"""

from __future__ import annotations

import os
import uuid
import zlib
from collections.abc import Iterable
from pathlib import Path

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import StoredFile


def _key(settings: Settings, path: str | Path) -> str:
    return Path(path).resolve().relative_to(settings.data_dir.resolve()).as_posix()


def publish(db: Session, settings: Settings, path: Path) -> None:
    if settings.stateless_instances:
        db.merge(StoredFile(key=_key(settings, path), content=zlib.compress(path.read_bytes(), 1)))


def ensure_local(db: Session, settings: Settings, path: Path) -> Path:
    if settings.stateless_instances and not path.exists():
        stored = db.get(StoredFile, _key(settings, path))
        if stored is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_name(f"{path.name}.{uuid.uuid4().hex}.part")
            partial.write_bytes(zlib.decompress(stored.content))
            os.replace(partial, path)  # atomic: parallel requests never see half a file
    return path


def forget(db: Session, settings: Settings, paths: Iterable[str | Path]) -> None:
    if settings.stateless_instances:
        db.execute(delete(StoredFile).where(StoredFile.key.in_([_key(settings, p) for p in paths])))

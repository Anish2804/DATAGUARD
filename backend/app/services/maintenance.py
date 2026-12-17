"""File cleanup policies: expired artifacts and stale temporary uploads."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.config import Settings, get_settings
from app.db.models import ProcessingArtifact
from app.db.session import session_scope
from app.ingestion.storage import remove_file
from app.services import filestore

TMP_MAX_AGE_SECONDS = 24 * 3600


def cleanup_expired(settings: Settings | None = None) -> dict[str, int]:
    settings = settings or get_settings()
    cutoff = datetime.now(UTC) - timedelta(days=settings.artifact_retention_days)
    removed_artifacts = 0
    with session_scope() as db:
        for a in db.execute(select(ProcessingArtifact).where(ProcessingArtifact.created_at < cutoff)).scalars():
            remove_file(settings.artifacts_dir, a.storage_path)
            filestore.forget(db, settings, [a.storage_path])
            db.delete(a)
            removed_artifacts += 1
    removed_tmp = 0
    if settings.tmp_dir.exists():
        now = time.time()
        for p in settings.tmp_dir.iterdir():
            if p.is_file() and now - p.stat().st_mtime > TMP_MAX_AGE_SECONDS:
                p.unlink(missing_ok=True)
                removed_tmp += 1
    return {"artifacts_removed": removed_artifacts, "temp_files_removed": removed_tmp}

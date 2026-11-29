"""Job-scoped log events persisted in processing_logs (also emitted to the structured log)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import ProcessingLog
from app.db.session import session_scope

log = get_logger("app.jobs")


def job_log(job_id: uuid.UUID, level: str, message: str, **metadata: Any) -> None:
    getattr(log, level.lower(), log.info)(message, extra={"job_id": str(job_id), **metadata})
    try:
        with session_scope() as db:
            db.add(ProcessingLog(job_id=job_id, level=level.upper(), message=message[:2000], metadata_=metadata))
    except Exception:  # noqa: BLE001 - logging must never break a job
        log.exception("could not persist job log", extra={"job_id": str(job_id)})


def job_logs(db: Session, job_id: uuid.UUID) -> list[ProcessingLog]:
    return list(
        db.execute(
            select(ProcessingLog).where(ProcessingLog.job_id == job_id).order_by(ProcessingLog.created_at)
        ).scalars()
    )

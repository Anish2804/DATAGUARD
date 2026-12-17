"""Dispatch jobs to Celery or run them inline (TASK_EXECUTION_MODE, D12). Only the job id is sent."""

from __future__ import annotations

import uuid
from collections.abc import Callable

from fastapi import BackgroundTasks

from app.core.config import get_settings
from app.core.logging import get_logger
from app.demo import jobs as demo_jobs

log = get_logger(__name__)


def _inline(kind: str) -> Callable[[str], str]:
    from app.services.cleaning import run_cleaning
    from app.services.profiling import run_profiling
    from app.services.validation import run_validation

    return {"profile": run_profiling, "validate": run_validation, "clean": run_cleaning}[kind]


def dispatch(kind: str, job_id: uuid.UUID, background: BackgroundTasks | None = None) -> None:
    settings = get_settings()
    if settings.task_execution_mode == "celery":
        from app.workers.celery_app import celery_app

        celery_app.send_task(f"dataguard.{kind}", args=[str(job_id)])
        log.info("job dispatched", extra={"kind": kind, "job_id": str(job_id), "mode": "celery"})
    elif settings.stateless_instances:
        # The instance may be paused as soon as the response is sent, so finish the job first.
        demo_jobs.wrap(_inline(kind))(str(job_id))
    elif background is not None:
        job = _inline(kind)
        background.add_task(demo_jobs.wrap(job) if settings.public_demo else job, str(job_id))
    else:
        _inline(kind)(str(job_id))

"""Celery tasks: thin wrappers around idempotent service functions."""

from __future__ import annotations

from app.services.cleaning import run_cleaning
from app.services.maintenance import cleanup_expired
from app.services.profiling import run_profiling
from app.services.validation import run_validation
from app.workers.celery_app import celery_app

RETRY = {"autoretry_for": (ConnectionError, OSError), "retry_backoff": True, "retry_kwargs": {"max_retries": 3}}


@celery_app.task(name="dataguard.profile", **RETRY)
def profile_task(job_id: str) -> str:
    return run_profiling(job_id)


@celery_app.task(name="dataguard.validate", **RETRY)
def validate_task(job_id: str) -> str:
    return run_validation(job_id)


@celery_app.task(name="dataguard.clean", **RETRY)
def clean_task(job_id: str) -> str:
    return run_cleaning(job_id)


@celery_app.task(name="dataguard.cleanup")
def cleanup_task() -> dict[str, int]:
    return cleanup_expired()

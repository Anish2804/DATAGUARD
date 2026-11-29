"""Celery application. Only job ids travel through Redis; datasets stay on disk (Module J)."""

from __future__ import annotations

from celery import Celery
from celery.signals import worker_process_init

from app.core.config import get_settings
from app.core.logging import configure_logging

settings = get_settings()

celery_app = Celery("dataguard", broker=settings.redis_url, backend=settings.redis_url, include=["app.workers.tasks"])
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_acks_late=True,  # redelivered if a worker dies mid-task; tasks are idempotent (D11)
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_time_limit=settings.processing_timeout_seconds + 120,
    task_soft_time_limit=settings.processing_timeout_seconds + 60,
    result_expires=3600,
    broker_connection_retry_on_startup=True,
    beat_schedule={"cleanup-expired-artifacts": {"task": "dataguard.cleanup", "schedule": 6 * 3600.0}},
)


@worker_process_init.connect
def _init_worker(**_: object) -> None:  # pragma: no cover - exercised in Docker
    from prometheus_client import start_http_server

    from app.observability.metrics import REGISTRY

    configure_logging(settings.log_level, settings.log_json)
    try:
        start_http_server(settings.worker_metrics_port, registry=REGISTRY)
    except OSError:
        pass  # another worker process in this container already exposes metrics

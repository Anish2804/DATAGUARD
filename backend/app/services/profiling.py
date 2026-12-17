"""Profiling job execution (idempotent; safe under repeated delivery)."""

from __future__ import annotations

import os
import socket
import time
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select

from app.core.config import Settings, get_settings
from app.core.errors import DataGuardError
from app.core.logging import get_logger
from app.db.models import Dataset, DatasetColumn, DatasetStatus, JobStatus, ProfilingJob
from app.db.session import session_scope
from app.ingestion.readers import open_reader
from app.observability.metrics import (
    ACTIVE_JOBS,
    JOB_FAILURES,
    PROCESSING_DURATION,
    PROCESSING_MEMORY,
    RECORDS_PER_SECOND,
    RECORDS_PROCESSED,
)
from app.observability.resources import RssSampler
from app.profiling.profiler import DatasetProfiler, ProfilerLimits
from app.schema_drift.diff import schema_from_profile
from app.services.datasets import dataset_path, reader_options
from app.services.joblog import job_log

log = get_logger(__name__)


def worker_identity() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def claim_job(job: ProfilingJob | object, settings: Settings) -> bool:
    """Return True if this worker may run the job (not terminal, not actively running elsewhere)."""
    status = job.status  # type: ignore[attr-defined]
    if status.is_terminal:
        return False
    if status == JobStatus.RUNNING:
        started = job.started_at  # type: ignore[attr-defined]
        stale = started is None or datetime.now(UTC) - started > timedelta(seconds=settings.processing_timeout_seconds)
        return stale
    return True


def profiler_limits(settings: Settings) -> ProfilerLimits:
    return ProfilerLimits(
        exact_limit=settings.profile_exact_limit,
        max_distinct=settings.profile_max_distinct,
        max_freq_keys=settings.profile_max_freq_keys,
        pattern_sample=settings.profile_pattern_sample,
        type_threshold=settings.profile_type_threshold,
    )


def run_profiling(job_id: uuid.UUID | str, settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    job_id = uuid.UUID(str(job_id))
    with session_scope() as db:
        job = db.execute(select(ProfilingJob).where(ProfilingJob.id == job_id).with_for_update()).scalar_one_or_none()
        if job is None:
            log.warning("profiling job not found", extra={"job_id": str(job_id)})
            return "missing"
        if not claim_job(job, settings):
            return "skipped"
        ds = db.get(Dataset, job.dataset_id)
        if ds is None or ds.status == DatasetStatus.DELETED:
            job.status = JobStatus.CANCELLED
            return "cancelled"
        job.status = JobStatus.RUNNING
        job.started_at = datetime.now(UTC)
        job.attempts += 1
        attempt = job.attempts
        job.worker_id = worker_identity()
        ds.status = DatasetStatus.PROFILING
        ds.profiling_status = JobStatus.RUNNING
        path = dataset_path(settings, ds)
        fmt = ds.file_format
        opts = reader_options(settings, ds)
        native = (ds.schema or {}).get("native")
        dataset_id = ds.id

    job_log(job_id, "INFO", "profiling started", attempt=attempt, worker=worker_identity())
    ACTIVE_JOBS.labels(job_type="profiling").inc()
    t_log = time.perf_counter()
    started = time.perf_counter()
    sampler = RssSampler()
    try:
        reader = open_reader(path, fmt, opts)
        native_types = {c["name"]: c["arrow_type"] for c in (native or {}).get("columns", [])}
        profiler = DatasetProfiler(profiler_limits(settings), native_types)
        for chunk in reader.iter_chunks():
            profiler.update(chunk.df)
            sampler.sample()
            if time.perf_counter() - started > settings.processing_timeout_seconds:
                raise DataGuardError("Profiling exceeded the processing timeout")
        profile = profiler.finalize()
        malformed = reader.report.malformed_count
        if malformed > profile["record_count"]:
            # More than half of the rows could not be parsed: the file is almost certainly not in the
            # detected format. Fail loudly instead of profiling a handful of accidental "records".
            raise DataGuardError(
                f"{malformed} of {malformed + profile['record_count']} rows are malformed; the file does not look "
                f"like valid {fmt.upper()} data"
            )
        if profile["record_count"] == 0:
            raise DataGuardError("Dataset contains no records")
        read_report = reader.report.to_dict()
    except Exception as exc:  # noqa: BLE001 - every failure is persisted, never swallowed
        message = exc.message if isinstance(exc, DataGuardError) else "Internal error during profiling"
        log.exception("profiling failed", extra={"job_id": str(job_id)})
        with session_scope() as db:
            job = db.get(ProfilingJob, job_id)
            ds = db.get(Dataset, dataset_id)
            job.status = JobStatus.FAILED
            job.error_message = message
            job.completed_at = datetime.now(UTC)
            job.duration_ms = (time.perf_counter() - started) * 1000
            if ds is not None:
                ds.status = DatasetStatus.FAILED
                ds.profiling_status = JobStatus.FAILED
                ds.error_message = message
        JOB_FAILURES.labels(job_type="profiling").inc()
        job_log(job_id, "ERROR", f"profiling failed: {message}")
        return "failed"
    finally:
        ACTIVE_JOBS.labels(job_type="profiling").dec()

    elapsed = time.perf_counter() - started
    with session_scope() as db:
        job = db.get(ProfilingJob, job_id)
        ds = db.get(Dataset, dataset_id)
        db.execute(delete(DatasetColumn).where(DatasetColumn.dataset_id == dataset_id))
        for col in profile["columns"]:
            db.add(
                DatasetColumn(
                    dataset_id=dataset_id,
                    position=col["position"],
                    column_name=col["name"],
                    inferred_type=col["inferred_type"],
                    null_count=col["null_count"],
                    unique_count=col["unique_count"],
                    profiling_statistics=col,
                )
            )
        schema = schema_from_profile(profile)
        schema["native"] = native
        ds.schema = schema
        ds.record_count = profile["record_count"]
        ds.column_count = profile["column_count"]
        ds.profile_summary = {k: v for k, v in profile.items() if k != "columns"} | {
            "peak_rss_bytes": sampler.peak,
            "throughput_records_per_second": profile["record_count"] / elapsed,
        }
        ds.ingestion_report = {**(ds.ingestion_report or {}), **read_report}
        ds.status = DatasetStatus.READY
        ds.profiling_status = JobStatus.COMPLETED
        ds.error_message = None
        job.status = JobStatus.COMPLETED
        job.completed_at = datetime.now(UTC)
        job.duration_ms = elapsed * 1000
        job.peak_memory_bytes = sampler.peak
    RECORDS_PROCESSED.labels(job_type="profiling", format=fmt).inc(profile["record_count"])
    PROCESSING_DURATION.labels(job_type="profiling", format=fmt).observe(elapsed)
    RECORDS_PER_SECOND.labels(job_type="profiling", format=fmt).set(profile["record_count"] / elapsed)
    PROCESSING_MEMORY.labels(job_type="profiling").set(sampler.peak)
    log.info(
        "profiling completed",
        extra={"job_id": str(job_id), "records": profile["record_count"], "seconds": round(elapsed, 3)},
    )
    job_log(job_id, "INFO", "profiling completed", seconds=round(time.perf_counter() - t_log, 3))
    return "completed"

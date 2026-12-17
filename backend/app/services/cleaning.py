"""Cleaning job lifecycle."""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pandas as pd
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cleaning.cleaner import Cleaner, CleaningPlan, OutputWriter
from app.core.config import Settings, get_settings
from app.core.errors import ConflictError, DataGuardError, NotFoundError, ValidationConfigError
from app.core.logging import get_logger
from app.db.models import (
    Dataset,
    DatasetColumn,
    DatasetStatus,
    JobStatus,
    ProcessingArtifact,
    ProcessingJob,
    ValidationJob,
)
from app.db.session import session_scope
from app.ingestion.readers import open_reader
from app.ingestion.storage import ensure_within
from app.observability.metrics import ACTIVE_JOBS, JOB_FAILURES, PROCESSING_DURATION, RECORDS_PROCESSED
from app.services import artifacts as art
from app.services import filestore
from app.services.datasets import dataset_path, get_dataset, reader_options
from app.services.joblog import job_log
from app.services.profiling import claim_job, worker_identity

log = get_logger(__name__)


def parse_plan(payload: dict[str, Any]) -> CleaningPlan:
    try:
        return CleaningPlan.model_validate(payload)
    except ValidationError as exc:
        raise ValidationConfigError(
            "Invalid cleaning plan", [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        ) from None


def create_cleaning_job(db: Session, dataset_id: uuid.UUID, payload: dict[str, Any]) -> ProcessingJob:
    ds = get_dataset(db, dataset_id)
    if ds.status not in (DatasetStatus.READY, DatasetStatus.COMPLETED, DatasetStatus.VALIDATING):
        raise ConflictError("Dataset must be profiled before cleaning")
    plan = parse_plan(payload)
    columns = {c["name"] for c in (ds.schema or {}).get("columns", [])}
    for op in plan.operations:
        refs = [getattr(op, "column", None)] + list(getattr(op, "columns", None) or [])
        unknown = [c for c in refs if c and c not in columns]
        if unknown:
            raise ValidationConfigError(f"Operation {op.type} references unknown columns: {unknown}")
        if op.type == "filter_invalid_rows":
            vj = db.get(ValidationJob, uuid.UUID(op.validation_job_id))
            if vj is None or vj.dataset_id != ds.id or vj.status != JobStatus.COMPLETED:
                raise ValidationConfigError("filter_invalid_rows needs a COMPLETED validation job of this dataset")
    job = ProcessingJob(
        dataset_id=ds.id, job_type="CLEANING", status=JobStatus.PENDING, configuration=plan.model_dump(mode="json")
    )
    db.add(job)
    db.commit()
    return job


def get_processing_job(db: Session, job_id: uuid.UUID) -> ProcessingJob:
    job = db.get(ProcessingJob, job_id)
    if job is None:
        raise NotFoundError(f"Processing job {job_id} not found")
    return job


def _invalid_rows(db: Session, settings: Settings, plan: CleaningPlan) -> dict[str, np.ndarray]:
    out: dict[str, np.ndarray] = {}
    for op in plan.operations:
        if op.type != "filter_invalid_rows":
            continue
        a = db.execute(
            select(ProcessingArtifact).where(
                ProcessingArtifact.job_id == uuid.UUID(op.validation_job_id),
                ProcessingArtifact.artifact_type == "invalid_records_csv",
            )
        ).scalar_one_or_none()
        if a is None:
            raise DataGuardError("Invalid-records artifact for the validation job is missing")
        path = filestore.ensure_local(db, settings, ensure_within(settings.artifacts_dir, a.storage_path))
        refs = pd.read_csv(path, usecols=["row_reference"])["row_reference"].to_numpy(dtype=np.int64)
        out[op.validation_job_id] = np.sort(refs)
    return out


def run_cleaning(job_id: uuid.UUID | str, settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    job_id = uuid.UUID(str(job_id))
    with session_scope() as db:
        job = db.execute(select(ProcessingJob).where(ProcessingJob.id == job_id).with_for_update()).scalar_one_or_none()
        if job is None:
            return "missing"
        if not claim_job(job, settings):
            return "skipped"
        ds = db.get(Dataset, job.dataset_id)
        if ds is None or ds.status == DatasetStatus.DELETED:
            job.status = JobStatus.CANCELLED
            return "cancelled"
        job.status, job.started_at = JobStatus.RUNNING, datetime.now(UTC)
        job.attempts += 1
        attempt = job.attempts
        job.worker_id = worker_identity()
        plan = parse_plan(job.configuration)
        stats = {
            c.column_name: c.profiling_statistics
            for c in db.execute(select(DatasetColumn).where(DatasetColumn.dataset_id == ds.id)).scalars()
        }
        columns = [c["name"] for c in (ds.schema or {}).get("columns", [])]
        path, fmt, dataset_id = dataset_path(settings, ds), ds.file_format, ds.id
        opts = reader_options(settings, ds)
        invalid = _invalid_rows(db, settings, plan)

    job_log(job_id, "INFO", "cleaning started", attempt=attempt, worker=worker_identity())
    ACTIVE_JOBS.labels(job_type="cleaning").inc()
    t_log = time.perf_counter()
    t0 = time.perf_counter()
    out_dir = art.reset_job_dir(settings, job_id)
    out_path = out_dir / f"cleaned.{plan.output_format}"
    try:
        cleaner = Cleaner(plan, columns, stats, invalid)
        writer = OutputWriter(out_path, plan.output_format)
        rows_in = 0
        for chunk in open_reader(path, fmt, opts).iter_chunks(columns=columns if fmt in ("json", "ndjson") else None):
            rows_in += chunk.size
            writer.write(cleaner.apply(chunk.df))
        writer.close(columns)
    except Exception as exc:  # noqa: BLE001 - persisted on the job
        message = (
            exc.message
            if isinstance(exc, DataGuardError)
            else (str(exc) if isinstance(exc, ValueError) else "Internal error during cleaning")
        )
        log.exception("cleaning failed", extra={"job_id": str(job_id)})
        with session_scope() as db:
            job = db.get(ProcessingJob, job_id)
            job.status, job.error_message = JobStatus.FAILED, message
            job.completed_at = datetime.now(UTC)
            job.duration_ms = (time.perf_counter() - t0) * 1000
        JOB_FAILURES.labels(job_type="cleaning").inc()
        job_log(job_id, "ERROR", f"cleaning failed: {message}")
        return "failed"
    finally:
        ACTIVE_JOBS.labels(job_type="cleaning").dec()

    elapsed = time.perf_counter() - t0
    with session_scope() as db:
        job = db.get(ProcessingJob, job_id)
        db.query(ProcessingArtifact).filter(ProcessingArtifact.job_id == job_id).delete()
        a = art.register(
            db,
            dataset_id=dataset_id,
            job_id=job_id,
            artifact_type="cleaned_dataset",
            path=out_path,
            metadata={"rows": writer.rows, "format": plan.output_format},
        )
        db.flush()
        job.result = {
            "rows_in": rows_in,
            "rows_out": writer.rows,
            "operations": cleaner.counters,
            "artifact_id": str(a.id),
            "original_dataset_unchanged": True,
        }
        job.status, job.completed_at, job.duration_ms = JobStatus.COMPLETED, datetime.now(UTC), elapsed * 1000
    RECORDS_PROCESSED.labels(job_type="cleaning", format=fmt).inc(rows_in)
    PROCESSING_DURATION.labels(job_type="cleaning", format=fmt).observe(elapsed)
    job_log(job_id, "INFO", "cleaning completed", seconds=round(time.perf_counter() - t_log, 3))
    return "completed"

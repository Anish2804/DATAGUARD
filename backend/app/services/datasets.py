"""Dataset management: upload, listing, metadata, deletion."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

from sqlalchemy import String, cast, delete, func, or_, select
from sqlalchemy.orm import Session, object_session

from app.core.config import Settings
from app.core.errors import ConflictError, ForbiddenError, IngestionError, NotFoundError
from app.core.logging import get_logger
from app.core.visitor import current_visitor
from app.db.models import (
    Dataset,
    DatasetStatus,
    JobStatus,
    ProcessingArtifact,
    ProcessingJob,
    ProcessingLog,
    ProfilingJob,
    SchemaBaseline,
    ValidationJob,
)
from app.ingestion.detect import detect_format
from app.ingestion.readers import ReaderOptions, open_reader
from app.ingestion.storage import ensure_within, promote, remove_file, sanitize_display_name, stream_to_temp
from app.observability.metrics import DATASETS_UPLOADED
from app.services import filestore

log = get_logger(__name__)


def reader_options(settings: Settings, dataset: Dataset | None = None, chunk_size: int | None = None) -> ReaderOptions:
    report = (dataset.ingestion_report or {}) if dataset else {}
    return ReaderOptions(
        chunk_size=chunk_size or settings.chunk_size,
        encoding=report.get("encoding"),
        delimiter=report.get("delimiter"),
        null_tokens=list(settings.null_tokens),
        csv_block_size=settings.csv_block_size_bytes,
        max_malformed_stored=settings.max_malformed_records_stored,
        json_max_depth=settings.json_max_depth,
        max_records=settings.max_record_count,
    )


def dataset_path(settings: Settings, dataset: Dataset) -> Path:
    path = ensure_within(settings.storage_dir, dataset.storage_path)
    db = object_session(dataset)
    return path if db is None else filestore.ensure_local(db, settings, path)


def upload_dataset(
    db: Session,
    settings: Settings,
    stream: BinaryIO,
    filename: str | None,
    declared_format: str | None,
    delimiter: str | None = None,
    encoding: str | None = None,
) -> tuple[Dataset, ProfilingJob]:
    settings.ensure_dirs()
    tmp = stream_to_temp(stream, settings.tmp_dir, settings.max_upload_bytes)
    try:
        detected = detect_format(tmp.path, declared_format, delimiter=delimiter, encoding=encoding)
        opts = reader_options(settings)
        opts.encoding, opts.delimiter = detected.encoding, detected.delimiter
        columns = open_reader(tmp.path, detected.file_format, opts).columns()
        native = open_reader(tmp.path, detected.file_format, opts).native_metadata()
        stored = promote(tmp, settings.storage_dir, detected.file_format)
    except BaseException:
        tmp.path.unlink(missing_ok=True)
        raise
    ds = Dataset(
        filename=sanitize_display_name(filename),
        storage_filename=stored.storage_filename,
        storage_path=str(stored.path),
        file_format=detected.file_format,
        file_size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        record_count=native.get("num_rows"),
        column_count=len(columns),
        schema={
            "columns": [{"name": c, "type": "unknown", "nullable": None, "position": i} for i, c in enumerate(columns)],
            "native": native or None,
        },
        ingestion_report={
            "encoding": detected.encoding,
            "delimiter": detected.delimiter,
            "detected_format": detected.file_format,
        },
        status=DatasetStatus.UPLOADED,
        profiling_status=JobStatus.PENDING,
    )
    db.add(ds)
    filestore.publish(db, settings, stored.path)
    db.flush()
    job = ProfilingJob(dataset_id=ds.id, status=JobStatus.PENDING)
    db.add(job)
    db.commit()
    DATASETS_UPLOADED.labels(format=ds.file_format).inc()
    log.info(
        "dataset uploaded", extra={"dataset_id": str(ds.id), "format": ds.file_format, "bytes": ds.file_size_bytes}
    )
    return ds, job


def get_dataset(db: Session, dataset_id: uuid.UUID, include_deleted: bool = False) -> Dataset:
    ds = db.get(Dataset, dataset_id)
    if ds is None or (ds.status == DatasetStatus.DELETED and not include_deleted):
        raise NotFoundError(f"Dataset {dataset_id} not found")
    return ds


def latest_scores(db: Session, dataset_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
    if not dataset_ids:
        return {}
    sub = (
        select(ValidationJob.dataset_id, func.max(ValidationJob.completed_at).label("ts"))
        .where(ValidationJob.status == JobStatus.COMPLETED, ValidationJob.dataset_id.in_(dataset_ids))
        .group_by(ValidationJob.dataset_id)
        .subquery()
    )
    rows = db.execute(
        select(ValidationJob).join(
            sub, (ValidationJob.dataset_id == sub.c.dataset_id) & (ValidationJob.completed_at == sub.c.ts)
        )
    ).scalars()
    return {j.dataset_id: {"job_id": j.id, "quality_score": j.quality_score} for j in rows}


def list_datasets(
    db: Session, *, search: str | None, file_format: str | None, status: str | None, page: int, page_size: int
) -> tuple[list[Dataset], int]:
    q = select(Dataset).where(Dataset.status != DatasetStatus.DELETED)
    if search:
        like = f"%{search.replace('%', r'\%').replace('_', r'\_')}%"
        q = q.where(or_(Dataset.filename.ilike(like), cast(Dataset.id, String).ilike(like)))
    if file_format:
        q = q.where(Dataset.file_format == file_format)
    if status:
        q = q.where(Dataset.status == status)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    items = db.execute(q.order_by(Dataset.created_at.desc()).offset((page - 1) * page_size).limit(page_size))
    return list(items.scalars()), total


def ensure_writable(ds: Dataset) -> None:
    if current_visitor.get() is not None and ds.owner is None:
        raise ForbiddenError("This sample dataset is shared by all demo visitors and cannot be changed")


def purge_visitor_data(db: Session, settings: Settings) -> None:
    """Public demo: really delete visitor data that is old, deleted, or beyond the newest N (all visitors together)."""
    token = current_visitor.set(None)
    try:
        if not db.scalar(select(func.pg_try_advisory_xact_lock(7203))):
            return  # another request is already cleaning up
        now = datetime.now(UTC)
        expired = now - timedelta(hours=settings.demo_retention_hours)

        def surplus(cls: Any, keep: int) -> Any:
            newest = select(cls.id).where(cls.owner.is_not(None)).order_by(cls.created_at.desc()).limit(keep)
            return cls.owner.is_not(None) & ((cls.created_at < expired) | cls.id.not_in(newest))

        active = select(ValidationJob.dataset_id).where(
            ValidationJob.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
            ValidationJob.created_at > now - timedelta(minutes=10),
        )
        datasets = list(
            db.scalars(
                select(Dataset.id).where(
                    (Dataset.owner.is_not(None) & (Dataset.status == DatasetStatus.DELETED))
                    | (surplus(Dataset, settings.demo_max_visitor_datasets) & Dataset.id.not_in(active))
                )
            )
        )
        jobs: dict[Any, list[uuid.UUID]] = {
            cls: list(db.scalars(select(cls.id).where(surplus(cls, settings.demo_max_visitor_jobs))))
            for cls in (ValidationJob, ProcessingJob, SchemaBaseline)
        }
        job_ids = jobs[ValidationJob] + jobs[ProcessingJob]
        artifacts = db.scalars(
            select(ProcessingArtifact.storage_path).where(
                ProcessingArtifact.dataset_id.in_(datasets) | ProcessingArtifact.job_id.in_(job_ids)
            )
        ).all()
        uploads = db.scalars(select(Dataset.storage_path).where(Dataset.id.in_(datasets))).all()
        filestore.forget(db, settings, [*artifacts, *uploads])
        db.execute(delete(ProcessingArtifact).where(ProcessingArtifact.job_id.in_(job_ids)))
        for cls, ids in jobs.items():
            db.execute(delete(cls).where(cls.id.in_(ids)))
        db.execute(delete(Dataset).where(Dataset.id.in_(datasets)))  # rows that belong to it cascade
        db.execute(delete(ProcessingLog).where(ProcessingLog.created_at < expired))
        db.commit()
        for p in artifacts:
            remove_file(settings.artifacts_dir, p)
        for p in uploads:
            remove_file(settings.storage_dir, p)
    finally:
        db.rollback()  # releases the lock when nothing was committed
        current_visitor.reset(token)


def delete_dataset(db: Session, settings: Settings, dataset_id: uuid.UUID) -> Dataset:
    ds = get_dataset(db, dataset_id)
    ensure_writable(ds)
    running = db.scalar(
        select(func.count())
        .select_from(ValidationJob)
        .where(ValidationJob.dataset_id == ds.id, ValidationJob.status.in_([JobStatus.RUNNING, JobStatus.PENDING]))
    )
    if running:
        raise ConflictError("Dataset has validation jobs in progress; cancel them first")
    remove_file(settings.storage_dir, ds.storage_path)
    filestore.forget(db, settings, [ds.storage_path])
    for art in db.execute(select(ProcessingArtifact).where(ProcessingArtifact.dataset_id == ds.id)).scalars():
        remove_file(settings.artifacts_dir, art.storage_path)
        filestore.forget(db, settings, [art.storage_path])
        db.delete(art)
    ds.status = DatasetStatus.DELETED
    ds.deleted_at = datetime.now(UTC)
    db.commit()
    log.info("dataset deleted", extra={"dataset_id": str(ds.id)})
    return ds


def history(db: Session, dataset_id: uuid.UUID) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for p in db.execute(select(ProfilingJob).where(ProfilingJob.dataset_id == dataset_id)).scalars():
        events.append(
            {
                "job_type": "profiling",
                "job_id": p.id,
                "status": p.status.value,
                "created_at": p.created_at,
                "completed_at": p.completed_at,
                "duration_ms": p.duration_ms,
                "error_message": p.error_message,
            }
        )
    for v in db.execute(select(ValidationJob).where(ValidationJob.dataset_id == dataset_id)).scalars():
        events.append(
            {
                "job_type": "validation",
                "job_id": v.id,
                "status": v.status.value,
                "created_at": v.created_at,
                "completed_at": v.completed_at,
                "duration_ms": v.duration_ms,
                "quality_score": v.quality_score,
                "error_message": v.error_message,
            }
        )
    from app.db.models import ProcessingJob

    for c in db.execute(select(ProcessingJob).where(ProcessingJob.dataset_id == dataset_id)).scalars():
        events.append(
            {
                "job_type": c.job_type.lower(),
                "job_id": c.id,
                "status": c.status.value,
                "created_at": c.created_at,
                "completed_at": c.completed_at,
                "duration_ms": c.duration_ms,
                "error_message": c.error_message,
            }
        )
    return sorted(events, key=lambda e: e["created_at"], reverse=True)


def sample_records(
    settings: Settings, ds: Dataset, offset: int, limit: int, columns: list[str] | None
) -> dict[str, Any]:
    """Return a page of raw records (streamed; stops after the requested page)."""
    reader = open_reader(dataset_path(settings, ds), ds.file_format, reader_options(settings, ds))
    known = (
        reader.columns()
        if ds.file_format != "json" and ds.file_format != "ndjson"
        else [c["name"] for c in (ds.schema or {}).get("columns", [])]
    )
    cols = [c for c in (columns or known) if c in known]
    if columns and len(cols) != len(columns):
        raise IngestionError(f"Unknown columns: {sorted(set(columns) - set(cols))}")
    rows: list[dict[str, Any]] = []
    end = offset + limit
    for chunk in reader.iter_chunks(columns=cols, chunk_size=min(max(end, 1000), 50_000)):
        lo, hi = chunk.offset, chunk.offset + chunk.size
        if hi <= offset:
            continue
        part = chunk.df.iloc[max(offset - lo, 0) : max(min(end, hi) - lo, 0)]
        part = part.astype(object).where(part.notna(), None)
        for ref, rec in zip(part.index.tolist(), part.to_dict("records"), strict=True):
            rows.append({"row_reference": ref, "values": rec})
        if hi >= end:
            break
    return {"columns": cols, "offset": offset, "limit": limit, "records": rows}

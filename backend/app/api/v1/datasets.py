"""Dataset, profiling, schema-baseline and cleaning endpoints scoped to a dataset."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, Query, Request, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.schemas import (
    BaselineCreate,
    BaselineOut,
    DatasetDetail,
    DatasetOut,
    Page,
    ProcessingJobOut,
    ProfileOut,
    ProfilingJobOut,
    SchemaDiffRequest,
    UploadResponse,
    ValidationJobOut,
    ValidationRequest,
)
from app.core.config import Settings, get_settings
from app.core.errors import ConflictError, FileTooLargeError
from app.db.models import DatasetColumn, DatasetStatus, JobStatus, ProfilingJob
from app.db.session import get_db
from app.services import baselines, cleaning, datasets, validation
from app.services.dispatch import dispatch

router = APIRouter(prefix="/datasets", tags=["datasets"])
DB = Annotated[Session, Depends(get_db)]
Cfg = Annotated[Settings, Depends(get_settings)]
UPLOAD_OVERHEAD = 64 * 1024


def _out(ds: Any, scores: dict[uuid.UUID, dict[str, Any]], model: type[DatasetOut] = DatasetOut) -> DatasetOut:
    out = model.model_validate(ds)
    out.shared = get_settings().public_demo and ds.owner is None
    s = scores.get(ds.id)
    if s:
        out.latest_quality_score, out.latest_validation_job_id = s["quality_score"], s["job_id"]
    return out


@router.post("/upload", response_model=UploadResponse, status_code=status.HTTP_201_CREATED)
def upload(
    request: Request,
    background: BackgroundTasks,
    db: DB,
    settings: Cfg,
    file: Annotated[UploadFile, File(description="CSV, JSON (array), NDJSON or Parquet file")],
    file_format: Annotated[Literal["csv", "json", "ndjson", "parquet"] | None, Form()] = None,
    delimiter: Annotated[str | None, Form(max_length=1)] = None,
    encoding: Annotated[Literal["utf-8", "utf-8-sig", "cp1252", "latin-1"] | None, Form()] = None,
) -> UploadResponse:
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > settings.max_upload_bytes + UPLOAD_OVERHEAD:
        raise FileTooLargeError(f"Upload exceeds the maximum size of {settings.max_upload_bytes} bytes")
    ds, job = datasets.upload_dataset(db, settings, file.file, file.filename, file_format, delimiter, encoding)
    if settings.public_demo:
        datasets.purge_visitor_data(db, settings)
    dispatch("profile", job.id, background)
    return UploadResponse(dataset=DatasetOut.model_validate(ds), profiling_job_id=job.id)


@router.get("", response_model=Page[DatasetOut])
def list_datasets(
    db: DB,
    search: Annotated[str | None, Query(max_length=200)] = None,
    file_format: Annotated[Literal["csv", "json", "ndjson", "parquet"] | None, Query()] = None,
    status_: Annotated[DatasetStatus | None, Query(alias="status")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 25,
) -> Page[DatasetOut]:
    items, total = datasets.list_datasets(
        db,
        search=search,
        file_format=file_format,
        status=status_.value if status_ else None,
        page=page,
        page_size=page_size,
    )
    scores = datasets.latest_scores(db, [d.id for d in items])
    return Page(items=[_out(d, scores) for d in items], total=total, page=page, page_size=page_size)


@router.get("/{dataset_id}", response_model=DatasetDetail, response_model_by_alias=True)
def get_dataset(dataset_id: uuid.UUID, db: DB) -> DatasetDetail:
    ds = datasets.get_dataset(db, dataset_id)
    return _out(ds, datasets.latest_scores(db, [ds.id]), DatasetDetail)  # type: ignore[return-value]


@router.delete("/{dataset_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_dataset(dataset_id: uuid.UUID, db: DB, settings: Cfg) -> None:
    datasets.delete_dataset(db, settings, dataset_id)


@router.get("/{dataset_id}/schema")
def get_schema(dataset_id: uuid.UUID, db: DB) -> dict[str, Any]:
    ds = datasets.get_dataset(db, dataset_id)
    return {
        "dataset_id": ds.id,
        "status": ds.status.value,
        "profiled": ds.profiling_status == JobStatus.COMPLETED,
        "schema": ds.schema,
    }


@router.get("/{dataset_id}/history")
def get_history(dataset_id: uuid.UUID, db: DB) -> list[dict[str, Any]]:
    datasets.get_dataset(db, dataset_id)
    return datasets.history(db, dataset_id)


@router.get("/{dataset_id}/records")
def get_records(
    dataset_id: uuid.UUID,
    db: DB,
    settings: Cfg,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    columns: Annotated[list[str] | None, Query()] = None,
) -> dict[str, Any]:
    ds = datasets.get_dataset(db, dataset_id)
    return datasets.sample_records(settings, ds, offset, limit, columns)


@router.get("/{dataset_id}/profile", response_model=ProfileOut)
def get_profile(dataset_id: uuid.UUID, db: DB) -> ProfileOut:
    ds = datasets.get_dataset(db, dataset_id)
    cols = db.execute(
        select(DatasetColumn).where(DatasetColumn.dataset_id == ds.id).order_by(DatasetColumn.position)
    ).scalars()
    return ProfileOut(
        dataset_id=ds.id,
        profiling_status=ds.profiling_status.value if ds.profiling_status else None,
        summary=ds.profile_summary,
        columns=list(cols),
    )


@router.post("/{dataset_id}/profile", response_model=ProfilingJobOut, status_code=status.HTTP_202_ACCEPTED)
def reprofile(dataset_id: uuid.UUID, db: DB, background: BackgroundTasks) -> ProfilingJob:
    ds = datasets.get_dataset(db, dataset_id)
    datasets.ensure_writable(ds)
    if ds.status in (DatasetStatus.PROFILING, DatasetStatus.VALIDATING):
        raise ConflictError(f"Dataset is {ds.status.value}")
    job = ProfilingJob(dataset_id=ds.id, status=JobStatus.PENDING)
    db.add(job)
    ds.profiling_status = JobStatus.PENDING
    db.commit()
    dispatch("profile", job.id, background)
    return job


@router.post("/{dataset_id}/validate", response_model=ValidationJobOut, status_code=status.HTTP_202_ACCEPTED)
def validate(dataset_id: uuid.UUID, body: ValidationRequest, db: DB, settings: Cfg, background: BackgroundTasks) -> Any:
    job = validation.create_validation_job(
        db, settings, dataset_id, [r.model_dump() for r in body.rules], body.score_weights, body.chunk_size
    )
    if settings.public_demo:
        datasets.purge_visitor_data(db, settings)
    dispatch("validate", job.id, background)
    return job


@router.post(
    "/{dataset_id}/schema-baselines", response_model=BaselineOut, status_code=status.HTTP_201_CREATED, tags=["schema"]
)
def create_baseline(dataset_id: uuid.UUID, db: DB, body: Annotated[BaselineCreate | None, Body()] = None) -> Any:
    return baselines.create_baseline(db, dataset_id, body.dataset_name if body else None)


@router.post("/{dataset_id}/schema-diff", tags=["schema"])
def schema_diff(dataset_id: uuid.UUID, db: DB, body: Annotated[SchemaDiffRequest | None, Body()] = None) -> Any:
    body = body or SchemaDiffRequest()
    return baselines.diff_against(db, dataset_id, body.baseline_id, body.dataset_name)


@router.post(
    "/{dataset_id}/clean", response_model=ProcessingJobOut, status_code=status.HTTP_202_ACCEPTED, tags=["cleaning"]
)
def clean(
    dataset_id: uuid.UUID,
    db: DB,
    background: BackgroundTasks,
    body: Annotated[
        dict[str, Any], Body(examples=[{"operations": [{"type": "remove_duplicates"}], "output_format": "csv"}])
    ],
) -> Any:
    job = cleaning.create_cleaning_job(db, dataset_id, body)
    dispatch("clean", job.id, background)
    return job

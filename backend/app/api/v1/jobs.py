"""Job, rule-catalogue, baseline, artifact and metrics endpoints."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import FileResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import func, null, or_, select
from sqlalchemy.orm import Session

from app.api.schemas import (
    ArtifactOut,
    BaselineOut,
    IssueOut,
    JobRuleOut,
    Page,
    ProcessingJobOut,
    ProfilingJobOut,
    RuleMeta,
    ValidationJobDetail,
    ValidationJobOut,
)
from app.core.config import Settings, get_settings
from app.core.errors import ConflictError, NotFoundError
from app.db.models import JobStatus, ProcessingArtifact, ProfilingJob, ValidationIssue, ValidationJob, ValidationJobRule
from app.db.session import get_db
from app.observability.metrics import REGISTRY
from app.services import artifacts as art
from app.services import baselines, cleaning, metrics_summary, validation
from app.services.joblog import job_logs
from app.validation.registry import catalogue, get_rule_class

router = APIRouter()
DB = Annotated[Session, Depends(get_db)]
Cfg = Annotated[Settings, Depends(get_settings)]


def _job_out(job: ValidationJob, model: type[ValidationJobOut] = ValidationJobOut) -> ValidationJobOut:
    out = model.model_validate(job)
    if job.total_records:
        out.progress_percent = round(100.0 * min(job.processed_records, job.total_records) / job.total_records, 2)
    return out


# ------------------------------------------------------------------------------------ profiling
@router.get("/profiling-jobs/{job_id}", response_model=ProfilingJobOut, tags=["profiling"])
def get_profiling_job(job_id: uuid.UUID, db: DB) -> Any:
    job = db.get(ProfilingJob, job_id)
    if job is None:
        raise NotFoundError(f"Profiling job {job_id} not found")
    return job


# ------------------------------------------------------------------------------------ rules
@router.get("/validation-rules", response_model=list[RuleMeta], tags=["rules"])
def list_rules(category: str | None = None, dimension: str | None = None) -> list[dict[str, Any]]:
    rules = catalogue()
    if category:
        rules = [r for r in rules if r["category"] == category]
    if dimension:
        rules = [r for r in rules if r["dimension"] == dimension]
    return rules


@router.get("/validation-rules/{rule_code}", response_model=RuleMeta, tags=["rules"])
def get_rule(rule_code: str) -> dict[str, Any]:
    return get_rule_class(rule_code).metadata()


# ------------------------------------------------------------------------------------ validation
@router.get("/validation-jobs", response_model=Page[ValidationJobOut], tags=["validation"])
def list_validation_jobs(
    db: DB,
    dataset_id: uuid.UUID | None = None,
    status: JobStatus | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 25,
) -> Page[ValidationJobOut]:
    q = select(ValidationJob)
    if dataset_id:
        q = q.where(ValidationJob.dataset_id == dataset_id)
    if status:
        q = q.where(ValidationJob.status == status)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    jobs = db.execute(q.order_by(ValidationJob.created_at.desc()).offset((page - 1) * page_size).limit(page_size))
    return Page(items=[_job_out(j) for j in jobs.scalars()], total=total, page=page, page_size=page_size)


@router.get("/validation-jobs/{job_id}", response_model=ValidationJobDetail, tags=["validation"])
def get_validation_job(job_id: uuid.UUID, db: DB) -> Any:
    job = validation.get_job(db, job_id)
    out = _job_out(job, ValidationJobDetail)
    out.artifacts = [ArtifactOut.model_validate(a) for a in art.job_artifacts(db, job_id)]  # type: ignore[attr-defined]
    return out


@router.get("/validation-jobs/{job_id}/rules", response_model=list[JobRuleOut], tags=["validation"])
def get_job_rules(job_id: uuid.UUID, db: DB) -> Any:
    validation.get_job(db, job_id)
    return list(
        db.execute(
            select(ValidationJobRule)
            .where(ValidationJobRule.validation_job_id == job_id)
            .order_by(ValidationJobRule.rule_index)
        ).scalars()
    )


@router.get("/validation-jobs/{job_id}/issues", response_model=Page[IssueOut], tags=["validation"])
def get_issues(
    job_id: uuid.UUID,
    db: DB,
    rule_code: str | None = None,
    rule_index: int | None = None,
    column: str | None = None,
    severity: str | None = None,
    search: Annotated[str | None, Query(max_length=200)] = None,
    row_reference: int | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 50,
) -> Page[IssueOut]:
    validation.get_job(db, job_id)
    q = select(ValidationIssue).where(ValidationIssue.validation_job_id == job_id)
    if rule_code:
        q = q.where(ValidationIssue.rule_code == rule_code)
    if rule_index is not None:
        q = q.where(ValidationIssue.rule_index == rule_index)
    if column:
        q = q.where(ValidationIssue.column_name == column)
    if severity:
        q = q.where(ValidationIssue.severity == severity)
    if row_reference is not None:
        q = q.where(ValidationIssue.row_reference == row_reference)
    if search:
        like = f"%{search.replace('%', r'\%').replace('_', r'\_')}%"
        q = q.where(or_(ValidationIssue.error_message.ilike(like), ValidationIssue.value.ilike(like)))
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.execute(
        q.order_by(ValidationIssue.row_reference.nulls_first(), ValidationIssue.rule_index)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).scalars()
    return Page(items=list(rows), total=total, page=page, page_size=page_size)


@router.get("/validation-jobs/{job_id}/report", tags=["validation"])
def get_report(job_id: uuid.UUID, db: DB, settings: Cfg) -> Any:
    job = validation.get_job(db, job_id)
    if job.status != JobStatus.COMPLETED:
        raise ConflictError(f"Report is available once the job is COMPLETED (currently {job.status.value})")
    a = db.execute(
        select(ProcessingArtifact).where(
            ProcessingArtifact.job_id == job_id, ProcessingArtifact.artifact_type == "quality_report_json"
        )
    )
    artifact = a.scalar_one_or_none()
    if artifact is None:
        raise NotFoundError("Report artifact not found")
    _, path = art.get_artifact_file(db, settings, artifact.id)

    report = json.loads(path.read_text(encoding="utf-8"))
    report["artifacts"] = [
        ArtifactOut.model_validate(x).model_dump(mode="json", by_alias=True) for x in art.job_artifacts(db, job_id)
    ]
    return report


@router.get("/validation-jobs/{job_id}/export", tags=["validation"])
def export_invalid(
    job_id: uuid.UUID,
    db: DB,
    settings: Cfg,
    kind: Literal["invalid_records", "issues"] = "invalid_records",
    format: Literal["csv", "json"] = "csv",
) -> FileResponse:
    job = validation.get_job(db, job_id)
    if job.status != JobStatus.COMPLETED:
        raise ConflictError("Exports are available once the job is COMPLETED")
    a = db.execute(
        select(ProcessingArtifact).where(
            ProcessingArtifact.job_id == job_id, ProcessingArtifact.artifact_type == f"{kind}_csv"
        )
    ).scalar_one()
    _, path = art.get_artifact_file(db, settings, a.id)
    if format == "json":
        json_type = f"{kind}_json"
        existing = db.execute(
            select(ProcessingArtifact).where(
                ProcessingArtifact.job_id == job_id, ProcessingArtifact.artifact_type == json_type
            )
        )
        ja = existing.scalar_one_or_none()
        if ja is None:
            dest = path.with_suffix(".json")
            rows = art.csv_to_json_array(path, dest)
            ja = art.register(
                db,
                dataset_id=job.dataset_id,
                job_id=job_id,
                artifact_type=json_type,
                path=dest,
                metadata={"rows": rows},
            )
            ja.owner = job.owner or null()  # visible to everyone who can see the job
            db.commit()
        _, path = art.get_artifact_file(db, settings, ja.id)
    return FileResponse(
        path, media_type=art.CONTENT_TYPES[path.suffix], filename=f"{kind}_{job_id.hex[:8]}{path.suffix}"
    )


@router.post("/validation-jobs/{job_id}/cancel", response_model=ValidationJobOut, tags=["validation"])
def cancel(job_id: uuid.UUID, db: DB) -> Any:
    return _job_out(validation.request_cancel(db, job_id))


# ------------------------------------------------------------------------------------ baselines
@router.get("/schema-baselines", response_model=Page[BaselineOut], tags=["schema"])
def list_baselines(
    db: DB,
    dataset_name: str | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
) -> Any:
    items, total = baselines.list_baselines(db, dataset_name, page, page_size)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/schema-baselines/{baseline_id}", response_model=BaselineOut, tags=["schema"])
def get_baseline(baseline_id: uuid.UUID, db: DB) -> Any:
    return baselines.get_baseline(db, baseline_id)


# ------------------------------------------------------------------------------------ processing
@router.get("/processing-jobs/{job_id}", response_model=ProcessingJobOut, tags=["cleaning"])
def get_processing_job(job_id: uuid.UUID, db: DB) -> Any:
    job = cleaning.get_processing_job(db, job_id)
    out = ProcessingJobOut.model_validate(job)
    out.artifacts = [ArtifactOut.model_validate(a) for a in art.job_artifacts(db, job_id)]
    return out


@router.get("/artifacts/{artifact_id}/download", tags=["artifacts"])
def download_artifact(artifact_id: uuid.UUID, db: DB, settings: Cfg) -> FileResponse:
    a, path = art.get_artifact_file(db, settings, artifact_id)
    name = f"{a.artifact_type}_{(a.job_id or a.id).hex[:8]}{Path(path).suffix}"
    return FileResponse(path, media_type=a.content_type, filename=name)


@router.get("/datasets/{dataset_id}/download", tags=["artifacts"])
def download_original(dataset_id: uuid.UUID, db: DB, settings: Cfg) -> FileResponse:
    from app.services.datasets import dataset_path, get_dataset

    ds = get_dataset(db, dataset_id)
    path = dataset_path(settings, ds)
    if not path.exists():
        raise NotFoundError("Original file no longer exists")
    return FileResponse(path, media_type="application/octet-stream", filename=ds.filename)


@router.get("/jobs/{job_id}/logs", tags=["jobs"])
def get_job_logs(job_id: uuid.UUID, db: DB) -> list[dict[str, Any]]:
    """Persisted lifecycle events (started, skipped redelivery, cancelled, failed, completed) of any job."""
    return [
        {"level": e.level, "message": e.message, "metadata": e.metadata_, "created_at": e.created_at}
        for e in job_logs(db, job_id)
    ]


# ------------------------------------------------------------------------------------ metrics
@router.get("/metrics/summary", tags=["metrics"])
def metrics_summary_view(db: DB) -> dict[str, Any]:
    return metrics_summary.summary(db)


@router.get("/metrics/performance", tags=["metrics"])
def metrics_performance(db: DB) -> dict[str, Any]:
    return metrics_summary.performance(db)


@router.get("/metrics/quality", tags=["metrics"])
def metrics_quality(db: DB) -> dict[str, Any]:
    return metrics_summary.quality(db)


@router.get("/metrics", tags=["metrics"], response_class=Response)
def prometheus_metrics() -> Response:
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)

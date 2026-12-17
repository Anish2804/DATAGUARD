"""Validation job lifecycle: create -> (dispatch) -> run -> persist. Idempotent under redelivery (D11)."""

from __future__ import annotations

import json
import shutil
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.errors import (
    ConflictError,
    DataGuardError,
    JobCancelledError,
    NotFoundError,
    ValidationConfigError,
)
from app.core.logging import get_logger
from app.db.models import (
    Dataset,
    DatasetStatus,
    JobStatus,
    ProcessingArtifact,
    SchemaBaseline,
    ValidationIssue,
    ValidationJob,
    ValidationJobRule,
)
from app.db.session import session_scope
from app.ingestion.readers import open_reader
from app.observability.metrics import (
    ACTIVE_JOBS,
    JOB_FAILURES,
    PROCESSING_DURATION,
    PROCESSING_MEMORY,
    QUALITY_SCORE,
    RECORDS_PER_SECOND,
    RECORDS_PROCESSED,
    RULE_DURATION,
    VALIDATION_FAILURES,
    VALIDATION_JOBS,
)
from app.services import artifacts as art
from app.services.datasets import dataset_path, get_dataset, reader_options
from app.services.joblog import job_log
from app.services.profiling import claim_job, worker_identity
from app.validation.base import DatasetContext, Rule, RuleScope
from app.validation.engine import EngineResult, ValidationEngine
from app.validation.registry import build_rule
from app.validation.rules.formats import RegexPattern, is_linear_time
from app.validation.scoring import compute_quality_score, validate_weights

log = get_logger(__name__)
VALIDATABLE = (DatasetStatus.READY, DatasetStatus.COMPLETED, DatasetStatus.VALIDATING)
MAX_RULES_PER_JOB = 100


def dataset_context(db: Session, ds: Dataset, rules: list[Rule] | None = None) -> DatasetContext:
    schema = ds.schema or {"columns": []}
    baselines: dict[str, dict[str, Any]] = {}
    for r in rules or []:
        bid = getattr(r.config, "baseline_id", None)
        if bid is not None:
            b = db.get(SchemaBaseline, bid)
            if b is not None:
                baselines[str(bid)] = b.schema
    return DatasetContext(
        columns=[c["name"] for c in schema.get("columns", [])],
        schema=schema,
        file_format=ds.file_format,
        record_count=ds.record_count,
        baselines=baselines,
    )


def build_plan(ctx: DatasetContext, specs: list[dict[str, Any]]) -> list[Rule]:
    if not specs:
        raise ValidationConfigError("At least one rule is required")
    if len(specs) > MAX_RULES_PER_JOB:
        raise ValidationConfigError(f"At most {MAX_RULES_PER_JOB} rules per job")
    rules = [
        build_rule(s["rule_code"], s.get("config") or {}, index=i, severity=s.get("severity"))
        for i, s in enumerate(specs)
    ]
    known = set(ctx.columns)
    for r in rules:
        if r.scope == RuleScope.DATASET:
            continue
        missing = [c for c in r.required_columns(ctx) if c not in known]
        if missing:
            raise ValidationConfigError(
                f"Rule #{r.index} {r.code} references unknown columns: {missing}",
                {"rule_index": r.index, "missing_columns": missing},
            )
    return rules


def create_validation_job(
    db: Session,
    settings: Settings,
    dataset_id: uuid.UUID,
    specs: list[dict[str, Any]],
    weights: dict[str, float] | None,
    chunk_size: int | None,
) -> ValidationJob:
    ds = get_dataset(db, dataset_id)
    if ds.status not in VALIDATABLE:
        raise ConflictError(f"Dataset is {ds.status.value}; it must be profiled (READY) before validation")
    w = validate_weights(weights)
    cs = chunk_size or settings.chunk_size
    if not 100 <= cs <= 1_000_000:
        raise ValidationConfigError("chunk_size must be between 100 and 1,000,000")
    rules = build_plan(dataset_context(db, ds), specs)
    if settings.public_demo:
        for r in rules:
            if isinstance(r, RegexPattern) and not is_linear_time(r.config.pattern):
                raise ValidationConfigError(f"Rule #{r.index}: lookaround and backreferences are disabled in this demo")
    for r in rules:
        bid = getattr(r.config, "baseline_id", None)
        if bid is not None and db.get(SchemaBaseline, bid) is None:
            raise ValidationConfigError(f"Rule #{r.index}: schema baseline {bid} not found")
    job = ValidationJob(
        dataset_id=ds.id, status=JobStatus.PENDING, total_records=ds.record_count, score_weights=w, chunk_size=cs
    )
    db.add(job)
    db.flush()
    for r in rules:
        db.add(
            ValidationJobRule(
                validation_job_id=job.id,
                rule_index=r.index,
                rule_code=r.code,
                severity=r.severity.value,
                configuration=r.config.model_dump(mode="json"),
            )
        )
    db.commit()
    return job


def get_job(db: Session, job_id: uuid.UUID) -> ValidationJob:
    job = db.get(ValidationJob, job_id)
    if job is None:
        raise NotFoundError(f"Validation job {job_id} not found")
    return job


def request_cancel(db: Session, job_id: uuid.UUID) -> ValidationJob:
    job = db.execute(select(ValidationJob).where(ValidationJob.id == job_id).with_for_update()).scalar_one_or_none()
    if job is None:
        raise NotFoundError(f"Validation job {job_id} not found")
    if job.status.is_terminal:
        raise ConflictError(f"Job is already {job.status.value}")
    if job.status == JobStatus.PENDING:
        job.status = JobStatus.CANCELLED
        job.completed_at = datetime.now(UTC)
    else:
        job.status = JobStatus.CANCEL_REQUESTED
    db.commit()
    return job


# ---------------------------------------------------------------------------------------- execution


def _progress_callbacks(job_id: uuid.UUID) -> tuple[Any, Any]:
    state = {"cancel": False}

    def progress(processed: int) -> None:
        with session_scope() as db:
            status = db.execute(
                update(ValidationJob)
                .where(ValidationJob.id == job_id)
                .values(processed_records=processed)
                .returning(ValidationJob.status)
            ).scalar_one()
        state["cancel"] = status == JobStatus.CANCEL_REQUESTED

    return progress, lambda: state["cancel"]


def _set_dataset_status_after(db: Session, dataset_id: uuid.UUID, completed: bool) -> None:
    ds = db.get(Dataset, dataset_id)
    if ds is None or ds.status == DatasetStatus.DELETED:
        return
    running = db.scalar(
        select(func.count())
        .select_from(ValidationJob)
        .where(ValidationJob.dataset_id == dataset_id, ValidationJob.status == JobStatus.RUNNING)
    )
    if running:
        ds.status = DatasetStatus.VALIDATING
        return
    has_completed = completed or bool(
        db.scalar(
            select(func.count())
            .select_from(ValidationJob)
            .where(ValidationJob.dataset_id == dataset_id, ValidationJob.status == JobStatus.COMPLETED)
        )
    )
    ds.status = DatasetStatus.COMPLETED if has_completed else DatasetStatus.READY


def run_validation(job_id: uuid.UUID | str, settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    job_id = uuid.UUID(str(job_id))
    with session_scope() as db:
        job = db.execute(select(ValidationJob).where(ValidationJob.id == job_id).with_for_update()).scalar_one_or_none()
        if job is None:
            return "missing"
        if not claim_job(job, settings):
            job_log(job_id, "INFO", f"delivery skipped: job is {job.status.value}")
            return "skipped"
        ds = db.get(Dataset, job.dataset_id)
        if ds is None or ds.status == DatasetStatus.DELETED:
            job.status = JobStatus.CANCELLED
            return "cancelled"
        specs = [{"rule_code": r.rule_code, "config": r.configuration, "severity": r.severity} for r in job.rules]
        rules = [build_rule(s["rule_code"], s["config"], index=i, severity=s["severity"]) for i, s in enumerate(specs)]
        ctx = dataset_context(db, ds, rules)
        job.status = JobStatus.RUNNING
        job.started_at = datetime.now(UTC)
        job.attempts += 1
        attempt = job.attempts
        job.worker_id = worker_identity()
        job.processed_records = 0
        ds.status = DatasetStatus.VALIDATING
        path, fmt, dataset_id = dataset_path(settings, ds), ds.file_format, ds.id
        opts = reader_options(settings, ds, job.chunk_size)
        chunk_size, weights = job.chunk_size, dict(job.score_weights)
        summary = ds.profile_summary or {}
        missing_cells = summary.get("null_cells", 0) + summary.get("blank_cells", 0)
        total_cells = summary.get("total_cells")

    job_log(job_id, "INFO", "validation started", attempt=attempt, worker=worker_identity())
    ACTIVE_JOBS.labels(job_type="validation").inc()
    t_log = time.perf_counter()
    t0 = time.perf_counter()
    out_dir = art.reset_job_dir(settings, job_id)
    sink = art.CsvArtifactSink(out_dir)
    progress, should_cancel = _progress_callbacks(job_id)
    try:
        engine = ValidationEngine(
            open_reader(path, fmt, opts),
            rules,
            ctx,
            chunk_size=chunk_size,
            max_issues_per_rule=settings.max_issues_per_rule,
            progress=progress,
            should_cancel=should_cancel,
            timeout_s=settings.processing_timeout_seconds,
            sink=sink,
        )
        result = engine.run()
        sink.finish()
    except Exception as exc:  # noqa: BLE001 - recorded on the job, never swallowed
        cancelled = isinstance(exc, JobCancelledError)
        message = exc.message if isinstance(exc, DataGuardError) else "Internal error during validation"
        if not cancelled:
            log.exception("validation failed", extra={"job_id": str(job_id)})
        shutil.rmtree(out_dir, ignore_errors=True)
        with session_scope() as db:
            job = db.get(ValidationJob, job_id)
            job.status = JobStatus.CANCELLED if cancelled else JobStatus.FAILED
            job.error_message = None if cancelled else message
            job.completed_at = datetime.now(UTC)
            job.duration_ms = (time.perf_counter() - t0) * 1000
            db.flush()
            _set_dataset_status_after(db, dataset_id, completed=False)
        VALIDATION_JOBS.labels(status="CANCELLED" if cancelled else "FAILED").inc()
        if cancelled:
            job_log(job_id, "WARNING", "validation cancelled; partial results discarded")
        if not cancelled:
            JOB_FAILURES.labels(job_type="validation").inc()
        job_log(job_id, "ERROR", f"validation failed: {message}")
        return "cancelled" if cancelled else "failed"
    finally:
        ACTIVE_JOBS.labels(job_type="validation").dec()

    persisted = persist_results(job_id, dataset_id, result, weights, missing_cells, total_cells, sink, settings, t0)
    elapsed = time.perf_counter() - t0
    VALIDATION_JOBS.labels(status="COMPLETED").inc()
    RECORDS_PROCESSED.labels(job_type="validation", format=fmt).inc(result.total_records)
    PROCESSING_DURATION.labels(job_type="validation", format=fmt).observe(elapsed)
    RECORDS_PER_SECOND.labels(job_type="validation", format=fmt).set(result.throughput)
    PROCESSING_MEMORY.labels(job_type="validation").set(result.peak_rss_bytes)
    for rr in result.rule_results:
        RULE_DURATION.labels(rule_code=rr.rule.code).observe(rr.duration_s)
        if rr.failed:
            VALIDATION_FAILURES.labels(rule_code=rr.rule.code, dimension=rr.rule.dimension.value).inc(rr.failed)
    if persisted.get("overall_score") is not None:
        QUALITY_SCORE.set(persisted["overall_score"])
    log.info(
        "validation completed",
        extra={
            "job_id": str(job_id),
            "records": result.total_records,
            "invalid": result.invalid_records,
            "seconds": round(elapsed, 3),
        },
    )
    job_log(job_id, "INFO", "validation completed", seconds=round(time.perf_counter() - t_log, 3))
    return "completed"


ISSUE_COLUMNS = (
    "id",
    "validation_job_id",
    "rule_index",
    "rule_code",
    "column_name",
    "row_reference",
    "severity",
    "error_message",
    "value",
    "created_at",
)


def copy_issues(db: Session, rows: list[tuple[Any, ...]]) -> None:
    """Bulk-load issues with PostgreSQL COPY inside the current transaction (much faster than executemany)."""
    if not rows:
        return
    cursor = db.connection().connection.cursor()
    with cursor.copy(f"COPY validation_issues ({', '.join(ISSUE_COLUMNS)}) FROM STDIN") as copy:
        for r in rows:
            copy.write_row(r)


def persist_results(
    job_id: uuid.UUID,
    dataset_id: uuid.UUID,
    result: EngineResult,
    weights: dict[str, float],
    missing_cells: int,
    total_cells: int | None,
    sink: art.CsvArtifactSink,
    settings: Settings,
    t0: float,
) -> dict[str, Any]:
    summaries = [rr.summary(settings.max_issues_per_rule) for rr in result.rule_results]
    score = compute_quality_score(
        total_records=result.total_records,
        dimension_failing_records=result.dimension_failing_records,
        rule_summaries=summaries,
        missing_cells=missing_cells,
        total_cells=total_cells,
        weights=weights,
    )
    with session_scope() as db:
        job = db.execute(select(ValidationJob).where(ValidationJob.id == job_id).with_for_update()).scalar_one()
        # Idempotent replace: remove anything a previous (crashed) attempt may have written.
        db.execute(delete(ValidationIssue).where(ValidationIssue.validation_job_id == job_id))
        db.execute(delete(ProcessingArtifact).where(ProcessingArtifact.job_id == job_id))
        by_index = {r.rule_index: r for r in job.rules}
        now = datetime.now(UTC)
        issue_rows: list[tuple[Any, ...]] = []
        for rr, summ in zip(result.rule_results, summaries, strict=True):
            row = by_index[rr.rule.index]
            row.status = rr.status
            row.evaluated_count, row.passed_count = rr.evaluated, rr.passed
            row.failed_count, row.skipped_count = rr.failed, rr.skipped
            row.failure_rate = rr.failure_rate
            row.duration_ms = rr.duration_s * 1000
            row.result_summary = summ
            issue_rows.extend(
                (
                    uuid.uuid4(),
                    job_id,
                    i["rule_index"],
                    i["rule_code"],
                    i["column"],
                    i["row_reference"],
                    i["severity"],
                    i["message"][:2000],
                    i["value"],
                    now,
                )
                for i in rr.issues
            )
        db.flush()
        copy_issues(db, issue_rows)

        elapsed = time.perf_counter() - t0
        out_dir = sink.invalid_path.parent
        report = build_report_payload(job, result, summaries, score, elapsed)
        report_path = out_dir / "quality_report.json"
        report_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        art.register(
            db,
            dataset_id=dataset_id,
            job_id=job_id,
            artifact_type="invalid_records_csv",
            path=sink.invalid_path,
            metadata={"rows": sink.invalid_rows},
        )
        art.register(
            db,
            dataset_id=dataset_id,
            job_id=job_id,
            artifact_type="issues_csv",
            path=sink.issues_path,
            metadata={"rows": sink.issue_rows},
        )
        art.register(db, dataset_id=dataset_id, job_id=job_id, artifact_type="quality_report_json", path=report_path)

        job.status = JobStatus.COMPLETED
        job.total_records = result.total_records
        job.processed_records = result.total_records
        job.invalid_records = result.invalid_records
        job.valid_records = result.valid_records
        job.total_violations = result.total_violations
        job.malformed_records = result.malformed_records
        job.quality_score = score["overall_score"]
        job.score_breakdown = score
        job.throughput_records_per_second = result.throughput
        job.peak_memory_bytes = result.peak_rss_bytes
        job.timings = {
            **{k.removesuffix("_s") + "_ms": round(v * 1000, 3) for k, v in result.timings.items()},
            "persist_ms": None,
            "columns_read": result.columns_read,
            "chunks": result.chunks,
            "rss_delta_bytes": result.rss_delta_bytes,
        }
        job.completed_at = datetime.now(UTC)
        job.duration_ms = (time.perf_counter() - t0) * 1000
        job.timings["persist_ms"] = round(job.duration_ms - result.timings["total_s"] * 1000, 3)
        job.error_message = None
        db.flush()
        _set_dataset_status_after(db, dataset_id, completed=True)
    return score


def recommendations(summaries: list[dict[str, Any]], total_records: int) -> list[dict[str, Any]]:
    tips = {
        "REQUIRED_NOT_NULL": "Make the field mandatory at the source or define a documented default.",
        "BLANK_STRING_CHECK": "Trim input and reject whitespace-only values at entry.",
        "MISSING_VALUE_THRESHOLD": "Investigate the upstream feed for systematically missing values.",
        "UNIQUE_COLUMN": "Enforce a unique key upstream; deduplicate with the cleaning 'remove_duplicates' step.",
        "COMPOSITE_UNIQUENESS": "Add a composite unique constraint in the source system.",
        "DUPLICATE_ROW": "Remove duplicate records (cleaning: remove_duplicates) and check for double ingestion.",
        "DATA_TYPE_CHECK": "Enforce the column type at the source; values that cannot be parsed indicate entry errors.",
        "EMAIL_FORMAT": "Validate email syntax at entry; consider confirmation emails for deliverability.",
        "PHONE_FORMAT": "Normalise phone numbers to E.164 at entry.",
        "REGEX_PATTERN": "Values deviate from the agreed identifier pattern; check the generating system.",
        "DATE_FORMAT": "Standardise date formats (cleaning: standardize_dates) and reject impossible dates.",
        "DATE_RANGE": "Check for placeholder or mistyped dates outside the business range.",
        "NUMERIC_MIN_MAX": "Add range validation at entry; negative or extreme values are likely errors.",
        "STRING_LENGTH": "Enforce length limits in the source schema.",
        "ALLOWED_VALUES": "Map variants to the controlled vocabulary or extend the approved list.",
        "OUTLIER_DETECTION": "Review outliers manually; they may be unit errors or legitimate extremes.",
        "NUMERIC_DISTRIBUTION_CHECK": "Distribution shifted outside expectations; compare with previous loads.",
        "REQUIRED_COLUMNS": "Restore the missing columns in the export or update the contract.",
        "UNEXPECTED_COLUMNS": "Approve new columns explicitly or remove them from the feed.",
        "SCHEMA_DRIFT": "Review the schema diff and accept a new baseline if the change is intended.",
        "CROSS_FIELD_COMPARISON": "Records violate a business relationship between fields; check entry logic.",
    }
    recs = []
    for s in sorted(summaries, key=lambda x: x["failed_count"], reverse=True):
        if s["failed_count"] <= 0:
            continue
        unit = "records" if s["scope"] == "RECORD" else "checks"
        pct = 100.0 * s["failure_rate"]
        recs.append(
            {
                "rule_code": s["rule_code"],
                "rule_index": s["rule_index"],
                "column": s["column"],
                "severity": s["severity"],
                "impact": f"{s['failed_count']:,} {unit} failed ({pct:.2f}%)",
                "recommendation": tips.get(s["rule_code"], "Review the failing values."),
            }
        )
    return recs[:10]


def build_report_payload(
    job: ValidationJob, result: EngineResult, summaries: list[dict[str, Any]], score: dict[str, Any], elapsed: float
) -> dict[str, Any]:
    by_dim: dict[str, int] = {}
    by_sev: dict[str, int] = {}
    for s in summaries:
        by_dim[s["dimension"]] = by_dim.get(s["dimension"], 0) + s["failed_count"]
        by_sev[s["severity"]] = by_sev.get(s["severity"], 0) + s["failed_count"]
    n = result.total_records
    return {
        "job_id": str(job.id),
        "dataset_id": str(job.dataset_id),
        "generated_at": datetime.now(UTC).isoformat(),
        "records": {
            "evaluated": n,
            "valid": result.valid_records,
            "invalid": result.invalid_records,
            "invalid_percentage": round(100.0 * result.invalid_records / n, 4) if n else 0.0,
            "total_violations": result.total_violations,
            "malformed_not_evaluated": result.malformed_records,
            "definitions": {
                "invalid": "records with at least one RECORD-rule violation (each record counted once)",
                "valid": "evaluated records with no RECORD-rule violation",
                "total_violations": "sum over RECORD rules of failing records (a record may count several times)",
                "skipped": "per rule: records the rule did not evaluate (e.g. nulls for format rules)",
                "malformed_not_evaluated": "rows that could not be parsed and were excluded from evaluation",
            },
        },
        "quality_score": score,
        "rules": summaries,
        "failures_by_dimension": by_dim,
        "failures_by_severity": by_sev,
        "recommendations": recommendations(summaries, n),
        "performance": {
            "elapsed_seconds": round(elapsed, 4),
            "throughput_records_per_second": round(result.throughput, 1),
            "peak_rss_bytes": result.peak_rss_bytes,
            "timings_s": result.timings,
            "columns_read": result.columns_read,
            "chunks": result.chunks,
        },
        "ingestion": result.read_report,
    }

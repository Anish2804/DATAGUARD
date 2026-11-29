"""Aggregated metrics for dashboards, computed from PostgreSQL (real persisted data only)."""

from __future__ import annotations

import json
import platform
from pathlib import Path
from typing import Any

import pandas as pd
import psutil
import pyarrow
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Dataset, DatasetStatus, JobStatus, ValidationJob, ValidationJobRule

BENCHMARK_RESULTS = Path(__file__).resolve().parents[2] / "benchmarks" / "results"
TARGETS = {
    "records_processed": 100_000,
    "validation_rules": 15,
    "throughput_records_per_second": 10_000,
    "backend_coverage_percent": 80,
}


def summary(db: Session) -> dict[str, Any]:
    live = Dataset.status != DatasetStatus.DELETED
    total_ds = db.scalar(select(func.count()).select_from(Dataset).where(live)) or 0
    by_format = dict(
        db.execute(select(Dataset.file_format, func.count()).where(live).group_by(Dataset.file_format)).all()
    )
    by_status = {
        k.value: v
        for k, v in db.execute(select(ValidationJob.status, func.count()).group_by(ValidationJob.status)).all()
    }
    done = ValidationJob.status == JobStatus.COMPLETED
    agg = db.execute(
        select(
            func.coalesce(func.sum(ValidationJob.total_records), 0),
            func.avg(ValidationJob.quality_score),
            func.avg(ValidationJob.throughput_records_per_second),
            func.coalesce(func.sum(ValidationJob.invalid_records), 0),
        ).where(done)
    ).one()
    recent_uploads = db.execute(select(Dataset).where(live).order_by(Dataset.created_at.desc()).limit(5)).scalars()
    recent_jobs = db.execute(
        select(ValidationJob, Dataset.filename).join(Dataset).order_by(ValidationJob.created_at.desc()).limit(5)
    ).all()
    return {
        "total_datasets": total_ds,
        "datasets_by_format": by_format,
        "validation_jobs": sum(by_status.values()),
        "validation_jobs_by_status": by_status,
        "failed_validations": by_status.get("FAILED", 0),
        "total_records_validated": int(agg[0]),
        "total_invalid_records": int(agg[3]),
        "average_quality_score": round(float(agg[1]), 2) if agg[1] is not None else None,
        "average_throughput_records_per_second": round(float(agg[2]), 1) if agg[2] is not None else None,
        "recent_uploads": [
            {
                "id": d.id,
                "filename": d.filename,
                "file_format": d.file_format,
                "status": d.status.value,
                "record_count": d.record_count,
                "created_at": d.created_at,
            }
            for d in recent_uploads
        ],
        "recent_validation_jobs": [
            {
                "id": j.id,
                "dataset_id": j.dataset_id,
                "filename": fn,
                "status": j.status.value,
                "quality_score": j.quality_score,
                "created_at": j.created_at,
            }
            for j, fn in recent_jobs
        ],
    }


def quality(db: Session, days: int = 90) -> dict[str, Any]:
    jobs = db.execute(
        select(
            ValidationJob.completed_at,
            ValidationJob.quality_score,
            ValidationJob.total_records,
            ValidationJob.invalid_records,
            ValidationJob.score_breakdown,
        )
        .where(ValidationJob.status == JobStatus.COMPLETED)
        .order_by(ValidationJob.completed_at)
    ).all()
    trend = [
        {
            "completed_at": c,
            "quality_score": s,
            "records": n,
            "invalid_records": inv,
            "dimensions": {d: v.get("score") for d, v in (b or {}).get("dimensions", {}).items()},
        }
        for c, s, n, inv, b in jobs
    ][-200:]
    by_rule = db.execute(
        select(ValidationJobRule.rule_code, func.sum(ValidationJobRule.failed_count))
        .join(ValidationJob)
        .where(ValidationJob.status == JobStatus.COMPLETED)
        .group_by(ValidationJobRule.rule_code)
    ).all()
    from app.validation.registry import RULES

    by_category: dict[str, int] = {}
    by_dimension: dict[str, int] = {}
    for code, failed in by_rule:
        cls = RULES.get(code)
        if cls is None or not failed:
            continue
        by_category[cls.category] = by_category.get(cls.category, 0) + int(failed)
        by_dimension[cls.dimension.value] = by_dimension.get(cls.dimension.value, 0) + int(failed)
    return {
        "quality_trend": trend,
        "failures_by_rule": {c: int(f or 0) for c, f in by_rule},
        "failures_by_category": by_category,
        "failures_by_dimension": by_dimension,
    }


def environment() -> dict[str, Any]:
    import fastapi
    import numpy

    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_count_logical": psutil.cpu_count(),
        "cpu_count_physical": psutil.cpu_count(logical=False),
        "total_memory_bytes": psutil.virtual_memory().total,
        "versions": {
            "pandas": pd.__version__,
            "numpy": numpy.__version__,
            "pyarrow": pyarrow.__version__,
            "fastapi": fastapi.__version__,
        },
    }


def performance(db: Session) -> dict[str, Any]:
    rows = db.execute(
        select(ValidationJob, Dataset.file_format, Dataset.file_size_bytes, Dataset.filename)
        .join(Dataset)
        .where(ValidationJob.status == JobStatus.COMPLETED)
        .order_by(ValidationJob.completed_at.desc())
        .limit(100)
    ).all()
    history = [
        {
            "job_id": j.id,
            "filename": fn,
            "file_format": fmt,
            "file_size_bytes": size,
            "records": j.total_records,
            "active_rules": len(j.rules),
            "duration_ms": j.duration_ms,
            "engine_ms": (j.timings or {}).get("total_ms"),
            "throughput_records_per_second": j.throughput_records_per_second,
            "peak_memory_bytes": j.peak_memory_bytes,
            "chunk_size": j.chunk_size,
            "completed_at": j.completed_at,
        }
        for j, fmt, size, fn in rows
    ]
    benchmark = None
    latest = BENCHMARK_RESULTS / "latest.json"
    if latest.exists():
        benchmark = json.loads(latest.read_text(encoding="utf-8"))
    return {"targets": TARGETS, "job_history": history, "benchmark": benchmark, "environment": environment()}

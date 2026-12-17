"""Schema baselines and drift reports (Module H)."""

from __future__ import annotations

import uuid
from pathlib import PurePath
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError
from app.db.models import Dataset, DatasetStatus, SchemaBaseline
from app.schema_drift.diff import compare_schemas
from app.services.datasets import get_dataset


def default_name(ds: Dataset) -> str:
    return PurePath(ds.filename).stem


def _profiled_schema(ds: Dataset) -> dict[str, Any]:
    if ds.status in (DatasetStatus.UPLOADED, DatasetStatus.PROFILING, DatasetStatus.FAILED):
        raise ConflictError("Dataset must be profiled before its schema can be used as a baseline")
    return {"columns": (ds.schema or {}).get("columns", [])}


def create_baseline(db: Session, dataset_id: uuid.UUID, dataset_name: str | None) -> SchemaBaseline:
    ds = get_dataset(db, dataset_id)
    schema = _profiled_schema(ds)
    name = (dataset_name or default_name(ds)).strip()[:255]
    version = (db.scalar(select(func.max(SchemaBaseline.version)).where(SchemaBaseline.dataset_name == name)) or 0) + 1
    for old in db.scalars(select(SchemaBaseline).where(SchemaBaseline.dataset_name == name, SchemaBaseline.is_active)):
        old.is_active = False
    b = SchemaBaseline(dataset_name=name, version=version, source_dataset_id=ds.id, schema=schema, is_active=True)
    db.add(b)
    db.commit()
    return b


def get_baseline(db: Session, baseline_id: uuid.UUID) -> SchemaBaseline:
    b = db.get(SchemaBaseline, baseline_id)
    if b is None:
        raise NotFoundError(f"Schema baseline {baseline_id} not found")
    return b


def list_baselines(
    db: Session, dataset_name: str | None, page: int, page_size: int
) -> tuple[list[SchemaBaseline], int]:
    q = select(SchemaBaseline)
    if dataset_name:
        q = q.where(SchemaBaseline.dataset_name == dataset_name)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.execute(
        q.order_by(SchemaBaseline.dataset_name, SchemaBaseline.version.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).scalars()
    return list(rows), total


def diff_against(
    db: Session, dataset_id: uuid.UUID, baseline_id: uuid.UUID | None, dataset_name: str | None
) -> dict[str, Any]:
    ds = get_dataset(db, dataset_id)
    current = _profiled_schema(ds)
    if baseline_id is not None:
        b = get_baseline(db, baseline_id)
    else:
        name = dataset_name or default_name(ds)
        b = db.execute(
            select(SchemaBaseline).where(SchemaBaseline.dataset_name == name, SchemaBaseline.is_active.is_(True))
        ).scalar_one_or_none()
        if b is None:
            raise NotFoundError(f"No active schema baseline named {name!r}")
    return {
        "baseline": {"id": b.id, "dataset_name": b.dataset_name, "version": b.version},
        "dataset_id": ds.id,
        "current_schema": current,
        "baseline_schema": b.schema,
        **compare_schemas(b.schema, current),
    }

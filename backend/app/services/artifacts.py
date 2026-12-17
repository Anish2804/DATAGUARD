"""Artifact files: invalid records, full issue lists, reports, cleaned datasets."""

from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.errors import NotFoundError
from app.db.models import ProcessingArtifact
from app.ingestion.storage import ensure_within, safe_join
from app.services import filestore

CONTENT_TYPES = {
    ".csv": "text/csv",
    ".json": "application/json",
    ".parquet": "application/vnd.apache.parquet",
    ".ndjson": "application/x-ndjson",
}
_FORMULA_PREFIXES = ("=", "@", "\t", "\r")


def csv_safe(df: pd.DataFrame) -> pd.DataFrame:
    """Neutralise spreadsheet formula injection in exported text cells.

    Cells starting with '=', '@', tab or CR, or with '+'/'-' followed by a non-numeric character, get a
    leading apostrophe. Numeric-looking values such as '-5' are left untouched so data is not altered.
    """
    out = df.copy()
    for c in out.columns:
        s = out[c]
        if not (pd.api.types.is_string_dtype(s.dtype) or s.dtype == object):
            continue
        t = s.astype("str")
        risky = t.str.startswith(_FORMULA_PREFIXES) | (t.str.match(r"^[+-]") & ~t.str.match(r"^[+-]?\d+(\.\d+)?$"))
        risky = risky.fillna(False).to_numpy(dtype=bool)
        if risky.any():
            out[c] = s.astype(object)
            out.loc[risky, c] = "'" + t[risky]
    return out


def job_dir(settings: Settings, job_id: uuid.UUID) -> Path:
    d = safe_join(settings.artifacts_dir, job_id.hex)
    d.mkdir(parents=True, exist_ok=True)
    return d


def reset_job_dir(settings: Settings, job_id: uuid.UUID) -> Path:
    d = safe_join(settings.artifacts_dir, job_id.hex)
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    return d


class CsvArtifactSink:
    """Incremental CSV writer used by the validation engine (complete, uncapped issue output)."""

    def __init__(self, directory: Path) -> None:
        self.invalid_path = directory / "invalid_records.csv"
        self.issues_path = directory / "issues.csv"
        self._invalid_header = True
        self._issues_header = True
        self.invalid_rows = 0
        self.issue_rows = 0

    def write_invalid(self, df: pd.DataFrame) -> None:
        csv_safe(df).to_csv(self.invalid_path, mode="a", header=self._invalid_header, index=False, lineterminator="\n")
        self._invalid_header = False
        self.invalid_rows += len(df)

    def write_issues(self, df: pd.DataFrame) -> None:
        csv_safe(df).to_csv(self.issues_path, mode="a", header=self._issues_header, index=False, lineterminator="\n")
        self._issues_header = False
        self.issue_rows += len(df)

    def finish(self) -> None:
        for path, header in (
            (self.invalid_path, "row_reference,violation_count,violated_rules\n"),
            (self.issues_path, "row_reference,rule_index,rule_code,column,value\n"),
        ):
            if not path.exists():
                path.write_text(header, encoding="utf-8")


def register(
    db: Session,
    *,
    dataset_id: uuid.UUID,
    job_id: uuid.UUID | None,
    artifact_type: str,
    path: Path,
    metadata: dict[str, Any] | None = None,
) -> ProcessingArtifact:
    filestore.publish(db, get_settings(), path)
    art = ProcessingArtifact(
        dataset_id=dataset_id,
        job_id=job_id,
        artifact_type=artifact_type,
        storage_path=str(path),
        file_size_bytes=path.stat().st_size,
        content_type=CONTENT_TYPES.get(path.suffix, "application/octet-stream"),
        metadata_=metadata or {},
    )
    db.add(art)
    return art


def get_artifact_file(db: Session, settings: Settings, artifact_id: uuid.UUID) -> tuple[ProcessingArtifact, Path]:
    art = db.get(ProcessingArtifact, artifact_id)
    if art is None:
        raise NotFoundError(f"Artifact {artifact_id} not found")
    path = ensure_within(settings.artifacts_dir, art.storage_path)
    if not filestore.ensure_local(db, settings, path).exists():
        raise NotFoundError("Artifact file no longer exists (expired or deleted)")
    return art, path


def job_artifacts(db: Session, job_id: uuid.UUID) -> list[ProcessingArtifact]:
    return list(
        db.execute(
            select(ProcessingArtifact)
            .where(ProcessingArtifact.job_id == job_id)
            .order_by(ProcessingArtifact.artifact_type)
        ).scalars()
    )


def csv_to_json_array(src: Path, dest: Path, chunk_size: int = 50_000) -> int:
    """Convert a CSV artifact to a JSON array file chunk by chunk (bounded memory)."""
    n = 0
    with open(dest, "w", encoding="utf-8") as out:
        out.write("[")
        for chunk in pd.read_csv(src, chunksize=chunk_size, dtype=str, keep_default_na=False):
            for rec in chunk.to_dict("records"):
                out.write(("," if n else "") + json.dumps(rec, ensure_ascii=False))
                n += 1
        out.write("]")
    return n

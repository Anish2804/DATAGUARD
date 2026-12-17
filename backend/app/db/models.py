"""SQLAlchemy 2.x ORM models. See DATABASE.md for the full description."""

from __future__ import annotations

import enum
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.core.visitor import current_visitor


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSONB, list[Any]: JSONB, uuid.UUID: UUID(as_uuid=True)}


class DatasetStatus(enum.StrEnum):
    UPLOADED = "UPLOADED"
    PROFILING = "PROFILING"
    READY = "READY"
    VALIDATING = "VALIDATING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    DELETED = "DELETED"


class JobStatus(enum.StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    CANCELLED = "CANCELLED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"

    @property
    def is_terminal(self) -> bool:
        return self in (JobStatus.CANCELLED, JobStatus.COMPLETED, JobStatus.FAILED)


def _enum(e: type[enum.Enum], name: str) -> Enum:
    return Enum(
        e,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=32,
        values_callable=lambda x: [m.value for m in x],
    )


def _pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


class Owned:
    """Rows created by a public-demo visitor carry that visitor's token; NULL means shared (see db/scope.py)."""

    owner: Mapped[str | None] = mapped_column(String(64), index=True, default=lambda: current_visitor.get())


class Dataset(Owned, Base):
    __tablename__ = "datasets"

    id: Mapped[uuid.UUID] = _pk()
    filename: Mapped[str] = mapped_column(String(255))
    storage_filename: Mapped[str] = mapped_column(String(64), unique=True)
    storage_path: Mapped[str] = mapped_column(String(1024))
    file_format: Mapped[str] = mapped_column(String(16), index=True)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    record_count: Mapped[int | None] = mapped_column(BigInteger)
    column_count: Mapped[int | None] = mapped_column(Integer)
    schema: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ingestion_report: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    profile_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[DatasetStatus] = mapped_column(_enum(DatasetStatus, "dataset_status"), index=True)
    profiling_status: Mapped[JobStatus | None] = mapped_column(_enum(JobStatus, "dataset_profiling_status"))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    columns: Mapped[list[DatasetColumn]] = relationship(
        back_populates="dataset", cascade="all, delete-orphan", order_by="DatasetColumn.position"
    )


class DatasetColumn(Base):
    __tablename__ = "dataset_columns"
    __table_args__ = (UniqueConstraint("dataset_id", "column_name", name="uq_dataset_column"),)

    id: Mapped[uuid.UUID] = _pk()
    dataset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("datasets.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    column_name: Mapped[str] = mapped_column(String(255))
    inferred_type: Mapped[str] = mapped_column(String(32))
    null_count: Mapped[int] = mapped_column(BigInteger)
    unique_count: Mapped[int | None] = mapped_column(BigInteger)
    profiling_statistics: Mapped[dict[str, Any]] = mapped_column(JSONB)

    dataset: Mapped[Dataset] = relationship(back_populates="columns")


class ProfilingJob(Owned, Base):
    __tablename__ = "profiling_jobs"

    id: Mapped[uuid.UUID] = _pk()
    dataset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("datasets.id", ondelete="CASCADE"), index=True)
    status: Mapped[JobStatus] = mapped_column(_enum(JobStatus, "profiling_job_status"), index=True)
    worker_id: Mapped[str | None] = mapped_column(String(255))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[float | None] = mapped_column(Float)
    peak_memory_bytes: Mapped[int | None] = mapped_column(BigInteger)
    error_message: Mapped[str | None] = mapped_column(Text)


class ValidationRule(Base):
    """Catalogue of available rules, synchronised from the in-code registry at startup."""

    __tablename__ = "validation_rules"

    id: Mapped[uuid.UUID] = _pk()
    rule_code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    category: Mapped[str] = mapped_column(String(64))
    dimension: Mapped[str] = mapped_column(String(32))
    scope: Mapped[str] = mapped_column(String(16))
    description: Mapped[str] = mapped_column(Text)
    default_severity: Mapped[str] = mapped_column(String(16))
    configuration_schema: Mapped[dict[str, Any]] = mapped_column(JSONB)


class ValidationJob(Owned, Base):
    __tablename__ = "validation_jobs"

    id: Mapped[uuid.UUID] = _pk()
    dataset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("datasets.id", ondelete="CASCADE"), index=True)
    status: Mapped[JobStatus] = mapped_column(_enum(JobStatus, "validation_job_status"), index=True)
    total_records: Mapped[int | None] = mapped_column(BigInteger)
    processed_records: Mapped[int] = mapped_column(BigInteger, default=0)
    valid_records: Mapped[int | None] = mapped_column(BigInteger)
    invalid_records: Mapped[int | None] = mapped_column(BigInteger)
    total_violations: Mapped[int | None] = mapped_column(BigInteger)
    malformed_records: Mapped[int | None] = mapped_column(BigInteger)
    quality_score: Mapped[float | None] = mapped_column(Float)
    score_breakdown: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    score_weights: Mapped[dict[str, Any]] = mapped_column(JSONB)
    chunk_size: Mapped[int] = mapped_column(Integer)
    throughput_records_per_second: Mapped[float | None] = mapped_column(Float)
    peak_memory_bytes: Mapped[int | None] = mapped_column(BigInteger)
    timings: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    worker_id: Mapped[str | None] = mapped_column(String(255))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[float | None] = mapped_column(Float)

    rules: Mapped[list[ValidationJobRule]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="ValidationJobRule.rule_index"
    )


class ValidationJobRule(Base):
    __tablename__ = "validation_job_rules"
    __table_args__ = (UniqueConstraint("validation_job_id", "rule_index", name="uq_job_rule_index"),)

    id: Mapped[uuid.UUID] = _pk()
    validation_job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("validation_jobs.id", ondelete="CASCADE"), index=True
    )
    rule_index: Mapped[int] = mapped_column(Integer)
    rule_code: Mapped[str] = mapped_column(String(64), index=True)
    severity: Mapped[str] = mapped_column(String(16))
    configuration: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    evaluated_count: Mapped[int | None] = mapped_column(BigInteger)
    passed_count: Mapped[int | None] = mapped_column(BigInteger)
    failed_count: Mapped[int | None] = mapped_column(BigInteger)
    skipped_count: Mapped[int | None] = mapped_column(BigInteger)
    failure_rate: Mapped[float | None] = mapped_column(Float)
    duration_ms: Mapped[float | None] = mapped_column(Float)
    result_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    job: Mapped[ValidationJob] = relationship(back_populates="rules")


class ValidationIssue(Base):
    __tablename__ = "validation_issues"
    __table_args__ = (
        Index("ix_issue_job_rule", "validation_job_id", "rule_code"),
        Index("ix_issue_job_column", "validation_job_id", "column_name"),
        Index("ix_issue_job_row", "validation_job_id", "row_reference"),
    )

    id: Mapped[uuid.UUID] = _pk()
    validation_job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("validation_jobs.id", ondelete="CASCADE"))
    rule_index: Mapped[int] = mapped_column(Integer)
    rule_code: Mapped[str] = mapped_column(String(64))
    column_name: Mapped[str | None] = mapped_column(String(255))
    row_reference: Mapped[int | None] = mapped_column(BigInteger)
    severity: Mapped[str] = mapped_column(String(16))
    error_message: Mapped[str] = mapped_column(Text)
    value: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SchemaBaseline(Owned, Base):
    __tablename__ = "schema_baselines"
    __table_args__ = (
        UniqueConstraint(
            "dataset_name", "version", "owner", name="uq_baseline_version", postgresql_nulls_not_distinct=True
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    dataset_name: Mapped[str] = mapped_column(String(255), index=True)
    version: Mapped[int] = mapped_column(Integer)
    source_dataset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("datasets.id", ondelete="SET NULL"), nullable=True
    )
    schema: Mapped[dict[str, Any]] = mapped_column(JSONB)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProcessingJob(Owned, Base):
    """Cleaning / export jobs."""

    __tablename__ = "processing_jobs"

    id: Mapped[uuid.UUID] = _pk()
    dataset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("datasets.id", ondelete="CASCADE"), index=True)
    job_type: Mapped[str] = mapped_column(String(32))
    status: Mapped[JobStatus] = mapped_column(_enum(JobStatus, "processing_job_status"), index=True)
    configuration: Mapped[dict[str, Any]] = mapped_column(JSONB)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    worker_id: Mapped[str | None] = mapped_column(String(255))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[float | None] = mapped_column(Float)


class ProcessingArtifact(Owned, Base):
    __tablename__ = "processing_artifacts"
    __table_args__ = (UniqueConstraint("job_id", "artifact_type", name="uq_artifact_job_type"),)

    id: Mapped[uuid.UUID] = _pk()
    dataset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("datasets.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    artifact_type: Mapped[str] = mapped_column(String(64))
    storage_path: Mapped[str] = mapped_column(String(1024))
    file_size_bytes: Mapped[int] = mapped_column(BigInteger)
    content_type: Mapped[str] = mapped_column(String(128))
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProcessingLog(Base):
    __tablename__ = "processing_logs"

    id: Mapped[uuid.UUID] = _pk()
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    level: Mapped[str] = mapped_column(String(16))
    message: Mapped[str] = mapped_column(Text)
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class StoredFile(Base):
    """Uploaded files and artifacts shared between instances without a common disk (services/filestore.py)."""

    __tablename__ = "stored_files"

    key: Mapped[str] = mapped_column(String(512), primary_key=True)
    content: Mapped[bytes] = mapped_column(LargeBinary)

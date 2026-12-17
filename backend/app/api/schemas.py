"""Pydantic v2 request / response schemas for the public API."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page[T](BaseModel):
    items: list[T]
    total: int
    page: int
    page_size: int


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any | None = None
    request_id: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody


class DatasetOut(ORM):
    id: uuid.UUID
    filename: str
    storage_filename: str
    file_format: str
    file_size_bytes: int
    sha256: str
    record_count: int | None
    column_count: int | None
    status: str
    profiling_status: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime
    shared: bool = False  # built-in sample of the public demo: read-only
    latest_quality_score: float | None = None
    latest_validation_job_id: uuid.UUID | None = None


class DatasetDetail(DatasetOut):
    schema_: dict[str, Any] | None = Field(default=None, alias="schema", serialization_alias="schema")
    ingestion_report: dict[str, Any] | None
    profile_summary: dict[str, Any] | None

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class UploadResponse(BaseModel):
    dataset: DatasetOut
    profiling_job_id: uuid.UUID


class ProfilingJobOut(ORM):
    id: uuid.UUID
    dataset_id: uuid.UUID
    status: str
    worker_id: str | None
    attempts: int
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    duration_ms: float | None
    peak_memory_bytes: int | None
    error_message: str | None


class ColumnProfileOut(ORM):
    column_name: str
    position: int
    inferred_type: str
    null_count: int
    unique_count: int | None
    profiling_statistics: dict[str, Any]


class ProfileOut(BaseModel):
    dataset_id: uuid.UUID
    profiling_status: str | None
    summary: dict[str, Any] | None
    columns: list[ColumnProfileOut]


class RuleMeta(BaseModel):
    rule_code: str
    name: str
    description: str
    category: str
    dimension: str
    scope: str
    default_severity: str
    configuration_schema: dict[str, Any]
    explanation: str


class RuleSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule_code: str = Field(min_length=1, max_length=64)
    config: dict[str, Any] = Field(default_factory=dict)
    severity: Literal["info", "warning", "error", "critical"] | None = None


class ValidationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rules: list[RuleSpec] = Field(min_length=1, max_length=100)
    score_weights: dict[str, float] | None = None
    chunk_size: int | None = Field(default=None, ge=100, le=1_000_000)


class ValidationJobOut(ORM):
    id: uuid.UUID
    dataset_id: uuid.UUID
    status: str
    total_records: int | None
    processed_records: int
    valid_records: int | None
    invalid_records: int | None
    total_violations: int | None
    malformed_records: int | None
    quality_score: float | None
    score_weights: dict[str, Any]
    chunk_size: int
    throughput_records_per_second: float | None
    peak_memory_bytes: int | None
    worker_id: str | None
    attempts: int
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    duration_ms: float | None
    progress_percent: float | None = None


class ValidationJobDetail(ValidationJobOut):
    score_breakdown: dict[str, Any] | None
    timings: dict[str, Any] | None
    artifacts: list[ArtifactOut] = []


class JobRuleOut(ORM):
    rule_index: int
    rule_code: str
    severity: str
    configuration: dict[str, Any]
    status: str
    evaluated_count: int | None
    passed_count: int | None
    failed_count: int | None
    skipped_count: int | None
    failure_rate: float | None
    duration_ms: float | None
    result_summary: dict[str, Any] | None


class IssueOut(ORM):
    id: uuid.UUID
    rule_index: int
    rule_code: str
    column_name: str | None
    row_reference: int | None
    severity: str
    error_message: str
    value: str | None


class ArtifactOut(ORM):
    id: uuid.UUID
    dataset_id: uuid.UUID
    job_id: uuid.UUID | None
    artifact_type: str
    file_size_bytes: int
    content_type: str
    metadata_: dict[str, Any] = Field(serialization_alias="metadata")
    created_at: datetime


class BaselineCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_name: str | None = Field(default=None, max_length=255)


class BaselineOut(ORM):
    id: uuid.UUID
    dataset_name: str
    version: int
    source_dataset_id: uuid.UUID | None
    schema_: dict[str, Any] = Field(alias="schema", serialization_alias="schema")
    is_active: bool
    created_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class SchemaDiffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baseline_id: uuid.UUID | None = None
    dataset_name: str | None = None


class ProcessingJobOut(ORM):
    id: uuid.UUID
    dataset_id: uuid.UUID
    job_type: str
    status: str
    configuration: dict[str, Any]
    result: dict[str, Any] | None
    error_message: str | None
    attempts: int
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    duration_ms: float | None
    artifacts: list[ArtifactOut] = []


ValidationJobDetail.model_rebuild()

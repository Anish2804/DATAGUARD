"""Prometheus metrics. Labels are low-cardinality (format, rule_code, job_type, status) only."""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

REGISTRY = CollectorRegistry(auto_describe=True)

DATASETS_UPLOADED = Counter("dataguard_datasets_uploaded_total", "Datasets uploaded", ["format"], registry=REGISTRY)
RECORDS_PROCESSED = Counter(
    "dataguard_records_processed_total", "Records processed by jobs", ["job_type", "format"], registry=REGISTRY
)
VALIDATION_JOBS = Counter("dataguard_validation_jobs_total", "Validation jobs finished", ["status"], registry=REGISTRY)
VALIDATION_FAILURES = Counter(
    "dataguard_validation_failures_total", "Rule violations detected", ["rule_code", "dimension"], registry=REGISTRY
)
PROCESSING_DURATION = Histogram(
    "dataguard_processing_duration_seconds",
    "Job processing duration",
    ["job_type", "format"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 900, 1800),
    registry=REGISTRY,
)
RECORDS_PER_SECOND = Gauge(
    "dataguard_records_per_second", "Throughput of the most recent job", ["job_type", "format"], registry=REGISTRY
)
ACTIVE_JOBS = Gauge("dataguard_active_jobs", "Jobs currently running in this process", ["job_type"], registry=REGISTRY)
PROCESSING_MEMORY = Gauge(
    "dataguard_processing_memory_bytes", "Peak RSS of the most recent job", ["job_type"], registry=REGISTRY
)
RULE_DURATION = Histogram(
    "dataguard_rule_execution_duration_seconds",
    "Per-rule execution time within a job",
    ["rule_code"],
    buckets=(0.001, 0.005, 0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
    registry=REGISTRY,
)
QUALITY_SCORE = Gauge(
    "dataguard_quality_score", "Overall quality score of the most recent validation", registry=REGISTRY
)
HTTP_REQUESTS = Histogram(
    "dataguard_http_request_duration_seconds", "HTTP request latency", ["method", "route", "status"], registry=REGISTRY
)
JOB_FAILURES = Counter("dataguard_job_failures_total", "Jobs that ended FAILED", ["job_type"], registry=REGISTRY)

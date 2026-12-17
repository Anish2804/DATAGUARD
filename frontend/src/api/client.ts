/* Typed client for the DATAGUARD REST API (/api/v1). All pages use real backend data. */

export const API_BASE = (import.meta.env.VITE_API_BASE as string | undefined) ?? "/api/v1";

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public details?: unknown) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, init);
  if (!res.ok) {
    let code = "http_error";
    let message = `${res.status} ${res.statusText}`;
    let details: unknown;
    try {
      const body = await res.json();
      code = body?.error?.code ?? code;
      message = body?.error?.message ?? message;
      details = body?.error?.details;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, code, message, details);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const qs = (params: Record<string, string | number | boolean | undefined | null | string[]>) => {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "") continue;
    if (Array.isArray(v)) v.forEach((x) => sp.append(k, x));
    else sp.set(k, String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
};

// ------------------------------------------------------------------------------------- types

export interface Page<T> { items: T[]; total: number; page: number; page_size: number }

export interface SchemaColumn { name: string; type: string; nullable: boolean | null; position: number }
export interface Dataset {
  id: string; filename: string; storage_filename: string; file_format: string; file_size_bytes: number;
  record_count: number | null; column_count: number | null; status: string; profiling_status: string | null;
  error_message: string | null; created_at: string; updated_at: string;
  shared?: boolean; latest_quality_score: number | null; latest_validation_job_id: string | null;
}
export interface DatasetDetail extends Dataset {
  schema: { columns: SchemaColumn[]; native?: Record<string, unknown> | null } | null;
  ingestion_report: Record<string, unknown> | null;
  profile_summary: Record<string, unknown> | null;
}

export interface NumericStats {
  count: number; exact: boolean; min: number; max: number; mean: number; median: number; std: number;
  p01: number; p05: number; q1: number; q3: number; p95: number; p99: number; iqr: number;
  lower_fence: number; upper_fence: number; outlier_count: number; outlier_examples: number[];
  histogram: { start: number; end: number; count: number }[];
}
export interface ColumnStats {
  name: string; inferred_type: string; total_count: number; null_count: number; non_null_count: number;
  missing_percentage: number; blank_count: number; unique_count: number; unique_exact: boolean;
  duplicate_count: number | null; type_mismatch_count: number; frequency_exact: boolean;
  top_values: { value: string; count: number; percentage: number }[]; distinct_examples: string[];
  numeric: NumericStats | null;
  string: { min_length: number; max_length: number; avg_length: number; blank_count: number;
    pattern_distribution: { pattern: string; count: number }[]; pattern_exact: boolean } | null;
  date: { format: string | null; earliest: string; latest: string | null; invalid_count: number;
    distribution_by_month: { month: string; count: number }[] } | null;
  boolean: { true_count: number; false_count: number } | null;
}
export interface ColumnProfile {
  column_name: string; position: number; inferred_type: string; null_count: number; unique_count: number | null;
  profiling_statistics: ColumnStats;
}
export interface Profile { dataset_id: string; profiling_status: string | null; summary: Record<string, number | string> | null; columns: ColumnProfile[] }

export interface RuleMeta {
  rule_code: string; name: string; description: string; category: string; dimension: string; scope: string;
  default_severity: string; configuration_schema: JsonSchema; explanation: string;
}
export interface JsonSchema {
  properties?: Record<string, JsonSchemaProp>; required?: string[]; $defs?: Record<string, JsonSchemaProp>;
}
export interface JsonSchemaProp {
  type?: string; enum?: string[]; default?: unknown; anyOf?: JsonSchemaProp[]; items?: JsonSchemaProp;
  description?: string; minimum?: number; maximum?: number; $ref?: string; format?: string;
}

export interface Artifact {
  id: string; dataset_id: string; job_id: string | null; artifact_type: string; file_size_bytes: number;
  content_type: string; metadata: Record<string, unknown>; created_at: string;
}
export interface ScoreDimension {
  score: number | null; assessed: boolean; configured_weight: number; effective_weight: number;
  components: { type: string; score: number; [k: string]: unknown }[]; rules: string[]; explanation: string;
}
export interface ScoreBreakdown { overall_score: number | null; dimensions: Record<string, ScoreDimension>; weights: Record<string, number>; method: string }
export interface ValidationJob {
  id: string; dataset_id: string; status: string; total_records: number | null; processed_records: number;
  valid_records: number | null; invalid_records: number | null; total_violations: number | null;
  malformed_records: number | null; quality_score: number | null; score_weights: Record<string, number>;
  chunk_size: number; throughput_records_per_second: number | null; peak_memory_bytes: number | null;
  worker_id: string | null; attempts: number; error_message: string | null; created_at: string;
  started_at: string | null; completed_at: string | null; duration_ms: number | null; progress_percent: number | null;
  score_breakdown?: ScoreBreakdown | null; timings?: Record<string, unknown> | null; artifacts?: Artifact[];
}
export interface RuleSummary {
  rule_index: number; rule_code: string; name: string; scope: string; dimension: string; severity: string;
  column: string | null; evaluated_count: number; passed_count: number; failed_count: number; skipped_count: number;
  failure_rate: number; duration_ms: number; issues_truncated: boolean; explanation: string; error_examples: string[];
  checks?: { target: string; passed: boolean; message: string }[];
}
export interface JobRule {
  rule_index: number; rule_code: string; severity: string; configuration: Record<string, unknown>; status: string;
  evaluated_count: number | null; passed_count: number | null; failed_count: number | null; skipped_count: number | null;
  failure_rate: number | null; duration_ms: number | null; result_summary: RuleSummary | null;
}
export interface Issue {
  id: string; rule_index: number; rule_code: string; column_name: string | null; row_reference: number | null;
  severity: string; error_message: string; value: string | null;
}
export interface Report {
  job_id: string; dataset_id: string;
  records: { evaluated: number; valid: number; invalid: number; invalid_percentage: number; total_violations: number;
    malformed_not_evaluated: number; definitions: Record<string, string> };
  quality_score: ScoreBreakdown; rules: RuleSummary[]; failures_by_dimension: Record<string, number>;
  failures_by_severity: Record<string, number>;
  recommendations: { rule_code: string; column: string | null; severity: string; impact: string; recommendation: string }[];
  performance: { elapsed_seconds: number; throughput_records_per_second: number; peak_rss_bytes: number };
  artifacts: Artifact[];
}
export interface Baseline { id: string; dataset_name: string; version: number; source_dataset_id: string | null; schema: { columns: SchemaColumn[] }; is_active: boolean; created_at: string }
export interface SchemaDiff {
  baseline: { id: string; dataset_name: string; version: number };
  added_columns: string[]; removed_columns: string[];
  rename_candidates: { from: string; to: string; evidence: string[]; confidence: string }[];
  type_changes: { column: string; from: string; to: string; compatible: boolean }[];
  nullability_changes: { column: string; from: string; to: string; direction: string }[];
  unchanged_columns: string[]; has_drift: boolean; current_schema: { columns: SchemaColumn[] }; baseline_schema: { columns: SchemaColumn[] };
}
export interface ProcessingJob {
  id: string; dataset_id: string; job_type: string; status: string; configuration: Record<string, unknown>;
  result: { rows_in: number; rows_out: number; operations: Record<string, unknown>[] } | null;
  error_message: string | null; artifacts: Artifact[]; duration_ms: number | null;
}
export interface Summary {
  total_datasets: number; datasets_by_format: Record<string, number>; validation_jobs: number;
  validation_jobs_by_status: Record<string, number>; failed_validations: number; total_records_validated: number;
  total_invalid_records: number; average_quality_score: number | null; average_throughput_records_per_second: number | null;
  recent_uploads: { id: string; filename: string; file_format: string; status: string; record_count: number | null; created_at: string }[];
  recent_validation_jobs: { id: string; dataset_id: string; filename: string; status: string; quality_score: number | null; created_at: string }[];
}
export interface QualityMetrics {
  quality_trend: { completed_at: string; quality_score: number | null; records: number; invalid_records: number }[];
  failures_by_rule: Record<string, number>; failures_by_category: Record<string, number>; failures_by_dimension: Record<string, number>;
}
export interface PerformanceMetrics {
  targets: Record<string, number>;
  job_history: { job_id: string; filename: string; file_format: string; file_size_bytes: number; records: number;
    active_rules: number; duration_ms: number; throughput_records_per_second: number; peak_memory_bytes: number;
    chunk_size: number; completed_at: string }[];
  benchmark: BenchmarkResult | null;
  environment: { python: string; platform: string; processor: string; cpu_count_logical: number; cpu_count_physical: number;
    total_memory_bytes: number; versions: Record<string, string> };
}
export interface BenchmarkStat { median: number; mean: number; min: number; max: number; stdev: number }
export interface BenchmarkResult {
  generated_at: string; records: number; active_rules: number; repetitions: number; warmups: number;
  environment: Record<string, unknown>;
  formats: Record<string, { file_bytes: number; throughput_records_per_second: BenchmarkStat;
    validation_seconds: BenchmarkStat; ingestion_seconds: BenchmarkStat; profiling_seconds: BenchmarkStat;
    end_to_end_seconds: BenchmarkStat; peak_rss_bytes: number; all_rules_executed: boolean }>;
}

// ------------------------------------------------------------------------------------- calls

export const api = {
  health: () => request<{ status: string; checks: Record<string, string>; public_demo?: boolean }>("/health"),
  listDatasets: (p: { search?: string; file_format?: string; status?: string; page?: number; page_size?: number }) =>
    request<Page<Dataset>>(`/datasets${qs(p)}`),
  getDataset: (id: string) => request<DatasetDetail>(`/datasets/${id}`),
  deleteDataset: (id: string) => request<void>(`/datasets/${id}`, { method: "DELETE" }),
  history: (id: string) => request<{ job_type: string; job_id: string; status: string; created_at: string; duration_ms: number | null; quality_score?: number | null; error_message: string | null }[]>(`/datasets/${id}/history`),
  records: (id: string, offset: number, limit: number, columns?: string[]) =>
    request<{ columns: string[]; records: { row_reference: number; values: Record<string, unknown> }[] }>(
      `/datasets/${id}/records${qs({ offset, limit, columns })}`),
  profile: (id: string) => request<Profile>(`/datasets/${id}/profile`),
  reprofile: (id: string) => request<{ id: string }>(`/datasets/${id}/profile`, { method: "POST" }),
  upload: (file: File, fileFormat?: string, delimiter?: string) => {
    const fd = new FormData();
    fd.append("file", file);
    if (fileFormat) fd.append("file_format", fileFormat);
    if (delimiter) fd.append("delimiter", delimiter);
    return request<{ dataset: Dataset; profiling_job_id: string }>("/datasets/upload", { method: "POST", body: fd });
  },
  rules: () => request<RuleMeta[]>("/validation-rules"),
  validate: (id: string, body: { rules: { rule_code: string; config: Record<string, unknown>; severity?: string }[]; score_weights?: Record<string, number>; chunk_size?: number }) =>
    request<ValidationJob>(`/datasets/${id}/validate`, json(body)),
  listJobs: (p: { dataset_id?: string; status?: string; page?: number; page_size?: number }) =>
    request<Page<ValidationJob>>(`/validation-jobs${qs(p)}`),
  getJob: (id: string) => request<ValidationJob>(`/validation-jobs/${id}`),
  jobRules: (id: string) => request<JobRule[]>(`/validation-jobs/${id}/rules`),
  issues: (id: string, p: { rule_code?: string; column?: string; severity?: string; search?: string; page?: number; page_size?: number }) =>
    request<Page<Issue>>(`/validation-jobs/${id}/issues${qs(p)}`),
  report: (id: string) => request<Report>(`/validation-jobs/${id}/report`),
  cancel: (id: string) => request<ValidationJob>(`/validation-jobs/${id}/cancel`, { method: "POST" }),
  exportUrl: (id: string, kind: "invalid_records" | "issues", format: "csv" | "json") =>
    `${API_BASE}/validation-jobs/${id}/export${qs({ kind, format })}`,
  artifactUrl: (id: string) => `${API_BASE}/artifacts/${id}/download`,
  originalUrl: (id: string) => `${API_BASE}/datasets/${id}/download`,
  createBaseline: (id: string, dataset_name?: string) => request<Baseline>(`/datasets/${id}/schema-baselines`, json({ dataset_name })),
  baselines: (dataset_name?: string) => request<Page<Baseline>>(`/schema-baselines${qs({ dataset_name, page_size: 200 })}`),
  schemaDiff: (id: string, body: { baseline_id?: string; dataset_name?: string }) => request<SchemaDiff>(`/datasets/${id}/schema-diff`, json(body)),
  clean: (id: string, body: unknown) => request<ProcessingJob>(`/datasets/${id}/clean`, json(body)),
  processingJob: (id: string) => request<ProcessingJob>(`/processing-jobs/${id}`),
  summary: () => request<Summary>("/metrics/summary"),
  quality: () => request<QualityMetrics>("/metrics/quality"),
  performance: () => request<PerformanceMetrics>("/metrics/performance"),
};

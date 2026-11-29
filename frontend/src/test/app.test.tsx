import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api, qs, type RuleMeta } from "../api/client";
import { StatusBadge, fmtBytes, fmtInt } from "../components/ui";
import { BarViz } from "../components/charts";
import DatasetLibrary from "../pages/DatasetLibrary";
import { RuleForm, resolveProp } from "../pages/ValidationStudio";
import QualityReport from "../pages/QualityReport";

function mockFetch(routes: Record<string, unknown>) {
  const fn = vi.fn(async (url: string) => {
    const key = Object.keys(routes).find((k) => url.includes(k));
    if (!key) return new Response(JSON.stringify({ error: { code: "not_found", message: "nope" } }), { status: 404 });
    return new Response(JSON.stringify(routes[key]), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => vi.unstubAllGlobals());

describe("api client", () => {
  it("builds query strings and skips empty values", () => {
    expect(qs({ a: 1, b: "", c: undefined, d: ["x", "y"] })).toBe("?a=1&d=x&d=y");
    expect(qs({})).toBe("");
  });
  it("surfaces backend error envelopes as ApiError", async () => {
    mockFetch({});
    await expect(api.getDataset("x")).rejects.toMatchObject({ status: 404, code: "not_found" });
    await expect(api.getDataset("x")).rejects.toBeInstanceOf(ApiError);
  });
});

describe("formatting and badges", () => {
  it("formats numbers and bytes", () => {
    expect(fmtInt(1234567)).toBe("1,234,567");
    expect(fmtInt(null)).toBe("—");
    expect(fmtBytes(10_490_465)).toBe("10.0 MB");
  });
  it("status badge shows text, not colour alone", () => {
    render(<StatusBadge status="FAILED" />);
    expect(screen.getByText("FAILED")).toBeInTheDocument();
    expect(screen.getByText("✕")).toBeInTheDocument();
  });
});

describe("charts", () => {
  it("offers an accessible table view", () => {
    render(<BarViz title="Throughput" valueLabel="Records/s" data={[{ label: "CSV", value: 61000 }]} />);
    fireEvent.click(screen.getByRole("button", { name: "Table view" }));
    expect(screen.getByText("CSV")).toBeInTheDocument();
    expect(screen.getByText("61,000")).toBeInTheDocument();
  });
});

const RULE: RuleMeta = {
  rule_code: "NUMERIC_MIN_MAX", name: "Numeric range", description: "", category: "range", dimension: "validity",
  scope: "RECORD", default_severity: "error", explanation: "",
  configuration_schema: {
    required: ["column"],
    properties: {
      column: { type: "string" },
      min: { anyOf: [{ type: "number" }, { type: "null" }], default: null },
      inclusive: { type: "boolean", default: true },
      method: { $ref: "#/$defs/M" },
    },
    $defs: { M: { enum: ["iqr", "zscore"], type: "string" } },
  },
};

describe("validation studio rule form", () => {
  it("resolves anyOf and $ref schemas", () => {
    const schema = RULE.configuration_schema;
    expect(resolveProp(schema.properties!.min, schema)).toMatchObject({ p: { type: "number" }, nullable: true });
    expect(resolveProp(schema.properties!.method, schema).p.enum).toEqual(["iqr", "zscore"]);
  });
  it("renders typed inputs from the JSON schema and emits config", () => {
    const onChange = vi.fn();
    render(<RuleForm rule={RULE} config={{ column: "age", inclusive: true }} columns={["age", "income"]} baselines={[]} onChange={onChange} />);
    fireEvent.change(screen.getByLabelText("min"), { target: { value: "5" } });
    expect(onChange).toHaveBeenLastCalledWith({ column: "age", inclusive: true, min: 5 });
    fireEvent.change(screen.getByLabelText("column"), { target: { value: "income" } });
    expect(onChange).toHaveBeenLastCalledWith({ column: "income", inclusive: true });
    expect(screen.getByLabelText("method")).toBeInTheDocument();
  });
});

describe("pages use the real API shape", () => {
  it("dataset library lists datasets from /datasets", async () => {
    const fetchMock = mockFetch({
      "/datasets?": {
        items: [{
          id: "d1", filename: "customer_data.csv", storage_filename: "x.csv", file_format: "csv", file_size_bytes: 1024,
          record_count: 100000, column_count: 9, status: "COMPLETED", profiling_status: "COMPLETED", error_message: null,
          created_at: "2026-11-29T00:00:00Z", updated_at: "2026-11-29T00:00:00Z", latest_quality_score: 94.97,
          latest_validation_job_id: "j1",
        }],
        total: 1, page: 1, page_size: 20,
      },
    });
    render(<MemoryRouter><DatasetLibrary /></MemoryRouter>);
    expect(await screen.findByText("customer_data.csv")).toBeInTheDocument();
    expect(screen.getByText("100,000")).toBeInTheDocument();
    expect(screen.getByText("94.97")).toBeInTheDocument();
    expect(String(fetchMock.mock.calls[0][0])).toContain("/api/v1/datasets?page=1&page_size=20");
  });

  it("dataset library upload: hint without a file, multipart POST with one", async () => {
    const page = { items: [], total: 0, page: 1, page_size: 20 };
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.includes("/datasets/upload")) {
        return new Response(JSON.stringify({ dataset: { id: "d9", filename: "people.csv" }, profiling_job_id: "p9" }), { status: 201 });
      }
      void init;
      return new Response(JSON.stringify(page), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<MemoryRouter><DatasetLibrary /></MemoryRouter>);
    await screen.findByText("No datasets match.");

    fireEvent.click(screen.getByRole("button", { name: "Upload" }));
    expect(screen.getByRole("status")).toHaveTextContent("Choose a file first");
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("/upload"))).toBe(false);

    const file = new File(["id,name\n1,a\n"], "people.csv", { type: "text/csv" });
    fireEvent.change(screen.getByLabelText("Dataset file"), { target: { files: [file] } });
    expect(screen.getByText("people.csv")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Upload" }));

    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Uploaded people.csv"));
    const call = fetchMock.mock.calls.find(([u]) => String(u).includes("/upload"))!;
    expect(call[1]?.method).toBe("POST");
    expect((call[1]?.body as FormData).get("file")).toBeInstanceOf(File);
  });

  it("quality report renders scores, definitions and rule summary", async () => {
    mockFetch({
      "/validation-jobs/j1/report": {
        job_id: "j1", dataset_id: "d1",
        records: {
          evaluated: 100, valid: 90, invalid: 10, invalid_percentage: 10, total_violations: 12, malformed_not_evaluated: 0,
          definitions: { invalid: "records with at least one violation" },
        },
        quality_score: {
          overall_score: 91.5, method: "weighted mean", weights: {}, dimensions: {
            validity: {
              score: 90, assessed: true, configured_weight: 0.3, effective_weight: 1, rules: ["EMAIL_FORMAT#0"], explanation: "",
              components: [{ type: "records", score: 90, failing_records: 10, records_evaluated: 100 }],
            },
          },
        },
        rules: [{
          rule_index: 0, rule_code: "EMAIL_FORMAT", name: "Email format", scope: "RECORD", dimension: "validity", severity: "error",
          column: "email", evaluated_count: 100, passed_count: 90, failed_count: 10, skipped_count: 0, failure_rate: 0.1,
          duration_ms: 5, issues_truncated: false, explanation: "", error_examples: ["email: missing @"],
        }],
        failures_by_dimension: { validity: 10 }, failures_by_severity: { error: 10 },
        recommendations: [{ rule_code: "EMAIL_FORMAT", column: "email", severity: "error", impact: "10 records failed (10.00%)", recommendation: "Validate at entry." }],
        performance: { elapsed_seconds: 0.5, throughput_records_per_second: 200, peak_rss_bytes: 1000 }, artifacts: [],
      },
      "/validation-jobs/j1": {
        id: "j1", dataset_id: "d1", status: "COMPLETED", total_records: 100, processed_records: 100, valid_records: 90,
        invalid_records: 10, total_violations: 12, malformed_records: 0, quality_score: 91.5, score_weights: {}, chunk_size: 50000,
        throughput_records_per_second: 200, peak_memory_bytes: 1000, worker_id: "w", attempts: 1, error_message: null,
        created_at: "2026-11-29T00:00:00Z", started_at: null, completed_at: null, duration_ms: 500, progress_percent: 100, artifacts: [],
      },
    });
    render(<MemoryRouter initialEntries={["/jobs/j1"]}><Routes><Route path="/jobs/:id" element={<QualityReport />} /></Routes></MemoryRouter>);
    await waitFor(() => expect(screen.getByText("91.5")).toBeInTheDocument());
    expect(screen.getByText("Email format")).toBeInTheDocument();
    expect(screen.getByText(/Validate at entry/)).toBeInTheDocument();
    expect(screen.getByText(/records with at least one violation/)).toBeInTheDocument();
  });
});

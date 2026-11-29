import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api } from "../api/client";
import { BarViz, ScoreMeter } from "../components/charts";
import {
  Button, Card, Empty, ErrorBox, Loading, Pagination, ProgressBar, SeverityBadge, Stat, StatusBadge, Table,
  fmtBytes, fmtDate, fmtInt, fmtMs, fmtNum, fmtPct, useApi,
} from "../components/ui";
import { PageHeader } from "../components/PageHeader";

const ACTIVE = new Set(["PENDING", "RUNNING", "CANCEL_REQUESTED"]);
const DIM_LABEL: Record<string, string> = { completeness: "Completeness", uniqueness: "Uniqueness", validity: "Validity", consistency: "Consistency", schema_compliance: "Schema compliance" };

export default function QualityReport() {
  const { id } = useParams();
  return id ? <JobReport id={id} /> : <JobList />;
}

function JobList() {
  const [page, setPage] = useState(1);
  const jobs = useApi(() => api.listJobs({ page, page_size: 25 }), [page], (d) => (d?.items.some((j) => ACTIVE.has(j.status)) ? 2000 : null));
  const navigate = useNavigate();
  return (
    <>
      <PageHeader title="Validation jobs" subtitle="Persistent execution history" />
      <Card>
        <ErrorBox error={jobs.error} />
        {!jobs.data?.items.length ? <Empty>No validation jobs yet. Start one in the Validation Studio.</Empty> : (
          <>
            <Table head={["Job", "Status", "Records", "Invalid", "Score", "Duration", "Throughput", "Created"]}>
              {jobs.data.items.map((j) => (
                <tr key={j.id} className="cursor-pointer" onClick={() => navigate(`/jobs/${j.id}`)}>
                  <td className="font-mono text-xs text-accent">{j.id.slice(0, 8)}</td><td><StatusBadge status={j.status} /></td>
                  <td className="tabular">{fmtInt(j.total_records)}</td><td className="tabular">{fmtInt(j.invalid_records)}</td>
                  <td className="tabular">{fmtNum(j.quality_score)}</td><td className="tabular">{fmtMs(j.duration_ms)}</td>
                  <td className="tabular">{j.throughput_records_per_second ? `${fmtInt(Math.round(j.throughput_records_per_second))}/s` : "—"}</td>
                  <td>{fmtDate(j.created_at)}</td>
                </tr>
              ))}
            </Table>
            <Pagination page={page} pageSize={25} total={jobs.data.total} onPage={setPage} />
          </>
        )}
      </Card>
    </>
  );
}

function JobReport({ id }: { id: string }) {
  const job = useApi(() => api.getJob(id), [id], (d) => (d && ACTIVE.has(d.status) ? 1000 : null));
  const done = job.data?.status === "COMPLETED";
  const report = useApi(() => (done ? api.report(id) : Promise.resolve(undefined)), [id, done]);
  const [cancelError, setCancelError] = useState<Error | null>(null);
  if (job.loading && !job.data) return <Loading />;
  if (!job.data) return <ErrorBox error={job.error} />;
  const j = job.data;
  const r = report.data;

  const cancel = async () => {
    try { await api.cancel(id); await job.reload(); } catch (e) { setCancelError(e as Error); }
  };

  return (
    <>
      <PageHeader title="Quality report" subtitle={<>Job <span className="font-mono">{id}</span> · <StatusBadge status={j.status} /> · <Link className="text-accent hover:underline" to={`/datasets/${j.dataset_id}`}>dataset</Link></>}
        actions={<>
          {ACTIVE.has(j.status) && <Button variant="danger" onClick={cancel}>Cancel job</Button>}
          {done && <Link to={`/jobs/${id}/issues`}><Button variant="primary">Issue explorer</Button></Link>}
          {done && <a href={api.exportUrl(id, "invalid_records", "csv")}><Button>Invalid records CSV</Button></a>}
          {done && <a href={api.exportUrl(id, "invalid_records", "json")}><Button>Invalid records JSON</Button></a>}
          {r && r.artifacts.find((a) => a.artifact_type === "quality_report_json") && (
            <a href={api.artifactUrl(r.artifacts.find((a) => a.artifact_type === "quality_report_json")!.id)}><Button>Download report</Button></a>)}
        </>} />
      <ErrorBox error={cancelError ?? report.error} />
      {ACTIVE.has(j.status) && (
        <Card className="mb-4" title="Progress">
          <ProgressBar value={j.progress_percent ?? 0} />
          <div className="tabular mt-2 text-sm text-muted">{fmtInt(j.processed_records)} of {fmtInt(j.total_records)} records · attempt {j.attempts} · worker {j.worker_id ?? "pending"}</div>
        </Card>
      )}
      {j.status === "FAILED" && <ErrorBox error={new Error(j.error_message ?? "Job failed")} />}
      {j.status === "CANCELLED" && <Card><div className="text-sm">This job was cancelled; partial results were discarded.</div></Card>}
      {r && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
            <Stat label="Overall quality" value={fmtNum(r.quality_score.overall_score)} hint="weighted, 0–100" />
            <Stat label="Records evaluated" value={fmtInt(r.records.evaluated)} />
            <Stat label="Valid records" value={fmtInt(r.records.valid)} tone="good" />
            <Stat label="Invalid records" value={fmtInt(r.records.invalid)} hint={`${fmtPct(r.records.invalid_percentage)} · counted once each`} tone={r.records.invalid ? "bad" : undefined} />
            <Stat label="Rule violations" value={fmtInt(r.records.total_violations)} hint="one record can violate several rules" />
            <Stat label="Throughput" value={`${fmtInt(Math.round(r.performance.throughput_records_per_second))}/s`} hint={`${r.performance.elapsed_seconds.toFixed(2)} s · peak ${fmtBytes(r.performance.peak_rss_bytes)}`} />
          </div>
          <div className="mt-4 grid gap-4 lg:grid-cols-[1fr_1fr]">
            <Card title="Score breakdown">
              <div className="space-y-4">
                {Object.entries(r.quality_score.dimensions).map(([d, v]) => (
                  <div key={d}>
                    <ScoreMeter label={DIM_LABEL[d] ?? d} score={v.score} weight={v.effective_weight} note={v.assessed ? `${v.rules.length} rule(s)` : "no rules for this dimension"} />
                    {v.components.length > 0 && <div className="mt-1 text-xs text-muted">{v.components.map((c) => describe(c)).join(" · ")}</div>}
                  </div>
                ))}
              </div>
              <details className="mt-4 text-sm">
                <summary className="cursor-pointer font-medium">How the score is calculated</summary>
                <ul className="mt-2 space-y-1 text-xs text-muted">
                  <li><b>Record component</b> = 100 × (1 − unique failing records in the dimension ÷ records evaluated). A record failing several rules counts once.</li>
                  <li><b>Checks component</b> = 100 × passed column/dataset checks ÷ total checks.</li>
                  <li><b>Cells component</b> (completeness only) = 100 × (1 − null or blank cells ÷ all cells), from the profile.</li>
                  <li>Each dimension score is the mean of its components. Overall = Σ weight × score over assessed dimensions, with weights renormalised: {r.quality_score.method}.</li>
                  {Object.entries(r.records.definitions).map(([k, v]) => <li key={k}><b>{k}</b>: {v}</li>)}
                </ul>
              </details>
            </Card>
            <Card>
              <BarViz title="Violations by dimension" valueLabel="Violations" horizontal height={200}
                data={Object.entries(r.failures_by_dimension).map(([k, v]) => ({ label: DIM_LABEL[k] ?? k, value: v }))} />
              <div className="mt-4"><BarViz title="Violations by severity" valueLabel="Violations" height={180}
                data={["critical", "error", "warning", "info"].filter((s) => s in r.failures_by_severity).map((s) => ({ label: s, value: r.failures_by_severity[s] }))} /></div>
            </Card>
          </div>
          <Card className="mt-4" title="Rule-level summary">
            <Table head={["#", "Rule", "Column", "Severity", "Evaluated", "Passed", "Failed", "Skipped", "Failure rate", "Time", "Examples"]}>
              {r.rules.map((x) => (
                <tr key={x.rule_index}>
                  <td className="tabular text-muted">{x.rule_index}</td>
                  <td><div className="font-medium">{x.name}</div><div className="font-mono text-[11px] text-muted">{x.rule_code} · {x.scope}</div></td>
                  <td>{x.column ?? "—"}</td><td><SeverityBadge severity={x.severity} /></td>
                  <td className="tabular">{fmtInt(x.evaluated_count)}</td><td className="tabular">{fmtInt(x.passed_count)}</td>
                  <td className="tabular font-semibold">{x.failed_count ? <Link className="text-accent hover:underline" to={`/jobs/${id}/issues?rule_code=${x.rule_code}`}>{fmtInt(x.failed_count)}</Link> : 0}</td>
                  <td className="tabular">{fmtInt(x.skipped_count)}</td><td className="tabular">{fmtPct(x.failure_rate * 100)}</td>
                  <td className="tabular">{fmtMs(x.duration_ms)}</td>
                  <td className="max-w-xs truncate text-xs text-muted" title={x.error_examples.join("\n")}>{x.error_examples[0] ?? (x.checks?.find((c) => !c.passed)?.message ?? "")}</td>
                </tr>
              ))}
            </Table>
          </Card>
          <Card className="mt-4" title="Recommendations">
            {r.recommendations.length === 0 ? <div className="text-sm text-muted">No failures — nothing to recommend.</div> : (
              <ol className="m-0 space-y-2 pl-5 text-sm">
                {r.recommendations.map((x, i) => (
                  <li key={i}><span className="font-semibold">{x.rule_code}</span>{x.column && <> on <span className="font-mono">{x.column}</span></>} — {x.impact}. {x.recommendation}</li>
                ))}
              </ol>
            )}
          </Card>
        </>
      )}
    </>
  );
}

function describe(c: { type: string; [k: string]: unknown }): string {
  if (c.type === "records") return `records ${fmtNum(c.score as number)} (${fmtInt(c.failing_records as number)} failing of ${fmtInt(c.records_evaluated as number)})`;
  if (c.type === "checks") return `checks ${fmtNum(c.score as number)} (${c.passed_checks}/${c.total_checks} passed)`;
  return `cells ${fmtNum(c.score as number)} (${fmtInt(c.missing_cells as number)} missing of ${fmtInt(c.total_cells as number)})`;
}

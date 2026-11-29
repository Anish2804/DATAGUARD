import { Link } from "react-router-dom";
import { api } from "../api/client";
import { BarViz, LineViz } from "../components/charts";
import { Card, ErrorBox, Loading, Stat, StatusBadge, Table, fmtDate, fmtInt, fmtNum, useApi } from "../components/ui";
import { PageHeader } from "../components/PageHeader";

export default function Overview() {
  const summary = useApi(api.summary, []);
  const quality = useApi(api.quality, []);
  const perf = useApi(api.performance, []);
  if (summary.loading && !summary.data) return <Loading />;
  const s = summary.data;
  const q = quality.data;
  const history = [...(perf.data?.job_history ?? [])].reverse();
  const shortDate = (d: string) => new Date(d).toLocaleDateString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

  return (
    <>
      <PageHeader title="Overview" subtitle="Live figures from the DATAGUARD database" />
      <ErrorBox error={summary.error ?? quality.error ?? perf.error} />
      {s && (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
          <Stat label="Datasets" value={fmtInt(s.total_datasets)} />
          <Stat label="Records validated" value={fmtInt(s.total_records_validated)} />
          <Stat label="Validation jobs" value={fmtInt(s.validation_jobs)} />
          <Stat label="Avg quality score" value={fmtNum(s.average_quality_score)} hint="0–100, completed jobs" />
          <Stat label="Failed validations" value={fmtInt(s.failed_validations)} tone={s.failed_validations ? "bad" : undefined} />
          <Stat label="Avg throughput" value={s.average_throughput_records_per_second ? `${fmtInt(Math.round(s.average_throughput_records_per_second))}/s` : "—"} hint="records per second" />
        </div>
      )}
      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card><LineViz title="Data quality trend (overall score)" valueLabel="Score" domain={[0, 100]}
          data={(q?.quality_trend ?? []).filter((t) => t.quality_score !== null).map((t) => ({ label: shortDate(t.completed_at), value: t.quality_score as number }))} /></Card>
        <Card><BarViz title="Validation failures by category" valueLabel="Failures" horizontal
          data={Object.entries(q?.failures_by_category ?? {}).sort((a, b) => b[1] - a[1]).map(([label, value]) => ({ label, value }))} /></Card>
        <Card><BarViz title="Records processed per validation job" valueLabel="Records"
          data={history.map((h) => ({ label: shortDate(h.completed_at), value: h.records }))} /></Card>
        <Card><BarViz title="Processing throughput (records/second)" valueLabel="Records/s" target={{ value: 10_000, label: "target 10K/s" }}
          data={history.map((h) => ({ label: shortDate(h.completed_at), value: Math.round(h.throughput_records_per_second) }))} /></Card>
        <Card><BarViz title="Dataset format distribution" valueLabel="Datasets"
          data={Object.entries(s?.datasets_by_format ?? {}).map(([label, value]) => ({ label, value }))} /></Card>
        <Card title="Recent activity">
          <div className="grid gap-4 md:grid-cols-2">
            <div>
              <div className="mb-1 text-xs font-medium uppercase text-muted">Uploads</div>
              <Table head={["Dataset", "Status"]}>
                {(s?.recent_uploads ?? []).map((d) => (
                  <tr key={d.id}><td><Link className="text-accent hover:underline" to={`/datasets/${d.id}`}>{d.filename}</Link><div className="text-xs text-muted">{fmtDate(d.created_at)}</div></td><td><StatusBadge status={d.status} /></td></tr>
                ))}
              </Table>
            </div>
            <div>
              <div className="mb-1 text-xs font-medium uppercase text-muted">Validation jobs</div>
              <Table head={["Job", "Score"]}>
                {(s?.recent_validation_jobs ?? []).map((j) => (
                  <tr key={j.id}><td><Link className="text-accent hover:underline" to={`/jobs/${j.id}`}>{j.filename}</Link><div><StatusBadge status={j.status} /></div></td><td className="tabular">{fmtNum(j.quality_score)}</td></tr>
                ))}
              </Table>
            </div>
          </div>
        </Card>
      </div>
    </>
  );
}

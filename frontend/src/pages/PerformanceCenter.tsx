import { api } from "../api/client";
import { BarViz } from "../components/charts";
import { Card, Empty, ErrorBox, Loading, Stat, Table, fmtBytes, fmtDate, fmtInt, fmtMs, fmtNum, useApi } from "../components/ui";
import { PageHeader } from "../components/PageHeader";

export default function PerformanceCenter() {
  const perf = useApi(api.performance, []);
  if (perf.loading && !perf.data) return <Loading />;
  const p = perf.data;
  const b = p?.benchmark;
  const target = p?.targets.throughput_records_per_second ?? 10_000;

  return (
    <>
      <PageHeader title="Performance Center" subtitle="Required targets are shown separately from measured results. Nothing here is estimated." />
      <ErrorBox error={perf.error} />
      <Card title="Targets vs reproducible benchmark" className="mb-4">
        {!b ? <Empty>No benchmark results yet. Run <code>uv run python -m benchmarks.benchmark_report</code> in backend/.</Empty> : (
          <>
            <div className="mb-3 text-sm text-muted">
              {fmtInt(b.records)} records · {b.active_rules} active rules · {b.warmups} warm-up + {b.repetitions} measured runs per format · generated {fmtDate(b.generated_at)}
            </div>
            <Table head={["Format", "File size", "Target (records/s)", "Median measured", "Mean", "Min", "Max", "Std dev", "Status", "Validation (median)", "End-to-end (median)", "Peak RSS", "All rules ran"]}>
              {Object.entries(b.formats).map(([fmt, f]) => {
                const pass = f.throughput_records_per_second.min >= target;
                return (
                  <tr key={fmt}>
                    <td className="font-semibold uppercase">{fmt}</td><td className="tabular">{fmtBytes(f.file_bytes)}</td>
                    <td className="tabular">{fmtInt(target)}</td>
                    <td className="tabular font-semibold">{fmtInt(Math.round(f.throughput_records_per_second.median))}</td>
                    <td className="tabular">{fmtInt(Math.round(f.throughput_records_per_second.mean))}</td>
                    <td className="tabular">{fmtInt(Math.round(f.throughput_records_per_second.min))}</td>
                    <td className="tabular">{fmtInt(Math.round(f.throughput_records_per_second.max))}</td>
                    <td className="tabular">{fmtInt(Math.round(f.throughput_records_per_second.stdev))}</td>
                    <td>{pass ? <span className="text-good">✓ pass (min ≥ target)</span> : <span className="text-bad">✕ below target</span>}</td>
                    <td className="tabular">{fmtNum(f.validation_seconds.median, 3)} s</td>
                    <td className="tabular">{fmtNum(f.end_to_end_seconds.median, 3)} s</td>
                    <td className="tabular">{fmtBytes(f.peak_rss_bytes)}</td>
                    <td>{f.all_rules_executed ? "✓ yes" : "✕ no"}</td>
                  </tr>
                );
              })}
            </Table>
            <div className="mt-4">
              <BarViz title="Median validation throughput by format (records/s)" valueLabel="Records/s" target={{ value: target, label: "target" }}
                data={Object.entries(b.formats).map(([fmt, f]) => ({ label: fmt.toUpperCase(), value: Math.round(f.throughput_records_per_second.median) }))} />
            </div>
          </>
        )}
      </Card>
      {p && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Stat label="CPU" value={`${p.environment.cpu_count_physical}C / ${p.environment.cpu_count_logical}T`} hint={p.environment.processor || p.environment.platform} />
            <Stat label="RAM" value={fmtBytes(p.environment.total_memory_bytes)} />
            <Stat label="Python" value={p.environment.python} hint={Object.entries(p.environment.versions).map(([k, v]) => `${k} ${v}`).join(" · ")} />
            <Stat label="Jobs recorded" value={fmtInt(p.job_history.length)} hint="latest 100 completed validations" />
          </div>
          <Card className="mt-4" title="Validation run history (live jobs)">
            {!p.job_history.length ? <Empty>No completed validation jobs yet.</Empty> : (
              <Table head={["Completed", "Dataset", "Format", "Size", "Records", "Rules", "Chunk", "Duration", "Records/s", "Peak RSS"]}>
                {p.job_history.map((h) => (
                  <tr key={h.job_id}>
                    <td>{fmtDate(h.completed_at)}</td><td>{h.filename}</td><td className="uppercase">{h.file_format}</td>
                    <td className="tabular">{fmtBytes(h.file_size_bytes)}</td><td className="tabular">{fmtInt(h.records)}</td>
                    <td className="tabular">{h.active_rules}</td><td className="tabular">{fmtInt(h.chunk_size)}</td>
                    <td className="tabular">{fmtMs(h.duration_ms)}</td><td className="tabular">{fmtInt(Math.round(h.throughput_records_per_second))}</td>
                    <td className="tabular">{fmtBytes(h.peak_memory_bytes)}</td>
                  </tr>
                ))}
              </Table>
            )}
            <div className="mt-2 text-xs text-muted">Live job throughput = records ÷ engine time (pre-scan + main pass + finalisation) of that job; duration also includes persistence.</div>
          </Card>
        </>
      )}
    </>
  );
}

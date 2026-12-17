import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api/client";
import { BarViz } from "../components/charts";
import { Button, Card, ErrorBox, Loading, Stat, StatusBadge, Table, fmtInt, fmtMs, fmtNum, fmtPct, useApi } from "../components/ui";
import { PageHeader } from "../components/PageHeader";
import { ColumnDetail } from "./DatasetExplorer";

export default function ProfilingDashboard() {
  const { id = "" } = useParams();
  const ds = useApi(() => api.getDataset(id), [id], (d) => (d && ["UPLOADED", "PROFILING"].includes(d.status) ? 1500 : null));
  const prof = useApi(() => api.profile(id), [id, ds.data?.status]);
  const [col, setCol] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (prof.loading && !prof.data) return <Loading />;
  const p = prof.data;
  const sum = (p?.summary ?? {}) as Record<string, number>;
  const cols = p?.columns ?? [];
  const selected = cols.find((c) => c.column_name === (col ?? cols[0]?.column_name));

  const reprofile = async () => {
    setBusy(true);
    try { await api.reprofile(id); await ds.reload(); } finally { setBusy(false); }
  };

  return (
    <>
      <PageHeader title={`Profiling · ${ds.data?.filename ?? ""}`}
        subtitle={<>Status <StatusBadge status={p?.profiling_status ?? "PENDING"} /> · statistics computed in streaming chunks; approximations are labelled</>}
        actions={<><Link to={`/datasets/${id}`}><Button>Explorer</Button></Link>{!ds.data?.shared && <Button onClick={reprofile} disabled={busy}>Re-run profiling</Button>}</>} />
      <ErrorBox error={prof.error ?? ds.error} />
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
        <Stat label="Records" value={fmtInt(sum.record_count)} />
        <Stat label="Columns" value={fmtInt(sum.column_count)} />
        <Stat label="Completeness" value={fmtPct(sum.completeness_percentage)} hint="non-null, non-blank cells" />
        <Stat label="Missing cells" value={fmtInt((sum.null_cells ?? 0) + (sum.blank_cells ?? 0))} hint={`${fmtInt(sum.null_cells)} null · ${fmtInt(sum.blank_cells)} blank`} />
        <Stat label="Duplicate rows" value={fmtInt(sum.duplicate_row_count)} hint="exact, first occurrence kept" />
        <Stat label="Profiling time" value={fmtMs(sum.duration_ms)} hint={sum.throughput_records_per_second ? `${fmtInt(Math.round(sum.throughput_records_per_second))} rec/s` : undefined} />
      </div>
      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card><BarViz title="Missing values by column (%)" valueLabel="Missing %" horizontal height={Math.max(160, cols.length * 26 + 40)}
          data={cols.map((c) => ({ label: c.column_name, value: c.profiling_statistics.missing_percentage }))} /></Card>
        <Card><BarViz title="Unique values by column" valueLabel="Unique" horizontal height={Math.max(160, cols.length * 26 + 40)}
          data={cols.map((c) => ({ label: c.column_name, value: c.unique_count ?? 0 }))} /></Card>
      </div>
      <Card className="mt-4" title="Column statistics">
        <Table head={["Column", "Type", "Missing", "Unique", "Mismatch", "Min", "Max", "Mean", "Outliers"]}>
          {cols.map((c) => {
            const s = c.profiling_statistics;
            return (
              <tr key={c.column_name} className={selected?.column_name === c.column_name ? "bg-surface-2" : ""}>
                <td><button className="font-medium text-accent hover:underline" onClick={() => setCol(c.column_name)}>{c.column_name}</button></td>
                <td>{c.inferred_type}</td><td className="tabular">{fmtPct(s.missing_percentage)}</td>
                <td className="tabular">{fmtInt(c.unique_count)}</td><td className="tabular">{fmtInt(s.type_mismatch_count)}</td>
                <td className="tabular">{s.numeric ? fmtNum(s.numeric.min) : s.string ? `len ${s.string.min_length}` : "—"}</td>
                <td className="tabular">{s.numeric ? fmtNum(s.numeric.max) : s.string ? `len ${s.string.max_length}` : "—"}</td>
                <td className="tabular">{s.numeric ? fmtNum(s.numeric.mean) : "—"}</td>
                <td className="tabular">{s.numeric ? fmtInt(s.numeric.outlier_count) : "—"}</td>
              </tr>
            );
          })}
        </Table>
      </Card>
      {selected && (
        <Card className="mt-4" title={`Distribution · ${selected.column_name}`}>
          <ColumnDetail s={selected.profiling_statistics} />
          {selected.profiling_statistics.numeric && selected.profiling_statistics.numeric.outlier_examples.length > 0 && (
            <div className="mt-3 text-sm">Outlier candidates (outside {fmtNum(selected.profiling_statistics.numeric.lower_fence)} … {fmtNum(selected.profiling_statistics.numeric.upper_fence)}):{" "}
              <span className="tabular">{selected.profiling_statistics.numeric.outlier_examples.map((x) => fmtNum(x)).join(", ")}</span></div>
          )}
        </Card>
      )}
      <Card className="mt-4" title="Schema information">
        <pre className="m-0 max-h-64 overflow-auto text-xs">{JSON.stringify(ds.data?.schema, null, 2)}</pre>
      </Card>
    </>
  );
}

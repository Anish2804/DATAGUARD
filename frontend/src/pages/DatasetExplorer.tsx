import { useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, type ColumnStats } from "../api/client";
import { BarViz } from "../components/charts";
import { Button, Card, ErrorBox, Loading, Pagination, Stat, StatusBadge, Table, fmtBytes, fmtInt, fmtNum, fmtPct, inputCls, useApi } from "../components/ui";
import { PageHeader } from "../components/PageHeader";

const PAGE = 25;

export default function DatasetExplorer() {
  const { id = "" } = useParams();
  const ds = useApi(() => api.getDataset(id), [id], (d) => (d && ["UPLOADED", "PROFILING"].includes(d.status) ? 1500 : null));
  const profile = useApi(() => api.profile(id), [id, ds.data?.status]);
  const [selected, setSelected] = useState<string[]>([]);
  const [filter, setFilter] = useState("");
  const [page, setPage] = useState(1);
  const [focus, setFocus] = useState<string | null>(null);
  const columns = useMemo(() => (ds.data?.schema?.columns ?? []).map((c) => c.name), [ds.data]);
  const shown = selected.length ? selected : columns;
  const recs = useApi(() => api.records(id, (page - 1) * PAGE, PAGE, selected.length ? selected : undefined), [id, page, selected.join("|")]);
  const stats = useMemo(() => new Map((profile.data?.columns ?? []).map((c) => [c.column_name, c.profiling_statistics])), [profile.data]);

  if (ds.loading && !ds.data) return <Loading />;
  if (!ds.data) return <ErrorBox error={ds.error} />;
  const d = ds.data;
  const focusStats = focus ? stats.get(focus) : undefined;
  const visibleSchema = (d.schema?.columns ?? []).filter((c) => !filter || c.name.toLowerCase().includes(filter.toLowerCase()) || c.type.includes(filter.toLowerCase()));

  return (
    <>
      <PageHeader title={d.filename} subtitle={<>Dataset {d.id} · <StatusBadge status={d.status} /></>}
        actions={<>
          <Link to={`/datasets/${id}/profile`}><Button>Profiling dashboard</Button></Link>
          <Link to={`/validate?dataset=${id}`}><Button variant="primary">Validate</Button></Link>
          <a href={api.originalUrl(id)}><Button>Download original</Button></a>
        </>} />
      {d.error_message && <ErrorBox error={new Error(d.error_message)} />}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        <Stat label="Records" value={fmtInt(d.record_count)} />
        <Stat label="Columns" value={fmtInt(d.column_count)} />
        <Stat label="Format" value={d.file_format.toUpperCase()} />
        <Stat label="File size" value={fmtBytes(d.file_size_bytes)} />
        <Stat label="Malformed rows" value={fmtInt((d.ingestion_report?.malformed_count as number) ?? 0)} hint="excluded from evaluation, listed below" />
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-[1fr_1.3fr]">
        <Card title="Schema" actions={<input aria-label="Filter columns" className={`${inputCls} w-40`} placeholder="Filter columns/types" value={filter} onChange={(e) => setFilter(e.target.value)} />}>
          <Table head={["", "Column", "Type", "Nulls", "Unique", "Missing"]}>
            {visibleSchema.map((c) => {
              const st = stats.get(c.name);
              return (
                <tr key={c.name} className={focus === c.name ? "bg-surface-2" : ""}>
                  <td><input type="checkbox" aria-label={`Show ${c.name}`} checked={selected.includes(c.name)}
                    onChange={(e) => { setPage(1); setSelected((s) => (e.target.checked ? [...s, c.name] : s.filter((x) => x !== c.name))); }} /></td>
                  <td><button className="font-medium text-accent hover:underline" onClick={() => setFocus(c.name)}>{c.name}</button></td>
                  <td>{c.type}</td>
                  <td className="tabular">{fmtInt(st?.null_count)}</td>
                  <td className="tabular">{fmtInt(st?.unique_count)}{st && !st.unique_exact && "+"}</td>
                  <td className="tabular">{fmtPct(st?.missing_percentage)}</td>
                </tr>
              );
            })}
          </Table>
        </Card>
        <Card title={focus ? `Column · ${focus}` : "Column details"}>
          {focusStats ? <ColumnDetail s={focusStats} /> : <div className="text-sm text-muted">Select a column name to see its statistics and distribution.</div>}
        </Card>
      </div>

      <Card className="mt-4" title={`Sample records (${selected.length ? `${selected.length} columns` : "all columns"})`}>
        <ErrorBox error={recs.error} />
        {recs.data && (
          <>
            <Table head={["Row", ...shown]}>
              {recs.data.records.map((r) => (
                <tr key={r.row_reference}>
                  <td className="tabular text-muted">{r.row_reference}</td>
                  {shown.map((c) => <td key={c} className="max-w-64 truncate whitespace-nowrap">{r.values[c] === null || r.values[c] === undefined ? <span className="text-muted italic">null</span> : String(r.values[c])}</td>)}
                </tr>
              ))}
            </Table>
            <Pagination page={page} pageSize={PAGE} total={d.record_count ?? 0} onPage={setPage} />
          </>
        )}
      </Card>
      {Array.isArray(d.ingestion_report?.malformed_samples) && (d.ingestion_report!.malformed_samples as unknown[]).length > 0 && (
        <Card className="mt-4" title="Malformed records (not evaluated)">
          <Table head={["Location", "Reason", "Raw text"]}>
            {(d.ingestion_report!.malformed_samples as { location: number; reason: string; text: string }[]).map((m, i) => (
              <tr key={i}><td className="tabular">{m.location}</td><td>{m.reason}</td><td className="font-mono text-xs">{m.text}</td></tr>
            ))}
          </Table>
        </Card>
      )}
    </>
  );
}

export function ColumnDetail({ s }: { s: ColumnStats }) {
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm sm:grid-cols-3">
        <KV k="Type" v={s.inferred_type} /><KV k="Non-null" v={fmtInt(s.non_null_count)} /><KV k="Nulls" v={fmtInt(s.null_count)} />
        <KV k="Blank strings" v={fmtInt(s.blank_count)} /><KV k="Unique" v={`${fmtInt(s.unique_count)}${s.unique_exact ? "" : " (≥, approximate)"}`} />
        <KV k="Duplicates" v={fmtInt(s.duplicate_count)} /><KV k="Type mismatches" v={fmtInt(s.type_mismatch_count)} />
        {s.numeric && <><KV k="Min" v={fmtNum(s.numeric.min)} /><KV k="Max" v={fmtNum(s.numeric.max)} /><KV k="Mean" v={fmtNum(s.numeric.mean)} />
          <KV k="Median" v={fmtNum(s.numeric.median)} /><KV k="Std dev" v={fmtNum(s.numeric.std)} /><KV k="Q1 / Q3" v={`${fmtNum(s.numeric.q1)} / ${fmtNum(s.numeric.q3)}`} />
          <KV k="Outlier candidates (IQR)" v={fmtInt(s.numeric.outlier_count)} /><KV k="Exact" v={s.numeric.exact ? "yes" : "sampled"} /></>}
        {s.string && <><KV k="Length min/max" v={`${s.string.min_length} / ${s.string.max_length}`} /><KV k="Avg length" v={fmtNum(s.string.avg_length)} /></>}
        {s.date && <><KV k="Earliest" v={s.date.earliest.slice(0, 10)} /><KV k="Latest" v={s.date.latest?.slice(0, 10) ?? "—"} /><KV k="Invalid dates" v={fmtInt(s.date.invalid_count)} /></>}
      </div>
      {s.numeric && <BarViz title="Value distribution" valueLabel="Records" height={180}
        data={s.numeric.histogram.map((b) => ({ label: fmtNum(b.start, 0), value: b.count }))} />}
      {s.date && <BarViz title="Records by month" valueLabel="Records" height={180}
        data={s.date.distribution_by_month.map((m) => ({ label: m.month, value: m.count }))} />}
      {!s.numeric && s.top_values.length > 0 && <BarViz title={`Most frequent values${s.frequency_exact ? "" : " (approximate)"}`} valueLabel="Records" horizontal height={Math.min(320, 28 * Math.min(10, s.top_values.length) + 40)}
        data={s.top_values.slice(0, 10).map((t) => ({ label: t.value.length > 22 ? `${t.value.slice(0, 22)}…` : t.value, value: t.count }))} />}
      {s.string && s.string.pattern_distribution.length > 0 && (
        <div>
          <div className="mb-1 text-sm font-semibold">Patterns (A=upper, a=lower, 9=digit){s.string.pattern_exact ? "" : " · sampled"}</div>
          <Table head={["Pattern", "Count"]}>{s.string.pattern_distribution.slice(0, 6).map((p) => <tr key={p.pattern}><td className="font-mono text-xs">{p.pattern}</td><td className="tabular">{fmtInt(p.count)}</td></tr>)}</Table>
        </div>
      )}
    </div>
  );
}

const KV = ({ k, v }: { k: string; v: React.ReactNode }) => (
  <div><div className="text-xs text-muted">{k}</div><div className="tabular font-medium">{v}</div></div>
);

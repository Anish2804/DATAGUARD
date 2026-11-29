import { useState } from "react";
import { api, type SchemaDiff } from "../api/client";
import { Button, Card, ErrorBox, StatusBadge, Table, fmtDate, inputCls, useApi } from "../components/ui";
import { PageHeader } from "../components/PageHeader";

export default function SchemaMonitor() {
  const datasets = useApi(() => api.listDatasets({ page_size: 200 }), []);
  const baselines = useApi(() => api.baselines(), []);
  const [datasetId, setDatasetId] = useState("");
  const [baselineId, setBaselineId] = useState("");
  const [name, setName] = useState("");
  const [diff, setDiff] = useState<SchemaDiff | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [message, setMessage] = useState("");
  const ds = useApi(() => (datasetId ? api.getDataset(datasetId) : Promise.resolve(undefined)), [datasetId]);
  const profiled = (datasets.data?.items ?? []).filter((d) => ["READY", "COMPLETED", "VALIDATING"].includes(d.status));

  const compare = async () => {
    setError(null); setMessage("");
    try { setDiff(await api.schemaDiff(datasetId, baselineId ? { baseline_id: baselineId } : { dataset_name: name || undefined })); }
    catch (e) { setError(e as Error); setDiff(null); }
  };
  const accept = async () => {
    setError(null);
    try {
      const b = await api.createBaseline(datasetId, name || diff?.baseline.dataset_name || undefined);
      setMessage(`Saved baseline "${b.dataset_name}" version ${b.version} (now active).`);
      await baselines.reload();
      setBaselineId("");
      if (diff) setDiff(await api.schemaDiff(datasetId, { dataset_name: b.dataset_name }));
    } catch (e) { setError(e as Error); }
  };

  return (
    <>
      <PageHeader title="Schema Monitor" subtitle="Save schema baselines and detect drift. Renames are only suggested with evidence — never applied automatically." />
      <ErrorBox error={error ?? datasets.error} />
      {message && <div className="mb-3 text-sm text-good">✓ {message}</div>}
      <Card title="Compare" className="mb-4">
        <div className="flex flex-wrap items-end gap-2">
          <label className="flex flex-col text-xs text-muted">Dataset
            <select aria-label="Dataset" className={`${inputCls} mt-1`} value={datasetId} onChange={(e) => { setDatasetId(e.target.value); setDiff(null); }}>
              <option value="">Select…</option>{profiled.map((d) => <option key={d.id} value={d.id}>{d.filename}</option>)}
            </select></label>
          <label className="flex flex-col text-xs text-muted">Baseline
            <select aria-label="Baseline" className={`${inputCls} mt-1`} value={baselineId} onChange={(e) => setBaselineId(e.target.value)}>
              <option value="">Active baseline by name</option>
              {(baselines.data?.items ?? []).map((b) => <option key={b.id} value={b.id}>{b.dataset_name} v{b.version}{b.is_active ? " (active)" : ""}</option>)}
            </select></label>
          <label className="flex flex-col text-xs text-muted">Baseline name
            <input aria-label="Baseline name" className={`${inputCls} mt-1`} placeholder="default: file name" value={name} onChange={(e) => setName(e.target.value)} /></label>
          <Button variant="primary" disabled={!datasetId} onClick={compare}>Compare</Button>
          <Button disabled={!datasetId} onClick={accept}>{diff ? "Accept current schema as new baseline" : "Save as baseline"}</Button>
        </div>
      </Card>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Current schema">
          <Table head={["Column", "Type", "Nullable"]}>
            {(ds.data?.schema?.columns ?? []).map((c) => <tr key={c.name}><td>{c.name}</td><td>{c.type}</td><td>{String(c.nullable)}</td></tr>)}
          </Table>
        </Card>
        <Card title={diff ? `Baseline · ${diff.baseline.dataset_name} v${diff.baseline.version}` : "Baseline"}>
          <Table head={["Column", "Type", "Nullable"]}>
            {(diff?.baseline_schema.columns ?? []).map((c) => <tr key={c.name}><td>{c.name}</td><td>{c.type}</td><td>{String(c.nullable)}</td></tr>)}
          </Table>
        </Card>
      </div>
      {diff && (
        <Card className="mt-4" title={<>Drift report · <StatusBadge status={diff.has_drift ? "FAILED" : "COMPLETED"} /> {diff.has_drift ? "drift detected" : "no drift"}</>}>
          <div className="grid gap-4 md:grid-cols-2">
            <List title="Added columns" items={diff.added_columns} />
            <List title="Removed columns" items={diff.removed_columns} />
            <List title="Type changes" items={diff.type_changes.map((t) => `${t.column}: ${t.from} → ${t.to}${t.compatible ? " (widening)" : ""}`)} />
            <List title="Nullability changes" items={diff.nullability_changes.map((n) => `${n.column}: ${n.from} → ${n.to}`)} />
            <List title="Possible renames (review manually)" items={diff.rename_candidates.map((r) => `${r.from} → ${r.to} · ${r.confidence} confidence · ${r.evidence.join(", ")}`)} />
            <List title="Unchanged" items={diff.unchanged_columns} />
          </div>
        </Card>
      )}
      <Card className="mt-4" title="Saved baselines">
        <Table head={["Name", "Version", "Columns", "Active", "Created"]}>
          {(baselines.data?.items ?? []).map((b) => (
            <tr key={b.id}><td>{b.dataset_name}</td><td className="tabular">{b.version}</td><td className="tabular">{b.schema.columns.length}</td>
              <td>{b.is_active ? "✓ active" : "—"}</td><td>{fmtDate(b.created_at)}</td></tr>
          ))}
        </Table>
      </Card>
    </>
  );
}

const List = ({ title, items }: { title: string; items: string[] }) => (
  <div>
    <div className="mb-1 text-sm font-semibold">{title} <span className="tabular text-muted">({items.length})</span></div>
    {items.length ? <ul className="m-0 list-disc pl-5 text-sm">{items.map((i) => <li key={i}>{i}</li>)}</ul> : <div className="text-sm text-muted">None</div>}
  </div>
);

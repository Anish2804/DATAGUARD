import { useState } from "react";
import { Link } from "react-router-dom";
import { api, type Dataset } from "../api/client";
import { Button, Card, Empty, ErrorBox, Loading, Pagination, StatusBadge, Table, fmtBytes, fmtDate, fmtInt, fmtNum, inputCls, useApi } from "../components/ui";
import { PageHeader } from "../components/PageHeader";

const ACTIVE = new Set(["UPLOADED", "PROFILING", "VALIDATING"]);

export default function DatasetLibrary() {
  const [search, setSearch] = useState("");
  const [fmt, setFmt] = useState("");
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const list = useApi(() => api.listDatasets({ search, file_format: fmt, status, page, page_size: 20 }), [search, fmt, status, page],
    (d) => (d?.items.some((x) => ACTIVE.has(x.status)) ? 1500 : null));
  const [file, setFile] = useState<File | null>(null);
  const [declared, setDeclared] = useState("");
  const [busy, setBusy] = useState(false);
  const [uploadError, setUploadError] = useState<Error | null>(null);
  const [historyFor, setHistoryFor] = useState<Dataset | null>(null);

  const doUpload = async () => {
    if (!file) return;
    setBusy(true);
    setUploadError(null);
    try {
      await api.upload(file, declared || undefined);
      setFile(null);
      setPage(1);
      await list.reload();
    } catch (e) {
      setUploadError(e as Error);
    } finally {
      setBusy(false);
    }
  };
  const doDelete = async (d: Dataset) => {
    if (!window.confirm(`Delete ${d.filename}? The stored file and its artifacts are removed.`)) return;
    try { await api.deleteDataset(d.id); await list.reload(); } catch (e) { setUploadError(e as Error); }
  };

  return (
    <>
      <PageHeader title="Dataset Library" subtitle="Upload CSV, JSON (array or NDJSON) or Parquet. Every upload is profiled automatically." />
      <Card title="Upload dataset" className="mb-4">
        <div className="flex flex-wrap items-center gap-2">
          <input aria-label="Dataset file" type="file" accept=".csv,.json,.ndjson,.jsonl,.parquet" onChange={(e) => setFile(e.target.files?.[0] ?? null)} className="text-sm" />
          <select aria-label="Declared format" className={inputCls} value={declared} onChange={(e) => setDeclared(e.target.value)}>
            <option value="">Detect format from content</option>
            <option value="csv">CSV</option><option value="json">JSON array</option><option value="ndjson">NDJSON</option><option value="parquet">Parquet</option>
          </select>
          <Button variant="primary" disabled={!file || busy} onClick={doUpload}>{busy ? "Uploading…" : "Upload"}</Button>
        </div>
        <div className="mt-2"><ErrorBox error={uploadError} /></div>
      </Card>
      <Card>
        <div className="mb-3 flex flex-wrap gap-2">
          <input aria-label="Search datasets" className={`${inputCls} w-64`} placeholder="Search by name or id" value={search} onChange={(e) => { setSearch(e.target.value); setPage(1); }} />
          <select aria-label="Filter format" className={inputCls} value={fmt} onChange={(e) => { setFmt(e.target.value); setPage(1); }}>
            <option value="">All formats</option><option value="csv">CSV</option><option value="json">JSON</option><option value="ndjson">NDJSON</option><option value="parquet">Parquet</option>
          </select>
          <select aria-label="Filter status" className={inputCls} value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}>
            <option value="">All statuses</option>
            {["UPLOADED", "PROFILING", "READY", "VALIDATING", "COMPLETED", "FAILED"].map((s) => <option key={s}>{s}</option>)}
          </select>
        </div>
        <ErrorBox error={list.error} />
        {list.loading && !list.data ? <Loading /> : !list.data?.items.length ? <Empty>No datasets match.</Empty> : (
          <>
            <Table head={["Dataset", "Format", "Records", "Columns", "Size", "Uploaded", "Status", "Quality", ""]}>
              {list.data.items.map((d) => (
                <tr key={d.id}>
                  <td><Link className="font-medium text-accent hover:underline" to={`/datasets/${d.id}`}>{d.filename}</Link>
                    {d.error_message && <div className="text-xs text-bad">{d.error_message}</div>}</td>
                  <td className="uppercase">{d.file_format}</td>
                  <td className="tabular">{fmtInt(d.record_count)}</td>
                  <td className="tabular">{fmtInt(d.column_count)}</td>
                  <td className="tabular">{fmtBytes(d.file_size_bytes)}</td>
                  <td className="whitespace-nowrap">{fmtDate(d.created_at)}</td>
                  <td><StatusBadge status={d.status} /></td>
                  <td className="tabular">{d.latest_validation_job_id ? <Link className="text-accent hover:underline" to={`/jobs/${d.latest_validation_job_id}`}>{fmtNum(d.latest_quality_score)}</Link> : "—"}</td>
                  <td className="whitespace-nowrap text-right">
                    <Link className="mr-2 text-xs text-accent hover:underline" to={`/validate?dataset=${d.id}`}>Validate</Link>
                    <button className="mr-2 text-xs text-accent hover:underline" onClick={() => setHistoryFor(d)}>History</button>
                    <button className="text-xs text-bad hover:underline" onClick={() => doDelete(d)}>Delete</button>
                  </td>
                </tr>
              ))}
            </Table>
            <Pagination page={page} pageSize={20} total={list.data.total} onPage={setPage} />
          </>
        )}
      </Card>
      {historyFor && <HistoryPanel dataset={historyFor} onClose={() => setHistoryFor(null)} />}
    </>
  );
}

function HistoryPanel({ dataset, onClose }: { dataset: Dataset; onClose: () => void }) {
  const h = useApi(() => api.history(dataset.id), [dataset.id]);
  return (
    <Card className="mt-4" title={`Processing history · ${dataset.filename}`} actions={<Button onClick={onClose}>Close</Button>}>
      <ErrorBox error={h.error} />
      <Table head={["Type", "Status", "Started", "Duration", "Score", "Error"]}>
        {(h.data ?? []).map((e) => (
          <tr key={e.job_id}>
            <td>{e.job_type === "validation" ? <Link className="text-accent hover:underline" to={`/jobs/${e.job_id}`}>validation</Link> : e.job_type}</td>
            <td><StatusBadge status={e.status} /></td><td>{fmtDate(e.created_at)}</td>
            <td className="tabular">{e.duration_ms ? `${(e.duration_ms / 1000).toFixed(2)} s` : "—"}</td>
            <td className="tabular">{fmtNum(e.quality_score)}</td><td className="text-xs text-bad">{e.error_message}</td>
          </tr>
        ))}
      </Table>
    </Card>
  );
}

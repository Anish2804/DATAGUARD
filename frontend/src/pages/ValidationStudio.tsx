import { useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { ApiError, api, type JsonSchema, type JsonSchemaProp, type RuleMeta } from "../api/client";
import { Button, Card, ErrorBox, Loading, inputCls, useApi } from "../components/ui";
import { PageHeader } from "../components/PageHeader";

const COLUMN_FIELDS = new Set(["column", "left_column", "right_column"]);
const COLUMN_LIST_FIELDS = new Set(["columns", "allowed_columns"]);
const DEFAULT_WEIGHTS = { completeness: 0.25, uniqueness: 0.2, validity: 0.3, consistency: 0.1, schema_compliance: 0.15 };

interface Configured { key: number; rule: RuleMeta; config: Record<string, unknown>; severity: string }

/** Resolve anyOf(null)/$ref so the form can render one concrete field type. */
export function resolveProp(prop: JsonSchemaProp, schema: JsonSchema): { p: JsonSchemaProp; nullable: boolean } {
  let p = prop;
  let nullable = false;
  if (p.anyOf) {
    nullable = p.anyOf.some((x) => x.type === "null");
    const nonNull = p.anyOf.filter((x) => x.type !== "null");
    p = { ...nonNull[0], description: prop.description, default: prop.default };
  }
  if (p.$ref) {
    const ref = schema.$defs?.[p.$ref.split("/").pop() ?? ""];
    if (ref) p = { ...ref, description: prop.description ?? ref.description, default: prop.default };
  }
  return { p, nullable };
}

export default function ValidationStudio() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const [datasetId, setDatasetId] = useState(params.get("dataset") ?? "");
  const datasets = useApi(() => api.listDatasets({ page_size: 200 }), []);
  const rules = useApi(api.rules, []);
  const ds = useApi(() => (datasetId ? api.getDataset(datasetId) : Promise.resolve(undefined)), [datasetId]);
  const baselines = useApi(() => api.baselines(), []);
  const [plan, setPlan] = useState<Configured[]>([]);
  const [weights, setWeights] = useState<Record<string, number>>(DEFAULT_WEIGHTS);
  const [chunkSize, setChunkSize] = useState(50_000);
  const [error, setError] = useState<Error | null>(null);
  const [busy, setBusy] = useState(false);
  const [category, setCategory] = useState("");
  const columns = useMemo(() => (ds.data?.schema?.columns ?? []).map((c) => c.name), [ds.data]);
  const ready = ds.data && ["READY", "COMPLETED", "VALIDATING"].includes(ds.data.status);

  const add = (rule: RuleMeta) => {
    const config: Record<string, unknown> = {};
    for (const [name, raw] of Object.entries(rule.configuration_schema.properties ?? {})) {
      const { p } = resolveProp(raw, rule.configuration_schema);
      if (p.default !== undefined && p.default !== null) config[name] = p.default;
      else if (COLUMN_FIELDS.has(name) && columns.length) config[name] = columns[0];
    }
    setPlan((ps) => [...ps, { key: Date.now() + Math.random(), rule, config, severity: rule.default_severity }]);
  };
  const update = (key: number, patch: Partial<Configured>) => setPlan((ps) => ps.map((p) => (p.key === key ? { ...p, ...patch } : p)));

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const job = await api.validate(datasetId, {
        rules: plan.map((p) => ({ rule_code: p.rule.rule_code, config: p.config, severity: p.severity })),
        score_weights: weights, chunk_size: chunkSize,
      });
      navigate(`/jobs/${job.id}`);
    } catch (e) {
      setError(e as Error);
    } finally {
      setBusy(false);
    }
  };

  if (rules.loading && !rules.data) return <Loading />;
  const categories = [...new Set((rules.data ?? []).map((r) => r.category))];

  return (
    <>
      <PageHeader title="Validation Studio" subtitle="Select rules, configure parameters and severity, then run a validation job."
        actions={<Button variant="primary" disabled={!ready || !plan.length || busy} onClick={submit}>{busy ? "Starting…" : `Run validation (${plan.length} rules)`}</Button>} />
      <ErrorBox error={error ?? rules.error ?? ds.error} />
      {error instanceof ApiError && Array.isArray(error.details) && (
        <ul className="mt-2 text-sm text-bad">{(error.details as { loc: unknown[]; msg: string }[]).map((d, i) => <li key={i}>{d.loc.join(".")}: {d.msg}</li>)}</ul>
      )}
      <Card title="Dataset" className="mb-4">
        <select aria-label="Dataset" className={`${inputCls} w-full max-w-lg`} value={datasetId} onChange={(e) => { setDatasetId(e.target.value); setPlan([]); }}>
          <option value="">Select a dataset…</option>
          {(datasets.data?.items ?? []).map((d) => <option key={d.id} value={d.id}>{d.filename} · {d.file_format} · {d.record_count ?? "?"} records · {d.status}</option>)}
        </select>
        {ds.data && !ready && <div className="mt-2 text-sm text-bad">Dataset is {ds.data.status}; it must be profiled (READY) before validation.</div>}
      </Card>
      <div className="grid gap-4 lg:grid-cols-[320px_1fr]">
        <Card title="Rule catalogue" actions={
          <select aria-label="Rule category" className={inputCls} value={category} onChange={(e) => setCategory(e.target.value)}>
            <option value="">All</option>{categories.map((c) => <option key={c}>{c}</option>)}
          </select>}>
          <ul className="m-0 max-h-[640px] list-none space-y-1 overflow-auto p-0">
            {(rules.data ?? []).filter((r) => !category || r.category === category).map((r) => (
              <li key={r.rule_code} className="rounded-md border border-line p-2">
                <div className="flex items-start justify-between gap-2">
                  <div><div className="text-sm font-semibold">{r.name}</div><div className="font-mono text-[11px] text-muted">{r.rule_code} · {r.scope} · {r.dimension}</div></div>
                  <Button disabled={!ready} onClick={() => add(r)} aria-label={`Add ${r.rule_code}`}>Add</Button>
                </div>
                <div className="mt-1 text-xs text-muted">{r.description}</div>
              </li>
            ))}
          </ul>
        </Card>
        <div className="space-y-4">
          {plan.length === 0 && <Card><div className="text-sm text-muted">No rules selected yet. Add rules from the catalogue.</div></Card>}
          {plan.map((p, idx) => (
            <Card key={p.key} title={<>#{idx} {p.rule.name} <span className="font-mono text-xs text-muted">{p.rule.rule_code}</span></>}
              actions={<>
                <select aria-label="Severity" className={inputCls} value={p.severity} onChange={(e) => update(p.key, { severity: e.target.value })}>
                  {["info", "warning", "error", "critical"].map((s) => <option key={s}>{s}</option>)}
                </select>
                <Button variant="danger" onClick={() => setPlan((ps) => ps.filter((x) => x.key !== p.key))}>Remove</Button>
              </>}>
              <div className="mb-2 text-xs text-muted">{p.rule.explanation}</div>
              <RuleForm rule={p.rule} config={p.config} columns={columns} baselines={(baselines.data?.items ?? []).map((b) => ({ id: b.id, label: `${b.dataset_name} v${b.version}${b.is_active ? " (active)" : ""}` }))}
                onChange={(config) => update(p.key, { config })} />
            </Card>
          ))}
          <Card title="Scoring weights and execution">
            <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
              {Object.entries(weights).map(([k, v]) => (
                <label key={k} className="text-xs text-muted">{k}
                  <input type="number" min={0} step={0.05} className={`${inputCls} mt-1 w-full`} value={v}
                    onChange={(e) => setWeights((w) => ({ ...w, [k]: Number(e.target.value) }))} />
                </label>
              ))}
              <label className="text-xs text-muted">chunk size
                <input type="number" min={100} max={1_000_000} step={1000} className={`${inputCls} mt-1 w-full`} value={chunkSize} onChange={(e) => setChunkSize(Number(e.target.value))} />
              </label>
            </div>
            <div className="mt-2 text-xs text-muted">Weights are renormalised over the dimensions that the selected rules actually assess. The overall score is the weighted mean of dimension scores (0–100).</div>
          </Card>
        </div>
      </div>
    </>
  );
}

export function RuleForm({ rule, config, columns, baselines, onChange }: {
  rule: RuleMeta; config: Record<string, unknown>; columns: string[]; baselines: { id: string; label: string }[];
  onChange: (c: Record<string, unknown>) => void;
}) {
  const schema = rule.configuration_schema;
  const required = new Set(schema.required ?? []);
  const set = (k: string, v: unknown) => {
    const next = { ...config };
    if (v === undefined || v === "" || (Array.isArray(v) && v.length === 0 && !required.has(k))) delete next[k];
    else next[k] = v;
    onChange(next);
  };
  return (
    <div className="grid gap-3 md:grid-cols-2">
      {Object.entries(schema.properties ?? {}).map(([name, raw]) => {
        const { p } = resolveProp(raw, schema);
        const label = <span className="text-xs font-medium">{name}{required.has(name) && " *"}</span>;
        const value = config[name];
        let input: React.ReactNode;
        if (COLUMN_FIELDS.has(name)) {
          input = <select aria-label={name} className={inputCls} value={String(value ?? "")} onChange={(e) => set(name, e.target.value)}>
            <option value="">—</option>{columns.map((c) => <option key={c}>{c}</option>)}</select>;
        } else if (COLUMN_LIST_FIELDS.has(name)) {
          const sel = (value as string[] | undefined) ?? [];
          input = <select aria-label={name} multiple className={`${inputCls} h-28`} value={sel}
            onChange={(e) => set(name, Array.from(e.target.selectedOptions).map((o) => o.value))}>
            {columns.map((c) => <option key={c}>{c}</option>)}</select>;
        } else if (name === "baseline_id") {
          input = <select aria-label={name} className={inputCls} value={String(value ?? "")} onChange={(e) => set(name, e.target.value || undefined)}>
            <option value="">— (or paste baseline_schema)</option>{baselines.map((b) => <option key={b.id} value={b.id}>{b.label}</option>)}</select>;
        } else if (p.enum) {
          input = <select aria-label={name} className={inputCls} value={String(value ?? "")} onChange={(e) => set(name, e.target.value)}>
            {p.enum.map((o) => <option key={o}>{o}</option>)}</select>;
        } else if (p.type === "array" && p.items?.enum) {
          const sel = (value as string[] | undefined) ?? [];
          input = <select aria-label={name} multiple className={`${inputCls} h-24`} value={sel} onChange={(e) => set(name, Array.from(e.target.selectedOptions).map((o) => o.value))}>
            {p.items.enum.map((o) => <option key={o}>{o}</option>)}</select>;
        } else if (p.type === "array") {
          input = <input aria-label={name} className={inputCls} placeholder="comma-separated" value={((value as unknown[]) ?? []).join(", ")}
            onChange={(e) => set(name, e.target.value.split(",").map((x) => x.trim()).filter(Boolean))} />;
        } else if (p.type === "boolean") {
          input = <input aria-label={name} type="checkbox" checked={Boolean(value)} onChange={(e) => set(name, e.target.checked)} />;
        } else if (p.type === "number" || p.type === "integer") {
          input = <input aria-label={name} type="number" className={inputCls} value={value === undefined ? "" : String(value)}
            onChange={(e) => set(name, e.target.value === "" ? undefined : Number(e.target.value))} />;
        } else if (p.type === "object") {
          input = <textarea aria-label={name} className={`${inputCls} h-24 font-mono text-xs`} placeholder='{"columns": [{"name": "id"}]}'
            defaultValue={value ? JSON.stringify(value) : ""} onBlur={(e) => { try { set(name, e.target.value ? JSON.parse(e.target.value) : undefined); } catch { /* keep previous value */ } }} />;
        } else {
          input = <input aria-label={name} className={inputCls} value={String(value ?? "")} placeholder={p.format === "date" ? "YYYY-MM-DD" : ""} onChange={(e) => set(name, e.target.value)} />;
        }
        return <label key={name} className="flex flex-col gap-1">{label}{input}{p.description && <span className="text-[11px] text-muted">{p.description}</span>}</label>;
      })}
    </div>
  );
}

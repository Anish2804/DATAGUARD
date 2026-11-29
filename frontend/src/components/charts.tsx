/* Chart primitives (Recharts). Single-series blue, thin marks, recessive grid, tooltip on every
   chart, and a table view for accessibility. Colors come from CSS tokens (validated palette). */
import { useState, type ReactNode } from "react";
import {
  Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis, ReferenceLine,
} from "recharts";
import { fmtNum } from "./ui";

const axis = { stroke: "var(--text-secondary)", fontSize: 11, tickLine: false, axisLine: false } as const;
const tooltipStyle = {
  contentStyle: { background: "var(--surface-1)", border: "1px solid var(--border)", borderRadius: 6, fontSize: 12, color: "var(--text-primary)" },
  labelStyle: { color: "var(--text-secondary)" },
  itemStyle: { color: "var(--text-primary)" },
};

export interface Datum { label: string; value: number }

function Frame({ title, rows, valueLabel, children, height = 220 }: { title: string; rows: Datum[]; valueLabel: string; children: ReactNode; height?: number }) {
  const [table, setTable] = useState(false);
  return (
    <figure className="m-0">
      <figcaption className="mb-2 flex items-center justify-between">
        <span className="text-sm font-semibold">{title}</span>
        <button className="text-xs text-accent hover:underline" onClick={() => setTable((t) => !t)} aria-pressed={table}>
          {table ? "Chart view" : "Table view"}
        </button>
      </figcaption>
      {rows.length === 0 ? (
        <div className="flex items-center justify-center text-sm text-muted" style={{ height }}>No data yet</div>
      ) : table ? (
        <div className="overflow-auto" style={{ maxHeight: height }}>
          <table className="w-full text-sm">
            <thead><tr className="text-left text-xs text-muted"><th className="py-1">Label</th><th className="py-1 text-right">{valueLabel}</th></tr></thead>
            <tbody>{rows.map((r) => <tr key={r.label} className="border-t border-line"><td className="py-1">{r.label}</td><td className="tabular py-1 text-right">{fmtNum(r.value)}</td></tr>)}</tbody>
          </table>
        </div>
      ) : (
        <div style={{ height }}>{children}</div>
      )}
    </figure>
  );
}

export function BarViz({ title, data, valueLabel, height, horizontal = false, target }: { title: string; data: Datum[]; valueLabel: string; height?: number; horizontal?: boolean; target?: { value: number; label: string } }) {
  return (
    <Frame title={title} rows={data} valueLabel={valueLabel} height={height}>
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} layout={horizontal ? "vertical" : "horizontal"} margin={{ top: 8, right: 16, bottom: 0, left: horizontal ? 8 : 0 }} barCategoryGap={2}>
          <CartesianGrid stroke="var(--grid)" vertical={horizontal} horizontal={!horizontal} />
          {horizontal ? (
            <>
              <XAxis type="number" {...axis} tickFormatter={(v) => fmtNum(v, 1)} />
              <YAxis type="category" dataKey="label" {...axis} width={150} />
            </>
          ) : (
            <>
              <XAxis dataKey="label" {...axis} interval="preserveStartEnd" />
              <YAxis {...axis} width={56} tickFormatter={(v) => fmtNum(v, 1)} />
            </>
          )}
          <Tooltip {...tooltipStyle} cursor={{ fill: "var(--surface-2)" }} formatter={(v) => [fmtNum(Number(v)), valueLabel]} />
          {target && (horizontal
            ? <ReferenceLine x={target.value} stroke="var(--text-secondary)" strokeDasharray="4 3" label={{ value: target.label, fill: "var(--text-secondary)", fontSize: 11, position: "top" }} />
            : <ReferenceLine y={target.value} stroke="var(--text-secondary)" strokeDasharray="4 3" label={{ value: target.label, fill: "var(--text-secondary)", fontSize: 11, position: "insideTopRight" }} />)}
          <Bar dataKey="value" fill="var(--series-1)" radius={horizontal ? [0, 4, 4, 0] : [4, 4, 0, 0]} maxBarSize={36} isAnimationActive={false} />
        </BarChart>
      </ResponsiveContainer>
    </Frame>
  );
}

export function LineViz({ title, data, valueLabel, height, domain }: { title: string; data: Datum[]; valueLabel: string; height?: number; domain?: [number, number] }) {
  return (
    <Frame title={title} rows={data} valueLabel={valueLabel} height={height}>
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
          <CartesianGrid stroke="var(--grid)" vertical={false} />
          <XAxis dataKey="label" {...axis} interval="preserveStartEnd" />
          <YAxis {...axis} width={56} domain={domain ?? ["auto", "auto"]} tickFormatter={(v) => fmtNum(v, 1)} />
          <Tooltip {...tooltipStyle} cursor={{ stroke: "var(--text-secondary)", strokeDasharray: "3 3" }} formatter={(v) => [fmtNum(Number(v)), valueLabel]} />
          <Line type="monotone" dataKey="value" stroke="var(--series-1)" strokeWidth={2} dot={data.length < 30 ? { r: 4, strokeWidth: 2, stroke: "var(--surface-1)", fill: "var(--series-1)" } : false} activeDot={{ r: 5 }} isAnimationActive={false} />
        </LineChart>
      </ResponsiveContainer>
    </Frame>
  );
}

/** Horizontal meter for a 0-100 score with its value as text (not color alone). */
export function ScoreMeter({ label, score, weight, note }: { label: string; score: number | null; weight?: number; note?: string }) {
  return (
    <div>
      <div className="flex items-baseline justify-between text-sm">
        <span className="font-medium">{label}</span>
        <span className="tabular font-semibold">{score === null ? "not assessed" : score.toFixed(2)}</span>
      </div>
      <div className="mt-1 h-2 overflow-hidden rounded-full bg-surface-2">
        {score !== null && <div className="h-full rounded-full" style={{ width: `${score}%`, background: "var(--series-1)" }} />}
      </div>
      <div className="mt-1 text-xs text-muted">
        {weight !== undefined && <>effective weight {(weight * 100).toFixed(1)}%</>}{note && <> · {note}</>}
      </div>
    </div>
  );
}

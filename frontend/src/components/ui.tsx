/* Shared UI building blocks. */
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError } from "../api/client";

export const fmtInt = (n: number | null | undefined) => (n === null || n === undefined ? "—" : n.toLocaleString("en-US"));
export const fmtNum = (n: number | null | undefined, digits = 2) =>
  n === null || n === undefined || Number.isNaN(n) ? "—" : n.toLocaleString("en-US", { maximumFractionDigits: digits });
export const fmtPct = (n: number | null | undefined, digits = 2) => (n === null || n === undefined ? "—" : `${n.toFixed(digits)}%`);
export const fmtBytes = (b: number | null | undefined) => {
  if (b === null || b === undefined) return "—";
  const u = ["B", "KB", "MB", "GB"];
  let i = 0;
  let v = b;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${v.toFixed(i ? 1 : 0)} ${u[i]}`;
};
export const fmtDate = (s: string | null | undefined) => (s ? new Date(s).toLocaleString() : "—");
export const fmtMs = (ms: number | null | undefined) =>
  ms === null || ms === undefined ? "—" : ms < 1000 ? `${ms.toFixed(0)} ms` : `${(ms / 1000).toFixed(2)} s`;

/** Fetch hook: re-runs when `deps` change; exposes reload and error state. */
export function useApi<T>(fn: () => Promise<T>, deps: unknown[], pollMs?: (data: T | undefined) => number | null) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<ApiError | Error | null>(null);
  const [loading, setLoading] = useState(true);
  const fnRef = useRef(fn);
  fnRef.current = fn;
  const load = useCallback(async () => {
    try {
      const d = await fnRef.current();
      setData(d);
      setError(null);
      return d;
    } catch (e) {
      setError(e as Error);
      return undefined;
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let active = true;
    const tick = async () => {
      const d = await load();
      const next = pollMs?.(d);
      if (active && next) timer = setTimeout(tick, next);
    };
    setLoading(true);
    tick();
    return () => { active = false; if (timer) clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return { data, error, loading, reload: load };
}

export function Card({ title, actions, children, className = "" }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`rounded-lg border border-line bg-surface-1 ${className}`}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
          <h2 className="text-sm font-semibold">{title}</h2>
          <div className="flex items-center gap-2">{actions}</div>
        </header>
      )}
      <div className="p-4">{children}</div>
    </section>
  );
}

export function Stat({ label, value, hint, tone }: { label: string; value: ReactNode; hint?: ReactNode; tone?: "good" | "bad" }) {
  const color = tone === "good" ? "text-good" : tone === "bad" ? "text-bad" : "text-ink";
  return (
    <div className="rounded-lg border border-line bg-surface-1 px-4 py-3">
      <div className="text-xs font-medium uppercase tracking-wide text-muted">{label}</div>
      <div className={`tabular mt-1 text-2xl font-semibold ${color}`}>{value}</div>
      {hint && <div className="mt-1 text-xs text-muted">{hint}</div>}
    </div>
  );
}

const STATUS: Record<string, { color: string; icon: string }> = {
  COMPLETED: { color: "var(--good)", icon: "✓" }, READY: { color: "var(--good)", icon: "✓" },
  RUNNING: { color: "var(--series-1)", icon: "◔" }, VALIDATING: { color: "var(--series-1)", icon: "◔" },
  PROFILING: { color: "var(--series-1)", icon: "◔" }, PENDING: { color: "var(--text-secondary)", icon: "○" },
  UPLOADED: { color: "var(--text-secondary)", icon: "○" }, CANCEL_REQUESTED: { color: "var(--warning)", icon: "!" },
  CANCELLED: { color: "var(--warning)", icon: "■" }, FAILED: { color: "var(--critical)", icon: "✕" },
  DELETED: { color: "var(--text-secondary)", icon: "–" },
};
/** Status always shows icon + text; color never carries meaning alone. */
export function StatusBadge({ status }: { status: string }) {
  const s = STATUS[status] ?? { color: "var(--text-secondary)", icon: "•" };
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-line px-2 py-0.5 text-xs font-medium">
      <span aria-hidden style={{ color: s.color }}>{s.icon}</span>
      {status}
    </span>
  );
}

const SEV: Record<string, string> = { info: "var(--text-secondary)", warning: "var(--warning)", error: "var(--serious)", critical: "var(--critical)" };
export function SeverityBadge({ severity }: { severity: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-xs">
      <span aria-hidden className="inline-block h-2 w-2 rounded-full" style={{ background: SEV[severity] ?? "var(--text-secondary)" }} />
      {severity}
    </span>
  );
}

export function ErrorBox({ error }: { error: Error | null }) {
  if (!error) return null;
  const code = error instanceof ApiError ? `${error.code} (${error.status})` : "error";
  return (
    <div role="alert" className="rounded-md border px-3 py-2 text-sm" style={{ borderColor: "var(--critical)" }}>
      <span className="font-semibold text-bad">✕ {code}: </span>
      {error.message}
    </div>
  );
}

export const Loading = () => <div className="py-8 text-center text-muted">Loading…</div>;
export const Empty = ({ children }: { children: ReactNode }) => <div className="py-8 text-center text-muted">{children}</div>;

export function Button({ children, variant = "secondary", ...rest }: React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "danger" }) {
  const styles = {
    primary: "bg-accent text-white border-transparent hover:opacity-90",
    secondary: "bg-surface-1 text-ink border-line hover:bg-surface-2",
    danger: "bg-surface-1 text-bad border-line hover:bg-surface-2",
  }[variant];
  return (
    <button {...rest} className={`inline-flex items-center gap-1 rounded-md border px-3 py-1.5 text-sm font-medium disabled:cursor-not-allowed disabled:opacity-50 ${styles} ${rest.className ?? ""}`}>
      {children}
    </button>
  );
}

export const inputCls = "rounded-md border border-line bg-surface-1 px-2.5 py-1.5 text-sm text-ink focus:outline-2 focus:outline-accent";

export function Pagination({ page, pageSize, total, onPage }: { page: number; pageSize: number; total: number; onPage: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  return (
    <div className="flex items-center justify-between pt-3 text-sm text-muted">
      <span className="tabular">{fmtInt(total)} total · page {page} of {pages}</span>
      <div className="flex gap-2">
        <Button disabled={page <= 1} onClick={() => onPage(page - 1)}>← Prev</Button>
        <Button disabled={page >= pages} onClick={() => onPage(page + 1)}>Next →</Button>
      </div>
    </div>
  );
}

export function Table({ head, children }: { head: ReactNode[]; children: ReactNode }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-sm">
        <thead>
          <tr className="border-b border-line text-left text-xs uppercase tracking-wide text-muted">
            {head.map((h, i) => <th key={i} className="whitespace-nowrap px-2 py-2 font-medium">{h}</th>)}
          </tr>
        </thead>
        <tbody className="[&>tr]:border-b [&>tr]:border-line [&>tr:hover]:bg-surface-2 [&_td]:px-2 [&_td]:py-1.5">{children}</tbody>
      </table>
    </div>
  );
}

export function ProgressBar({ value }: { value: number }) {
  return (
    <div className="h-2 w-full overflow-hidden rounded-full bg-surface-2" role="progressbar" aria-valuenow={value} aria-valuemin={0} aria-valuemax={100}>
      <div className="h-full rounded-full" style={{ width: `${Math.min(100, value)}%`, background: "var(--series-1)" }} />
    </div>
  );
}

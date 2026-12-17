import { lazy, Suspense } from "react";
import { NavLink, Route, Routes } from "react-router-dom";
const Overview = lazy(() => import("./pages/Overview"));
const DatasetLibrary = lazy(() => import("./pages/DatasetLibrary"));
const DatasetExplorer = lazy(() => import("./pages/DatasetExplorer"));
const ProfilingDashboard = lazy(() => import("./pages/ProfilingDashboard"));
const ValidationStudio = lazy(() => import("./pages/ValidationStudio"));
const QualityReport = lazy(() => import("./pages/QualityReport"));
const IssueExplorer = lazy(() => import("./pages/IssueExplorer"));
const SchemaMonitor = lazy(() => import("./pages/SchemaMonitor"));
const PerformanceCenter = lazy(() => import("./pages/PerformanceCenter"));
import { api } from "./api/client";
import { Empty, Loading, useApi } from "./components/ui";

const NAV = [
  { to: "/", label: "Overview", end: true },
  { to: "/datasets", label: "Dataset Library" },
  { to: "/validate", label: "Validation Studio" },
  { to: "/jobs", label: "Validation Jobs" },
  { to: "/schema", label: "Schema Monitor" },
  { to: "/performance", label: "Performance Center" },
];

export default function App() {
  const health = useApi(api.health, []);
  return (
    <div className="flex min-h-screen">
      <aside className="hidden w-56 shrink-0 border-r border-line bg-surface-1 md:block">
        <div className="px-4 py-4">
          <div className="text-base font-bold tracking-tight">DATAGUARD</div>
          <div className="text-xs text-muted">Data Quality Platform</div>
        </div>
        <nav className="flex flex-col gap-0.5 px-2">
          {NAV.map((n) => (
            <NavLink key={n.to} to={n.to} end={n.end}
              className={({ isActive }) => `rounded-md px-3 py-2 text-sm ${isActive ? "bg-surface-2 font-semibold text-ink" : "text-muted hover:bg-surface-2 hover:text-ink"}`}>
              {n.label}
            </NavLink>
          ))}
        </nav>
      </aside>
      <div className="min-w-0 flex-1">
        <nav className="flex gap-3 overflow-x-auto border-b border-line bg-surface-1 px-4 py-2 md:hidden">
          {NAV.map((n) => <NavLink key={n.to} to={n.to} end={n.end} className="whitespace-nowrap text-sm text-muted">{n.label}</NavLink>)}
        </nav>
        {health.data?.public_demo && (
          <div role="note" className="border-b border-line bg-surface-2 px-4 py-2 text-sm">
            <b>Public demo.</b> Anything you upload is visible only in this browser and is deleted within about a day. Files up to 4 MB.
            Please do not upload real personal data.{" "}
            <a className="text-accent hover:underline" href="https://github.com/Anish2804/DATAGUARD" target="_blank" rel="noreferrer">Source code on GitHub</a>
          </div>
        )}
        <main className="mx-auto max-w-7xl px-4 py-6 md:px-6">
          <Suspense fallback={<Loading />}>
          <Routes>
            <Route path="/" element={<Overview />} />
            <Route path="/datasets" element={<DatasetLibrary />} />
            <Route path="/datasets/:id" element={<DatasetExplorer />} />
            <Route path="/datasets/:id/profile" element={<ProfilingDashboard />} />
            <Route path="/validate" element={<ValidationStudio />} />
            <Route path="/jobs" element={<QualityReport />} />
            <Route path="/jobs/:id" element={<QualityReport />} />
            <Route path="/jobs/:id/issues" element={<IssueExplorer />} />
            <Route path="/schema" element={<SchemaMonitor />} />
            <Route path="/performance" element={<PerformanceCenter />} />
            <Route path="*" element={<Empty>Page not found.</Empty>} />
          </Routes>
          </Suspense>
        </main>
      </div>
    </div>
  );
}

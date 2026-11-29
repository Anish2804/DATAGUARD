import { useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import { Button, Card, Empty, ErrorBox, Loading, Pagination, SeverityBadge, Table, fmtInt, inputCls, useApi } from "../components/ui";
import { PageHeader } from "../components/PageHeader";

export default function IssueExplorer() {
  const { id = "" } = useParams();
  const [params] = useSearchParams();
  const [rule, setRule] = useState(params.get("rule_code") ?? "");
  const [column, setColumn] = useState("");
  const [severity, setSeverity] = useState("");
  const [search, setSearch] = useState("");
  const [debounced, setDebounced] = useState("");
  const [page, setPage] = useState(1);
  useEffect(() => { const t = setTimeout(() => setDebounced(search), 300); return () => clearTimeout(t); }, [search]);
  const rules = useApi(() => api.jobRules(id), [id]);
  const issues = useApi(() => api.issues(id, { rule_code: rule, column, severity, search: debounced, page, page_size: 50 }), [id, rule, column, severity, debounced, page]);
  const ruleCodes = [...new Set((rules.data ?? []).map((r) => r.rule_code))];
  const columns = [...new Set((rules.data ?? []).map((r) => r.result_summary?.column).filter(Boolean) as string[])];
  const truncated = (rules.data ?? []).filter((r) => r.result_summary?.issues_truncated);
  const reset = () => setPage(1);

  return (
    <>
      <PageHeader title="Issue explorer" subtitle={<>Job <Link className="font-mono text-accent hover:underline" to={`/jobs/${id}`}>{id.slice(0, 8)}</Link> · row references are 0-based record positions in file order</>}
        actions={<>
          <a href={api.exportUrl(id, "issues", "csv")}><Button>All issues CSV</Button></a>
          <a href={api.exportUrl(id, "issues", "json")}><Button>All issues JSON</Button></a>
          <a href={api.exportUrl(id, "invalid_records", "csv")}><Button>Invalid records CSV</Button></a>
        </>} />
      {truncated.length > 0 && (
        <div className="mb-3 rounded-md border border-line bg-surface-1 px-3 py-2 text-sm">
          <b>Note:</b> the browser view stores at most 5,000 issues per rule ({truncated.map((r) => r.rule_code).join(", ")} exceeded it). Counts are exact; the CSV/JSON exports contain every issue.
        </div>
      )}
      <Card>
        <div className="mb-3 flex flex-wrap gap-2">
          <select aria-label="Filter rule" className={inputCls} value={rule} onChange={(e) => { setRule(e.target.value); reset(); }}>
            <option value="">All rules</option>{ruleCodes.map((r) => <option key={r}>{r}</option>)}
          </select>
          <select aria-label="Filter column" className={inputCls} value={column} onChange={(e) => { setColumn(e.target.value); reset(); }}>
            <option value="">All columns</option>{columns.map((c) => <option key={c}>{c}</option>)}
          </select>
          <select aria-label="Filter severity" className={inputCls} value={severity} onChange={(e) => { setSeverity(e.target.value); reset(); }}>
            <option value="">All severities</option>{["critical", "error", "warning", "info"].map((s) => <option key={s}>{s}</option>)}
          </select>
          <input aria-label="Search messages" className={`${inputCls} w-72`} placeholder="Search error messages and values" value={search} onChange={(e) => { setSearch(e.target.value); reset(); }} />
        </div>
        <ErrorBox error={issues.error} />
        {issues.loading && !issues.data ? <Loading /> : !issues.data?.items.length ? <Empty>No issues match these filters.</Empty> : (
          <>
            <Table head={["Row", "Rule", "Column", "Severity", "Value", "Message"]}>
              {issues.data.items.map((i) => (
                <tr key={i.id}>
                  <td className="tabular">{i.row_reference ?? <span className="text-muted">dataset</span>}</td>
                  <td className="font-mono text-xs">{i.rule_code}</td><td>{i.column_name ?? "—"}</td>
                  <td><SeverityBadge severity={i.severity} /></td>
                  <td className="max-w-48 truncate font-mono text-xs" title={i.value ?? ""}>{i.value ?? <span className="text-muted italic">null</span>}</td>
                  <td className="text-sm">{i.error_message}</td>
                </tr>
              ))}
            </Table>
            <Pagination page={page} pageSize={50} total={issues.data.total} onPage={setPage} />
          </>
        )}
      </Card>
      <div className="mt-2 text-xs text-muted">{fmtInt(issues.data?.total)} stored issues match.</div>
    </>
  );
}

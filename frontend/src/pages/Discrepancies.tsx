import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { ErrorBox, StatusBadge } from "../components/ui";
import { formatDateTime, formatMoney, humanize } from "../format";
import { useAsync } from "../useAsync";

const STATUSES = ["open", "investigating", "resolved", "written_off"];
const TYPES = [
  "missing_in_merchant",
  "missing_in_provider",
  "amount_mismatch",
  "status_mismatch",
  "missing_refund",
  "ambiguous_match",
  "fee_mismatch",
  "unexplained_settlement_deduction",
  "unexplained_settlement_excess",
  "missing_settlement_report",
  "settlement_missing_from_bank",
  "bank_amount_mismatch",
  "unexplained_bank_credit",
  "ambiguous_bank_match",
];
const PAGE = 25;

export default function Discrepancies() {
  // Filters live in the URL, so a filtered view can be bookmarked or shared.
  const [params, setParams] = useSearchParams();
  const status = params.get("status") ?? "";
  const type = params.get("type") ?? "";
  const offset = Number(params.get("offset") ?? 0);

  const query = new URLSearchParams({ limit: String(PAGE), offset: String(offset) });
  if (status) query.set("status", status);
  if (type) query.set("type", type);
  const { data, error, loading } = useAsync(() => api.discrepancies(query), [status, type, offset]);

  function setFilter(key: string, value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    next.delete("offset");
    setParams(next);
  }

  return (
    <>
      <div className="page-head">
        <h1>Discrepancies</h1>
      </div>
      <div className="filters">
        <label>
          Status{" "}
          <select value={status} onChange={(e) => setFilter("status", e.target.value)}>
            <option value="">All</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {humanize(s)}
              </option>
            ))}
          </select>
        </label>
        <label>
          Type{" "}
          <select value={type} onChange={(e) => setFilter("type", e.target.value)}>
            <option value="">All</option>
            {TYPES.map((t) => (
              <option key={t} value={t}>
                {humanize(t)}
              </option>
            ))}
          </select>
        </label>
        {data && <span className="muted">{data.total} found</span>}
      </div>
      <ErrorBox error={error} />
      <section className="card">
        <table>
          <thead>
            <tr>
              <th>#</th>
              <th>Type</th>
              <th>Status</th>
              <th className="num">Amount</th>
              <th>Summary</th>
              <th>Detected</th>
            </tr>
          </thead>
          <tbody>
            {data?.items.map((d) => (
              <tr key={d.id}>
                <td>
                  <Link to={`/discrepancies/${d.id}`}>{d.id}</Link>
                </td>
                <td>{humanize(d.type)}</td>
                <td>
                  <StatusBadge status={d.status} />
                  {!d.active && <span className="muted small"> (not in latest run)</span>}
                </td>
                <td className="num">{formatMoney(d.amount_minor, d.currency)}</td>
                <td className="summary">
                  <Link to={`/discrepancies/${d.id}`}>{d.summary}</Link>
                </td>
                <td className="nowrap">{formatDateTime(d.created_at)}</td>
              </tr>
            ))}
            {data?.items.length === 0 && (
              <tr>
                <td colSpan={6} className="muted">
                  {loading ? "Loading…" : "No discrepancies match these filters."}
                </td>
              </tr>
            )}
          </tbody>
        </table>
        {data && data.total > PAGE && (
          <div className="pager">
            <button disabled={offset === 0} onClick={() => setFilter("offset", String(Math.max(0, offset - PAGE)))}>
              Previous
            </button>
            <span className="muted">
              {offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total}
            </span>
            <button
              disabled={offset + PAGE >= data.total}
              onClick={() => {
                const next = new URLSearchParams(params);
                next.set("offset", String(offset + PAGE));
                setParams(next);
              }}
            >
              Next
            </button>
          </div>
        )}
      </section>
    </>
  );
}

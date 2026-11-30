import { useState } from "react";
import { Link } from "react-router-dom";
import { api, type Run } from "../api";
import { ErrorBox, Meter, StatTile, StatusBadge } from "../components/ui";
import { formatDateTime, formatDuration, formatMoney, humanize } from "../format";
import { useAsync } from "../useAsync";

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

export default function Dashboard() {
  const summary = useAsync(api.dashboard, []);
  const batches = useAsync(() => api.settlements().catch(() => []), []);
  const [run, setRun] = useState<Run | null>(null);
  const [runError, setRunError] = useState<unknown>(null);

  async function startRun() {
    setRunError(null);
    try {
      // The API answers immediately (202); poll until the worker finishes.
      let current = await api.startRun("dashboard");
      setRun(current);
      while (current.status === "queued" || current.status === "running") {
        await sleep(1000);
        current = await api.run(current.id);
        setRun(current);
      }
      await Promise.all([summary.reload(), batches.reload()]);
    } catch (err) {
      setRunError(err);
    }
  }

  const d = summary.data;
  const busy = run?.status === "queued" || run?.status === "running";
  const cur = d?.currency ?? "NGN";

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Dashboard</h1>
          <p className="muted">
            {d?.latest_run_id
              ? `Latest reconciliation: run #${d.latest_run_id}, ${formatDateTime(d.latest_run_finished_at)}`
              : "No reconciliation has run yet. Upload data, then run one."}
          </p>
        </div>
        <div className="run-box">
          <button onClick={startRun} disabled={busy}>
            {busy ? "Reconciling…" : "Run reconciliation"}
          </button>
          {run && (
            <span className="muted">
              Run #{run.id} <StatusBadge status={run.status} />
            </span>
          )}
        </div>
      </div>
      <ErrorBox error={summary.error ?? runError} />

      {d && (
        <>
          <section className="tiles" aria-label="Key figures">
            <StatTile
              label="Total transaction value"
              value={formatMoney(d.total_transaction_value_minor, cur)}
              sub={`${d.successful_payments.toLocaleString()} successful payments`}
            />
            <StatTile
              label="Settlements expected vs received"
              value={formatMoney(d.settlements.received_minor, cur)}
              sub={`of ${formatMoney(d.settlements.expected_net_minor, cur)} expected`}
            />
            <StatTile
              label="Outstanding settlements"
              value={formatMoney(d.settlements.outstanding_minor, cur)}
              sub={`${d.settlements.batches} batches`}
            />
            <StatTile
              label="Unmatched transactions"
              value={d.unmatched_transactions.count}
              sub={formatMoney(d.unmatched_transactions.amount_minor, cur)}
            />
            <StatTile
              label="Outstanding refunds"
              value={d.outstanding_refunds.count}
              sub={formatMoney(d.outstanding_refunds.amount_minor, cur)}
            />
            <StatTile
              label="Fees & deductions"
              value={formatMoney(d.fees_and_deductions.charged_fees_minor, cur)}
              sub={`rules expect ${formatMoney(d.fees_and_deductions.expected_fees_minor, cur)}; unexplained deductions ${formatMoney(d.fees_and_deductions.unexplained_deductions_minor, cur)}`}
            />
            <StatTile
              label="Requiring investigation"
              value={formatMoney(d.requiring_investigation.amount_minor, cur)}
              sub={`${d.requiring_investigation.count} open or investigating`}
            />
            <StatTile
              label="Average time to resolve"
              value={formatDuration(d.avg_time_to_resolve_seconds)}
              sub={`${d.resolved_count} resolved or written off`}
            />
          </section>

          <section className="card">
            <h2>Settlement batches</h2>
            <table>
              <thead>
                <tr>
                  <th>Batch</th>
                  <th>State</th>
                  <th className="num">Expected net</th>
                  <th className="num">Reported</th>
                  <th className="num">Received</th>
                  <th className="num">Outstanding</th>
                  <th>Received of expected</th>
                </tr>
              </thead>
              <tbody>
                {(batches.data ?? []).map((b) => (
                  <tr key={b.settlement_ref}>
                    <td className="mono">{b.settlement_ref}</td>
                    <td>
                      <StatusBadge status={b.state} />
                    </td>
                    <td className="num">{formatMoney(b.expected_net_minor, b.currency)}</td>
                    <td className="num">{formatMoney(b.reported_net_minor, b.currency)}</td>
                    <td className="num">{formatMoney(b.received_minor, b.currency)}</td>
                    <td className="num">{formatMoney(b.outstanding_minor, b.currency)}</td>
                    <td className="meter-cell">
                      <Meter
                        part={b.received_minor ?? 0}
                        whole={b.expected_net_minor}
                        label={`${b.settlement_ref} received`}
                      />
                    </td>
                  </tr>
                ))}
                {batches.data?.length === 0 && (
                  <tr>
                    <td colSpan={7} className="muted">
                      No settlement batches yet.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </section>

          <section className="card">
            <h2>Requiring investigation, by type</h2>
            <table>
              <thead>
                <tr>
                  <th>Type</th>
                  <th className="num">Count</th>
                  <th className="num">Amount at stake</th>
                </tr>
              </thead>
              <tbody>
                {d.requiring_investigation_by_type.map((t) => (
                  <tr key={t.type}>
                    <td>
                      <Link to={`/discrepancies?type=${t.type}`}>{humanize(t.type)}</Link>
                    </td>
                    <td className="num">{t.count}</td>
                    <td className="num">{formatMoney(t.amount_minor, cur)}</td>
                  </tr>
                ))}
                {d.requiring_investigation_by_type.length === 0 && (
                  <tr>
                    <td colSpan={3} className="muted">
                      Nothing open. 🎉
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </section>
        </>
      )}
    </>
  );
}

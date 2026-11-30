import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, type DiscrepancyDetail as Detail } from "../api";
import Assistant from "../components/Assistant";
import { ErrorBox, StatusBadge } from "../components/ui";
import { formatDateTime, formatMoney, humanize } from "../format";
import { useAsync } from "../useAsync";

const NEXT: Record<string, string[]> = {
  open: ["investigating", "resolved", "written_off"],
  investigating: ["open", "resolved", "written_off"],
  resolved: ["open"],
  written_off: ["open"],
};

// Fields shown per related record; everything else is in the raw row.
const RECORD_FIELDS = ["reference", "kind", "status", "amount_minor", "fee_minor", "net_minor", "occurred_at", "settlement_ref", "description"];

function loadActor(): string {
  try {
    return localStorage.getItem("actor") ?? "";
  } catch {
    return "";
  }
}

export default function DiscrepancyDetail() {
  const id = Number(useParams().id);
  const { data, error, setData } = useAsync(() => api.discrepancy(id), [id]);

  return (
    <>
      <p>
        <Link to="/discrepancies">← All discrepancies</Link>
      </p>
      <ErrorBox error={error} />
      {data && <DetailView d={data} onChange={setData} />}
    </>
  );
}

function DetailView({ d, onChange }: { d: Detail; onChange: (d: Detail) => void }) {
  const [actor, setActor] = useState(loadActor);
  const [note, setNote] = useState("");
  const [actionError, setActionError] = useState<unknown>(null);

  async function act(promise: Promise<Detail>) {
    setActionError(null);
    try {
      onChange(await promise);
      setNote("");
      try {
        localStorage.setItem("actor", actor);
      } catch {
        /* storage unavailable: the name just isn't remembered */
      }
    } catch (err) {
      setActionError(err);
    }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>
            #{d.id} {humanize(d.type)}
          </h1>
          <p className="muted mono small">{d.fingerprint}</p>
        </div>
        <StatusBadge status={d.status} />
      </div>

      <section className="card">
        <p className="lead">{d.summary}</p>
        <dl className="facts">
          <dt>Amount at stake</dt>
          <dd>{formatMoney(d.amount_minor, d.currency)}</dd>
          <dt>First detected</dt>
          <dd>{formatDateTime(d.created_at)}</dd>
          <dt>In latest run</dt>
          <dd>{d.active ? "Yes" : "No"}</dd>
          {d.resolution_note && (
            <>
              <dt>Resolution</dt>
              <dd>
                {d.resolution_note} <span className="muted">({d.resolved_by})</span>
              </dd>
            </>
          )}
        </dl>
      </section>

      <section className="card">
        <h2>Related records</h2>
        <table>
          <thead>
            <tr>
              <th>Source</th>
              <th>External ID</th>
              {RECORD_FIELDS.map((f) => (
                <th key={f}>{humanize(f.replace(/_minor$/, ""))}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {d.related_records.map((r) => (
              <tr key={`${r.source}-${r.id}`}>
                <td>{humanize(r.source)}</td>
                <td className="mono">{r.external_id}</td>
                {RECORD_FIELDS.map((f) => (
                  <td key={f} className={f.endsWith("_minor") ? "num" : undefined}>
                    {r[f] === undefined || r[f] === null
                      ? ""
                      : f.endsWith("_minor")
                        ? formatMoney(r[f] as number, String(r.currency ?? d.currency))
                        : f === "occurred_at"
                          ? formatDateTime(String(r[f]))
                          : String(r[f])}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
        <details>
          <summary>Original rows and engine facts</summary>
          <pre>{JSON.stringify({ facts: d.details, raw: d.related_records.map((r) => r.raw) }, null, 2)}</pre>
        </details>
      </section>

      {d.settlement_batch && (
        <section className="card">
          <h2>Settlement batch</h2>
          <dl className="facts">
            {["settlement_ref", "state", "expected_net_minor", "reported_net_minor", "received_minor", "outstanding_minor"].map(
              (k) => (
                <div key={k} className="fact-row">
                  <dt>{humanize(k.replace(/_minor$/, ""))}</dt>
                  <dd>
                    {k.endsWith("_minor")
                      ? formatMoney(d.settlement_batch![k] as number | null, d.currency)
                      : String(d.settlement_batch![k])}
                  </dd>
                </div>
              ),
            )}
          </dl>
        </section>
      )}

      <Assistant discrepancyId={d.id} />

      <section className="card">
        <h2>Work on it</h2>
        <div className="form-row">
          <label>
            Your name <input value={actor} onChange={(e) => setActor(e.target.value)} placeholder="e.g. Ada" />
          </label>
        </div>
        <label className="block">
          Note
          <textarea
            rows={3}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="What did you find? Required to resolve or write off."
          />
        </label>
        <div className="actions">
          {NEXT[d.status].map((s) => (
            <button
              key={s}
              disabled={!actor.trim()}
              onClick={() => act(api.transition(d.id, { to_status: s, actor, note: note || undefined }))}
            >
              Mark {humanize(s).toLowerCase()}
            </button>
          ))}
          <button
            className="secondary"
            disabled={!actor.trim() || !note.trim()}
            onClick={() => act(api.addNote(d.id, { actor, note }))}
          >
            Add note
          </button>
        </div>
        <ErrorBox error={actionError} />
      </section>

      <section className="card">
        <h2>History</h2>
        <ol className="timeline">
          {d.events.map((e) => (
            <li key={e.id}>
              <span className="muted nowrap">{formatDateTime(e.created_at)}</span> <strong>{e.actor}</strong>{" "}
              {e.action === "status_changed" || e.action === "auto_resolved" || e.action === "reopened"
                ? `moved it ${e.from_status ? `from ${humanize(e.from_status).toLowerCase()} ` : ""}to ${humanize(e.to_status ?? "").toLowerCase()}`
                : humanize(e.action).toLowerCase()}
              {e.run_id ? ` (run #${e.run_id})` : ""}
              {e.note && <div className="note">{e.note}</div>}
            </li>
          ))}
        </ol>
      </section>
    </>
  );
}

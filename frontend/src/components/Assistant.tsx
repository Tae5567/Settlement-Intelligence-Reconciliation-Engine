import { useState } from "react";
import { api, type InvestigationReport } from "../api";
import { ErrorBox } from "./ui";

/** Read-only helper: explains a discrepancy. It never changes status or records. */
export default function Assistant({ discrepancyId }: { discrepancyId: number }) {
  const [question, setQuestion] = useState("");
  const [report, setReport] = useState<InvestigationReport | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function ask() {
    setBusy(true);
    setError(null);
    try {
      setReport(await api.investigate(discrepancyId, question));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <h2>Investigation assistant</h2>
      <div className="form-row">
        <input
          className="grow"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="Optional question, e.g. What should I check first?"
        />
        <button onClick={ask} disabled={busy}>
          {busy ? "Thinking…" : "Explain this discrepancy"}
        </button>
      </div>
      <ErrorBox error={error} />
      {report && (
        <div className="assistant">
          {report.refused && <div className="notice">{report.refusal_reason}</div>}
          {report.warnings.map((w) => (
            <div key={w} className="notice">
              {w}
            </div>
          ))}
          {report.explanations.length > 0 && (
            <>
              <h3>Plausible explanations</h3>
              <ol>
                {report.explanations.map((e) => (
                  <li key={e.text}>
                    {e.text} <span className="muted mono small">{e.cited_record_ids.map((c) => `[${c}]`).join(" ")}</span>
                  </li>
                ))}
              </ol>
            </>
          )}
          <h3>Recommended next step</h3>
          <p>{report.recommended_next_step}</p>
          <details>
            <summary>Draft investigation report</summary>
            <pre>{report.report_markdown}</pre>
          </details>
          <p className="muted small">
            {report.disclaimer} Provider: {report.provider}. Tools used: {report.tool_calls.join(", ")}.
          </p>
        </div>
      )}
    </section>
  );
}

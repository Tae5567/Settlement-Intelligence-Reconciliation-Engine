import { useState, type FormEvent } from "react";
import { api, type ImportBatch } from "../api";
import { ErrorBox } from "../components/ui";
import { formatDateTime, humanize } from "../format";
import { useAsync } from "../useAsync";

const SOURCES = [
  { value: "provider", hint: "external_id, reference, kind, status, amount, fee, currency, occurred_at, settlement_ref" },
  { value: "merchant", hint: "external_id, reference, kind, status, amount, currency, occurred_at" },
  { value: "settlement", hint: "external_id, occurred_at, currency, gross_amount, fees, refunds, net_amount, status" },
  { value: "bank", hint: "external_id, occurred_at, currency, amount, description" },
];

export default function Upload() {
  const [source, setSource] = useState("provider");
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<ImportBatch | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const history = useAsync(api.imports, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!file) return;
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      setResult(await api.upload(source, file));
      void history.reload();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <div className="page-head">
        <h1>Upload CSV</h1>
      </div>
      <section className="card">
        <form onSubmit={submit} className="upload-form">
          <label>
            Source{" "}
            <select value={source} onChange={(e) => setSource(e.target.value)}>
              {SOURCES.map((s) => (
                <option key={s.value} value={s.value}>
                  {humanize(s.value)}
                </option>
              ))}
            </select>
          </label>
          <input type="file" accept=".csv,text/csv" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          <button type="submit" disabled={!file || busy}>
            {busy ? "Uploading…" : "Upload"}
          </button>
        </form>
        <p className="muted small">
          Required columns: <span className="mono">{SOURCES.find((s) => s.value === source)?.hint}</span>. UTF-8
          only, up to 10 MB. Uploading the same file again is safe: nothing is duplicated.
        </p>
        <ErrorBox error={error} />
        {result && <ImportResult batch={result} />}
      </section>

      <section className="card">
        <h2>Recent imports</h2>
        <table>
          <thead>
            <tr>
              <th>#</th>
              <th>Source</th>
              <th>File</th>
              <th className="num">Rows</th>
              <th className="num">Imported</th>
              <th className="num">Duplicates</th>
              <th className="num">Conflicts</th>
              <th className="num">Errors</th>
              <th>When</th>
            </tr>
          </thead>
          <tbody>
            {history.data?.map((b) => (
              <tr key={b.id}>
                <td>{b.id}</td>
                <td>{humanize(b.source)}</td>
                <td className="mono">{b.filename}</td>
                <td className="num">{b.total_rows}</td>
                <td className="num">{b.inserted_rows}</td>
                <td className="num">{b.duplicate_rows}</td>
                <td className="num">{b.conflict_rows}</td>
                <td className="num">{b.error_rows}</td>
                <td className="nowrap">{formatDateTime(b.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </>
  );
}

function ImportResult({ batch }: { batch: ImportBatch }) {
  return (
    <div className="result">
      <p>
        {batch.replayed ? (
          <strong>This exact file was already imported (batch #{batch.id}). Nothing changed.</strong>
        ) : (
          <strong>Import #{batch.id} complete.</strong>
        )}{" "}
        {batch.inserted_rows} imported, {batch.duplicate_rows} duplicates skipped, {batch.conflict_rows} conflicts,{" "}
        {batch.error_rows} rows with errors (of {batch.total_rows}).
      </p>
      {batch.errors.length > 0 && (
        <>
          <h3>Rows with errors</h3>
          <ul>
            {batch.errors.slice(0, 50).map((e) => (
              <li key={e.line}>
                Line {e.line}: {e.errors.map((x) => (x.field ? `${x.field}: ${x.message}` : x.message)).join("; ")}
              </li>
            ))}
          </ul>
        </>
      )}
      {batch.conflicts.length > 0 && (
        <>
          <h3>Conflicts (originals kept)</h3>
          <ul>
            {batch.conflicts.slice(0, 50).map((c) => (
              <li key={`${c.line}-${c.external_id}`}>
                Line {c.line}: <span className="mono">{c.external_id}</span>{" "}
                {c.differences ? `differs in ${Object.keys(c.differences).join(", ")}` : c.reason}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

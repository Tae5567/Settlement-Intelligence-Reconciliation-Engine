import type { ReactNode } from "react";
import { humanize, ratio } from "../format";

// Status colors are reserved for state and always ship with an icon and a text label,
// so meaning never depends on color alone.
const TONE: Record<string, { tone: string; icon: string }> = {
  settled: { tone: "good", icon: "✓" },
  resolved: { tone: "good", icon: "✓" },
  completed: { tone: "good", icon: "✓" },
  investigating: { tone: "warning", icon: "◐" },
  pending: { tone: "warning", icon: "◷" },
  queued: { tone: "warning", icon: "◷" },
  running: { tone: "warning", icon: "◐" },
  awaiting_funds: { tone: "serious", icon: "!" },
  short: { tone: "critical", icon: "▼" },
  over: { tone: "serious", icon: "▲" },
  missing_report: { tone: "critical", icon: "!" },
  open: { tone: "critical", icon: "●" },
  failed: { tone: "critical", icon: "✕" },
  written_off: { tone: "neutral", icon: "–" },
};

export function StatusBadge({ status }: { status: string }) {
  const { tone, icon } = TONE[status] ?? { tone: "neutral", icon: "•" };
  return (
    <span className={`badge badge-${tone}`}>
      <span aria-hidden="true">{icon}</span> {humanize(status)}
    </span>
  );
}

export function StatTile({ label, value, sub }: { label: string; value: ReactNode; sub?: ReactNode }) {
  return (
    <div className="tile">
      <div className="tile-label">{label}</div>
      <div className="tile-value">{value}</div>
      {sub && <div className="tile-sub">{sub}</div>}
    </div>
  );
}

/** A single ratio against its whole: one hue, a recessive track, the figure as text. */
export function Meter({ part, whole, label }: { part: number; whole: number; label: string }) {
  const r = ratio(part, whole);
  return (
    <div
      className="meter"
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(r * 100)}
      title={`${label}: ${(r * 100).toFixed(1)}%`}
    >
      <div className="meter-fill" style={{ width: `${r * 100}%` }} />
    </div>
  );
}

export function ErrorBox({ error }: { error: unknown }) {
  if (!error) return null;
  return (
    <div className="error" role="alert">
      {error instanceof Error ? error.message : String(error)}
    </div>
  );
}

// Typed client for the FastAPI backend. Types mirror the Pydantic response models.

const BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined) || "/api";

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: unknown,
  ) {
    super(typeof detail === "string" ? detail : `request failed (${status})`);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, init);
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail ?? response.statusText;
    throw new ApiError(response.status, typeof detail === "object" && detail?.message ? detail.message : detail);
  }
  return body as T;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export interface CountAmount {
  count: number;
  amount_minor: number;
}

export interface Dashboard {
  currency: string;
  latest_run_id: number | null;
  latest_run_finished_at: string | null;
  total_transaction_value_minor: number;
  successful_payments: number;
  settlements: {
    batches: number;
    expected_net_minor: number;
    reported_net_minor: number;
    received_minor: number;
    outstanding_minor: number;
    by_state: Record<string, number>;
  };
  unmatched_transactions: CountAmount;
  outstanding_refunds: CountAmount;
  fees_and_deductions: {
    expected_fees_minor: number;
    charged_fees_minor: number;
    unexplained_deductions_minor: number;
  };
  requiring_investigation: CountAmount;
  requiring_investigation_by_type: (CountAmount & { type: string })[];
  discrepancies_by_status: Record<string, number>;
  resolved_count: number;
  avg_time_to_resolve_seconds: number | null;
}

export interface SettlementBatch {
  settlement_ref: string;
  currency: string;
  state: string;
  expected_gross_minor: number;
  expected_fees_minor: number;
  expected_refunds_minor: number;
  expected_net_minor: number;
  reported_net_minor: number | null;
  received_minor: number | null;
  outstanding_minor: number;
}

export interface Citation {
  source: string;
  id: number;
  external_id: string;
}

export interface Discrepancy {
  id: number;
  fingerprint: string;
  type: string;
  status: string;
  currency: string;
  amount_minor: number | null;
  summary: string;
  records: Citation[];
  created_at: string;
  updated_at: string;
  resolved_at: string | null;
  resolved_by: string | null;
  resolution_note: string | null;
  active: boolean;
}

export interface DiscrepancyEvent {
  id: number;
  actor: string;
  action: string;
  from_status: string | null;
  to_status: string | null;
  note: string | null;
  run_id: number | null;
  created_at: string;
}

export interface DiscrepancyDetail extends Discrepancy {
  details: Record<string, unknown>;
  related_records: (Record<string, unknown> & { source: string; id: number; external_id: string })[];
  settlement_batch: Record<string, unknown> | null;
  events: DiscrepancyEvent[];
}

export interface Run {
  id: number;
  status: "queued" | "running" | "completed" | "failed";
  triggered_by: string;
  attempts: number;
  error: string | null;
  stats: { findings_total?: number };
  created_at: string;
  finished_at: string | null;
  deduplicated?: boolean;
}

export interface ImportBatch {
  id: number;
  source: string;
  filename: string;
  total_rows: number;
  inserted_rows: number;
  duplicate_rows: number;
  conflict_rows: number;
  error_rows: number;
  errors: { line: number; errors: { field: string | null; message: string }[] }[];
  conflicts: { line: number; external_id: string; differences?: Record<string, unknown>; reason?: string }[];
  created_at: string;
  replayed?: boolean;
}

export interface InvestigationReport {
  discrepancy_id: number;
  question: string | null;
  refused: boolean;
  refusal_reason: string | null;
  explanations: { text: string; cited_record_ids: string[] }[];
  recommended_next_step: string;
  report_markdown: string;
  provider: string;
  warnings: string[];
  tool_calls: string[];
  disclaimer: string;
}

export const api = {
  dashboard: () => request<Dashboard>("/dashboard/summary"),
  settlements: () => request<SettlementBatch[]>("/settlements"),
  discrepancies: (params: URLSearchParams) =>
    request<{ total: number; items: Discrepancy[] }>(`/discrepancies?${params}`),
  discrepancy: (id: number) => request<DiscrepancyDetail>(`/discrepancies/${id}`),
  transition: (id: number, body: { to_status: string; actor: string; note?: string }) =>
    request<DiscrepancyDetail>(`/discrepancies/${id}/transitions`, json(body)),
  addNote: (id: number, body: { actor: string; note: string }) =>
    request<DiscrepancyDetail>(`/discrepancies/${id}/notes`, json(body)),
  startRun: (triggered_by: string) => request<Run>("/reconciliation-runs", json({ triggered_by })),
  run: (id: number) => request<Run>(`/reconciliation-runs/${id}`),
  investigate: (id: number, question?: string) =>
    request<InvestigationReport>(`/discrepancies/${id}/investigate`, json({ question: question || null })),
  imports: () => request<ImportBatch[]>("/imports?limit=20"),
  upload: (source: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<ImportBatch>(`/imports/${source}`, { method: "POST", body: form });
  },
};

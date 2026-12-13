// Pure helpers for orchestration screens (runs, schedules, backfills). Kept free of React for unit tests.
import type { Backfill, Run } from "../api/types";

export const FINISHED_RUN = new Set(["succeeded", "failed", "cancelled"]);

/** A finished run can be retried (the API answers 409 for queued/running runs). */
export const canRetryRun = (r: Pick<Run, "status">) => FINISHED_RUN.has(r.status);

/** Only queued runs (including pending automatic retries) can be cancelled. */
export const canCancelRun = (r: Pick<Run, "status">) => r.status === "queued";

/** True when a queued run is waiting for its retry delay to elapse. */
export function isPendingRetry(r: Pick<Run, "status" | "not_before">, now = Date.now()): boolean {
  if (r.status !== "queued" || !r.not_before) return false;
  const t = new Date(r.not_before).getTime();
  return !Number.isNaN(t) && t > now;
}

/** "attempt 2 of 3" — the max is max_retries + 1. Returns null when the run has no retry budget and is the first attempt. */
export function attemptLabel(r: Pick<Run, "attempt" | "max_retries">, always = false): string | null {
  const attempt = r.attempt ?? 1;
  const retries = Math.max(0, r.max_retries ?? 0);
  if (!always && attempt <= 1 && retries === 0) return null;
  return `attempt ${attempt} of ${Math.max(attempt, retries + 1)}`;
}

const TRIGGER_LABEL: Record<string, string> = {
  manual: "manual",
  schedule: "schedule",
  retry: "retry",
  backfill: "backfill",
};

/** "manual", "schedule", "retry" (automatic), "backfill #2"; a manual re-run of an earlier run is "manual retry". */
export function triggerLabel(r: Pick<Run, "trigger" | "backfill_index" | "retry_of">): string {
  const t = r.trigger ?? "manual";
  const base = TRIGGER_LABEL[t] ?? t;
  if (t === "manual" && r.retry_of) return "manual retry";
  if (t === "backfill" && r.backfill_index != null) return `${base} #${r.backfill_index + 1}`;
  return base;
}

/**
 * Time until a future instant: "in 5 min", "in 3 h", "in 2 d"; "due now" within ±45 s; "overdue" when in the past.
 * Null/invalid input yields "—".
 */
export function fmtUntil(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "—";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return iso;
  const diff = Math.round((t - now) / 1000);
  if (Math.abs(diff) < 45) return "due now";
  if (diff < 0) return "overdue";
  if (diff < 3600) return `in ${Math.max(1, Math.round(diff / 60))} min`;
  if (diff < 86400) {
    const h = Math.floor(diff / 3600);
    const m = Math.round((diff % 3600) / 60);
    return m && h < 6 ? `in ${h} h ${m} min` : `in ${Math.round(diff / 3600)} h`;
  }
  return `in ${Math.round(diff / 86400)} d`;
}

/** Percent complete for a backfill (0–100, integer). */
export function backfillPercent(b: Pick<Backfill, "completed" | "total">): number {
  if (!b.total) return 0;
  return Math.max(0, Math.min(100, Math.round((b.completed / b.total) * 100)));
}

/** "2024-01-01 → 2024-02-29" from the first/last window. */
export function backfillRange(b: Pick<Backfill, "windows">): string {
  const first = b.windows[0];
  const last = b.windows[b.windows.length - 1];
  if (!first || !last) return "—";
  return `${first[0]} → ${last[1]}`;
}

export interface BackfillWindowRow {
  index: number;
  start: string;
  end: string;
  /** Latest attempt for the window, if any run was launched. */
  run: Run | null;
  attempts: number;
}

/** Pairs each window with its latest run attempt (runs carry backfill_index). */
export function backfillWindows(b: Pick<Backfill, "windows" | "runs">): BackfillWindowRow[] {
  const byIndex = new Map<number, Run[]>();
  for (const r of b.runs ?? []) {
    if (r.backfill_index == null) continue;
    const list = byIndex.get(r.backfill_index) ?? [];
    list.push(r);
    byIndex.set(r.backfill_index, list);
  }
  return b.windows.map(([start, end], index) => {
    const runs = byIndex.get(index) ?? [];
    const latest = runs.reduce<Run | null>(
      (best, r) => (!best || (r.attempt ?? 1) > (best.attempt ?? 1) || ((r.attempt ?? 1) === (best.attempt ?? 1) && r.created_at > best.created_at) ? r : best),
      null,
    );
    return { index, start, end, run: latest, attempts: runs.length };
  });
}

/** Parses an optional JSON-object textarea; empty → {}. Throws with a readable message otherwise. */
export function parseParamsJson(text: string): Record<string, unknown> {
  const t = text.trim();
  if (!t) return {};
  let v: unknown;
  try {
    v = JSON.parse(t);
  } catch (err) {
    throw new Error(`Parameters must be valid JSON: ${err instanceof Error ? err.message : String(err)}`);
  }
  if (!v || typeof v !== "object" || Array.isArray(v)) throw new Error("Parameters must be a JSON object, e.g. {\"symbols\": 12}");
  return v as Record<string, unknown>;
}

/** Clamps a retry count input to the API's 0–10 range; blank → 0. */
export function clampRetries(v: string | number): number {
  const n = typeof v === "number" ? v : parseInt(v, 10);
  if (!Number.isFinite(n)) return 0;
  return Math.max(0, Math.min(10, Math.trunc(n)));
}

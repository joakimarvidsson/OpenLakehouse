import { describe, expect, it } from "vitest";
import type { Run } from "../api/types";
import {
  attemptLabel,
  backfillPercent,
  backfillRange,
  backfillWindows,
  canCancelRun,
  canRetryRun,
  clampRetries,
  fmtUntil,
  isPendingRetry,
  parseParamsJson,
  triggerLabel,
} from "./orchestration";

const NOW = Date.parse("2026-10-11T12:00:00Z");
const at = (secondsFromNow: number) => new Date(NOW + secondsFromNow * 1000).toISOString();

function run(over: Partial<Run>): Run {
  return {
    id: "r1",
    pipeline: "markets_medallion",
    status: "succeeded",
    params: {},
    triggered_by: "admin",
    created_at: "2026-10-11T10:00:00Z",
    started_at: null,
    finished_at: null,
    error: null,
    steps: [],
    ...over,
  };
}

describe("fmtUntil", () => {
  it("formats future instants relative to now", () => {
    expect(fmtUntil(at(10), NOW)).toBe("due now");
    expect(fmtUntil(at(5 * 60), NOW)).toBe("in 5 min");
    expect(fmtUntil(at(59 * 60), NOW)).toBe("in 59 min");
    expect(fmtUntil(at(2 * 3600 + 30 * 60), NOW)).toBe("in 2 h 30 min");
    expect(fmtUntil(at(3 * 3600), NOW)).toBe("in 3 h");
    expect(fmtUntil(at(18 * 3600 + 10 * 60), NOW)).toBe("in 18 h");
    expect(fmtUntil(at(3 * 86400), NOW)).toBe("in 3 d");
  });

  it("handles past, missing and invalid values", () => {
    expect(fmtUntil(at(-600), NOW)).toBe("overdue");
    expect(fmtUntil(null, NOW)).toBe("—");
    expect(fmtUntil("not a date", NOW)).toBe("not a date");
  });
});

describe("run helpers", () => {
  it("labels attempts as N of max_retries+1", () => {
    expect(attemptLabel(run({ attempt: 1, max_retries: 0 }))).toBeNull();
    expect(attemptLabel(run({ attempt: 1, max_retries: 0 }), true)).toBe("attempt 1 of 1");
    expect(attemptLabel(run({ attempt: 1, max_retries: 2 }))).toBe("attempt 1 of 3");
    expect(attemptLabel(run({ attempt: 3, max_retries: 2 }))).toBe("attempt 3 of 3");
    // a manual retry of an exhausted run goes past the original budget
    expect(attemptLabel(run({ attempt: 2, max_retries: 0 }))).toBe("attempt 2 of 2");
    // older payloads without orchestration fields
    expect(attemptLabel(run({}), true)).toBe("attempt 1 of 1");
  });

  it("allows retry only for finished runs and cancel only for queued runs", () => {
    for (const s of ["succeeded", "failed", "cancelled"]) expect(canRetryRun({ status: s })).toBe(true);
    for (const s of ["queued", "running"]) expect(canRetryRun({ status: s })).toBe(false);
    expect(canCancelRun({ status: "queued" })).toBe(true);
    expect(canCancelRun({ status: "running" })).toBe(false);
    expect(canCancelRun({ status: "failed" })).toBe(false);
  });

  it("detects pending automatic retries", () => {
    expect(isPendingRetry({ status: "queued", not_before: at(60) }, NOW)).toBe(true);
    expect(isPendingRetry({ status: "queued", not_before: at(-60) }, NOW)).toBe(false);
    expect(isPendingRetry({ status: "queued", not_before: null }, NOW)).toBe(false);
    expect(isPendingRetry({ status: "running", not_before: at(60) }, NOW)).toBe(false);
  });

  it("labels triggers, numbering backfill windows from 1", () => {
    expect(triggerLabel({})).toBe("manual");
    expect(triggerLabel({ trigger: "schedule" })).toBe("schedule");
    expect(triggerLabel({ trigger: "backfill", backfill_index: 0 })).toBe("backfill #1");
    expect(triggerLabel({ trigger: "something-new" })).toBe("something-new");
    expect(triggerLabel({ trigger: "manual", retry_of: "abc" })).toBe("manual retry");
    expect(triggerLabel({ trigger: "retry", retry_of: "abc" })).toBe("retry");
  });
});

describe("backfill helpers", () => {
  const windows: [string, string][] = [
    ["2024-01-01", "2024-01-31"],
    ["2024-02-01", "2024-02-29"],
    ["2024-03-01", "2024-03-31"],
  ];

  it("computes percent and range", () => {
    expect(backfillPercent({ completed: 1, total: 3 })).toBe(33);
    expect(backfillPercent({ completed: 3, total: 3 })).toBe(100);
    expect(backfillPercent({ completed: 0, total: 0 })).toBe(0);
    expect(backfillRange({ windows })).toBe("2024-01-01 → 2024-03-31");
    expect(backfillRange({ windows: [] })).toBe("—");
  });

  it("pairs windows with their latest attempt", () => {
    const runs = [
      run({ id: "a1", backfill_index: 0, attempt: 1, status: "succeeded" }),
      run({ id: "b1", backfill_index: 1, attempt: 1, status: "failed" }),
      run({ id: "b2", backfill_index: 1, attempt: 2, status: "succeeded", retry_of: "b1" }),
      run({ id: "x", backfill_index: null }),
    ];
    const rows = backfillWindows({ windows, runs });
    expect(rows.map((r) => [r.index, r.run?.id ?? null, r.attempts])).toEqual([
      [0, "a1", 1],
      [1, "b2", 2],
      [2, null, 0],
    ]);
    expect(rows[1]).toMatchObject({ start: "2024-02-01", end: "2024-02-29" });
  });
});

describe("form helpers", () => {
  it("parses optional JSON object parameters", () => {
    expect(parseParamsJson("")).toEqual({});
    expect(parseParamsJson(' {"symbols": 12} ')).toEqual({ symbols: 12 });
    expect(() => parseParamsJson("[1]")).toThrow(/JSON object/);
    expect(() => parseParamsJson("{oops")).toThrow(/valid JSON/);
  });

  it("clamps retries to 0..10", () => {
    expect(clampRetries("")).toBe(0);
    expect(clampRetries("3")).toBe(3);
    expect(clampRetries(42)).toBe(10);
    expect(clampRetries("-2")).toBe(0);
  });
});

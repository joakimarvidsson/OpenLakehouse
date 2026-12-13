import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import type { Run } from "../api/types";
import { BackfillProgress, RunsTable } from "./Runs";

const base: Run = {
  id: "0123456789abcdef",
  pipeline: "markets_medallion",
  status: "failed",
  params: {},
  triggered_by: "admin",
  created_at: "2026-10-11T10:00:00Z",
  started_at: "2026-10-11T10:00:01Z",
  finished_at: "2026-10-11T10:00:05Z",
  error: "boom",
  steps: [],
  trigger: "manual",
  attempt: 1,
  max_retries: 0,
  retry_of: null,
  not_before: null,
  schedule_id: null,
  backfill_id: null,
  backfill_index: null,
};

describe("RunsTable", () => {
  it("shows trigger, attempt and cancelled status", () => {
    const runs: Run[] = [
      { ...base, id: "retry-run-0000001", status: "queued", trigger: "retry", attempt: 2, max_retries: 2, retry_of: base.id, not_before: "2999-01-01T00:00:00Z", started_at: null, finished_at: null },
      { ...base, id: "bf-run-000000001", status: "cancelled", trigger: "backfill", backfill_index: 1 },
      base,
    ];
    render(
      <MemoryRouter>
        <RunsTable runs={runs} />
      </MemoryRouter>,
    );
    const rows = screen.getAllByTestId("run-row");
    expect(within(rows[0]!).getByTestId("run-trigger")).toHaveTextContent("retry");
    expect(within(rows[0]!).getByTestId("run-attempt")).toHaveTextContent("attempt 2 of 3");
    expect(rows[0]).toHaveTextContent("retry pending");
    expect(within(rows[1]!).getByTestId("run-status")).toHaveAttribute("data-status", "cancelled");
    expect(within(rows[1]!).getByTestId("run-trigger")).toHaveTextContent("backfill #2");
    // first attempt without a retry budget shows no attempt line
    expect(within(rows[2]!).queryByTestId("run-attempt")).toBeNull();
  });
});

describe("BackfillProgress", () => {
  it("renders completed/total", () => {
    render(<BackfillProgress completed={1} total={2} />);
    expect(screen.getByTestId("backfill-progress")).toHaveTextContent("1/2");
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "1");
  });
});

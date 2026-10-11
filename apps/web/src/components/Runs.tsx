import { Link } from "react-router";
import type { Run } from "../api/types";
import { durationBetween, fmtDuration, fmtRelative } from "../lib/format";
import { EmptyState, StatusChip } from "./ui";

export const ACTIVE_RUN = new Set(["queued", "running"]);
export const isActiveRun = (r: Pick<Run, "status">) => ACTIVE_RUN.has(r.status);

export function RunsTable({ runs, showPipeline = true, compact }: { runs: Run[]; showPipeline?: boolean; compact?: boolean }) {
  if (runs.length === 0) return <EmptyState title="No runs yet">Start a pipeline run to see it here.</EmptyState>;
  return (
    <div className="table-scroll">
      <table className="list" data-testid="runs-table">
        <thead>
          <tr>
            <th scope="col">Run</th>
            {showPipeline && <th scope="col">Pipeline</th>}
            <th scope="col">Status</th>
            <th scope="col">Started</th>
            <th scope="col" className="num">
              Duration
            </th>
            {!compact && <th scope="col">Triggered by</th>}
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => (
            <tr key={r.id} data-testid="run-row" data-run-id={r.id}>
              <td>
                <Link to={`/pipelines/runs/${encodeURIComponent(r.id)}`} className="mono">
                  {r.id.length > 12 ? `${r.id.slice(0, 8)}…` : r.id}
                </Link>
              </td>
              {showPipeline && <td>{r.pipeline}</td>}
              <td>
                <StatusChip status={r.status} testId="run-status" />
              </td>
              <td title={r.started_at ?? r.created_at}>{fmtRelative(r.started_at ?? r.created_at)}</td>
              <td className="num tabular">
                {r.started_at ? fmtDuration(durationBetween(r.started_at, r.finished_at)) : "—"}
              </td>
              {!compact && <td>{r.triggered_by ?? "—"}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

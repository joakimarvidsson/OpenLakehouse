import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api } from "../api/endpoints";
import type { FailingPipeline } from "../api/types";
import { fmtRelative } from "../lib/format";
import { Card, EmptyState, QueryView } from "./ui";

const cut = (s: string, n = 300) => (s.length > n ? `${s.slice(0, n)}…` : s);

function question(f: FailingPipeline): string {
  return `Why did run ${f.run_id} of ${f.pipeline} fail, and what should I check?`;
}

/** Pipelines whose latest finished run failed, with the assistant's explanation when there is one (ADR-0072). */
export function FailingPipelines() {
  const q = useQuery({ queryKey: ["failing-pipelines"], queryFn: api.failingPipelines, refetchInterval: 60_000 });
  return (
    <Card title="Failing pipelines" testId="home-failing">
      <QueryView q={q} lines={2}>
        {(failing) =>
          failing.length === 0 ? (
            <EmptyState title="No failing pipelines" />
          ) : (
            <ul className="query-list">
              {failing.slice(0, 5).map((f) => (
                <li key={`${f.pipeline}/${f.environment}`} data-testid="failing-pipeline">
                  <span className="row-wrap">
                    <Link to={`/pipelines/runs/${encodeURIComponent(f.run_id)}`}>{f.pipeline}</Link>
                    {f.environment !== "prod" && <span className="env-chip">{f.environment}</span>}
                  </span>
                  <p className="small" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
                    {f.explanation ? `The assistant: ${cut(f.explanation)}` : cut(f.error ?? "No error was recorded.")}
                  </p>
                  <span className="query-meta">
                    <span className="muted">
                      {f.failed_runs > 1 ? `${f.failed_runs} failed runs since ${fmtRelative(f.since)}` : `failed ${fmtRelative(f.failed_at)}`}
                    </span>
                    {!f.explanation && <Link to={`/assistant?q=${encodeURIComponent(question(f))}`}>Ask the assistant why</Link>}
                  </span>
                </li>
              ))}
              {failing.length > 5 && <li className="muted">and {failing.length - 5} more</li>}
            </ul>
          )
        }
      </QueryView>
    </Card>
  );
}

import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api } from "../api/endpoints";
import type { QualityIssue } from "../api/types";
import { fmtRelative } from "../lib/format";
import { Card, EmptyState, QueryView, StatusChip } from "./ui";

function question(i: QualityIssue): string {
  return `Why does the check ${i.check} on ${i.namespace}.${i.table} not pass, and what should I look at?`;
}

/** Checks whose latest result did not pass, across all tables (ADR-0066). */
export function QualityIssues() {
  const q = useQuery({ queryKey: ["quality-issues"], queryFn: api.qualityIssues, refetchInterval: 60_000 });
  return (
    <Card title="Data quality" testId="home-quality">
      <QueryView q={q} lines={2}>
        {(issues) =>
          issues.length === 0 ? (
            <EmptyState title="No failing checks" />
          ) : (
            <ul className="query-list">
              {issues.slice(0, 8).map((i) => (
                <li key={`${i.namespace}.${i.table}.${i.check}`} data-testid="quality-issue">
                  <Link to={`/data/${encodeURIComponent(i.namespace)}/${encodeURIComponent(i.table)}`}>
                    {i.namespace}.{i.table}
                  </Link>
                  <span className="query-meta">
                    <StatusChip status={i.status} />
                    <span className="muted">
                      {i.check}: {String(i.observed ?? "—")} (expected {String(i.expected ?? "—")}), since {fmtRelative(i.since)}
                    </span>
                    <Link to={`/assistant?q=${encodeURIComponent(question(i))}`} data-testid="quality-explain">
                      Ask the assistant why
                    </Link>
                  </span>
                </li>
              ))}
              {issues.length > 8 && <li className="muted">and {issues.length - 8} more</li>}
            </ul>
          )
        }
      </QueryView>
    </Card>
  );
}

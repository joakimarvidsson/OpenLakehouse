import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api } from "../api/endpoints";
import { hasRole, useUser } from "../lib/auth";
import { Card, EmptyState, QueryView } from "./ui";

/** The metrics that are defined on a table, and where to define one (ADR-0096). */
export function TableMetrics({ ns, table }: { ns: string; table: string }) {
  const user = useUser();
  const name = `${ns}.${table}`;
  const q = useQuery({ queryKey: ["metrics"], queryFn: api.metrics });
  return (
    <Card title="Metrics" testId="table-metrics">
      <QueryView q={q} lines={2}>
        {(all) => {
          const metrics = all.filter((m) => m.table === name);
          return (
            <div className="stack">
              {metrics.length === 0 ? (
                <EmptyState title="No metrics on this table">Define a number such as revenue once, and everyone gets the same answer.</EmptyState>
              ) : (
                <ul className="query-list">
                  {metrics.map((m) => (
                    <li key={m.name}>
                      <Link to={`/metrics?metric=${encodeURIComponent(m.name)}`}>{m.name}</Link>
                      <span className="query-meta">
                        <span className="muted">{m.description || m.expression}</span>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
              {hasRole(user, "engineer") && (
                <div>
                  <Link className="btn btn-sm" to={`/metrics?table=${encodeURIComponent(name)}`} data-testid="table-define-metric">
                    Define a metric
                  </Link>
                </div>
              )}
            </div>
          );
        }}
      </QueryView>
    </Card>
  );
}

import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api } from "../api/endpoints";
import type { TableUse } from "../api/types";
import { Card, EmptyState, QueryView } from "./ui";

const KIND: Record<TableUse["kind"], string> = {
  model: "SQL model",
  dashboard: "Dashboard",
  saved_query: "Saved query",
  pipeline: "Pipeline",
  metric: "Metric",
};
const TO: Record<Exclude<TableUse["kind"], "dashboard" | "metric">, string> = {
  model: "/transforms",
  saved_query: "/sql",
  pipeline: "/pipelines",
};

/** A list of what reads a table, with links (ADR-0068). */
export function UseList({ uses }: { uses: TableUse[] }) {
  return (
    <ul className="query-list">
      {uses.map((u, i) => (
        <li key={i} data-testid="table-use">
          <Link
            to={
              u.kind === "dashboard"
                ? `/dashboards/${encodeURIComponent(u.id ?? "")}`
                : u.kind === "metric"
                  ? `/metrics?metric=${encodeURIComponent(u.name)}`
                  : TO[u.kind]
            }
          >
            {u.name}
          </Link>
          <span className="query-meta">
            <span className="muted">
              {KIND[u.kind]}
              {u.widget && `, widget ${u.widget}`}
              {u.kind === "model" && u.project && ` in ${u.project}`}
              {u.kind === "pipeline" && u.table && ` that writes ${u.table}`}
              {u.columns === null
                ? u.kind === "pipeline"
                  ? ""
                  : ": may use every column"
                : u.columns.length > 0
                  ? `: ${u.columns.join(", ")}`
                  : ": only counts rows"}
            </span>
          </span>
        </li>
      ))}
    </ul>
  );
}

/** What would be affected by changing a table: SQL models, dashboards, saved queries and pipelines. */
export function TableUses({ ns, table }: { ns: string; table: string }) {
  const q = useQuery({ queryKey: ["table-usage", ns, table], queryFn: () => api.tableUsage(ns, table) });
  return (
    <Card title="Used by" testId="table-uses">
      <QueryView q={q} lines={2}>
        {(u) =>
          u.used_by.length === 0 ? (
            <EmptyState title="Nothing reads this table">No SQL model, dashboard, saved query or pipeline uses it.</EmptyState>
          ) : (
            <UseList uses={u.used_by} />
          )
        }
      </QueryView>
    </Card>
  );
}

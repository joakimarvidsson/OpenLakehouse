import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api } from "../api/endpoints";
import type { TableJoin } from "../api/types";
import { Card, QueryView } from "./ui";

/** A query that shows both tables, the one that the user looks at on the left. */
export const joinSql = (name: string, j: TableJoin) =>
  `SELECT *\nFROM lakehouse.${name} AS a\nJOIN lakehouse.${j.table} AS b ON a.${j.column} = b.${j.table_column}\nLIMIT 100`;

/** Which tables this one joins to and on which columns (ADR-0134). Without any, there is nothing to show. */
export function TableJoins({ ns, table, env }: { ns: string; table: string; env: string }) {
  const q = useQuery({ queryKey: ["table-joins", ns, table, env], queryFn: () => api.tableJoins(ns, table, env) });
  if (q.data?.length === 0) return null;
  return (
    <Card title="Joins with" testId="table-joins">
      <QueryView q={q} lines={2}>
        {(joins) => (
          <ul className="query-list">
            {joins.map((j) => {
              const [otherNs = "", other = ""] = j.table.split(".");
              return (
                <li key={`${j.column} ${j.table} ${j.table_column}`} data-testid="table-join">
                  <Link to={`/data/${encodeURIComponent(otherNs)}/${encodeURIComponent(other)}`}>{j.table}</Link>
                  <span className="query-meta">
                    <span className="muted mono">
                      {j.column} = {j.table_column}
                    </span>
                    <Link to={`/sql?sql=${encodeURIComponent(joinSql(`${ns}.${table}`, j))}`} aria-label={`Query with ${j.table}`}>
                      Query both
                    </Link>
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </QueryView>
    </Card>
  );
}

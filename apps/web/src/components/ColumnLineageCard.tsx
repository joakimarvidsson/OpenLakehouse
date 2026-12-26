import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api } from "../api/endpoints";
import type { ColumnEdge, TableDetail } from "../api/types";
import { Card, QueryView } from "./ui";

function End({ table, column }: { table: string; column: string | null }) {
  const [ns, name] = table.split(".", 2);
  const label = column === null ? table : `${table}.${column}`;
  if (!name || table.includes(":")) return <span className="mono">{label}</span>;
  return (
    <Link className="mono" to={`/data/${encodeURIComponent(ns!)}/${encodeURIComponent(name)}?tab=lineage`}>
      {label}
    </Link>
  );
}

function Steps({ edges, up }: { edges: ColumnEdge[]; up: boolean }) {
  return (
    <ul className="query-list">
      {edges.map((e, i) => (
        <li key={i} data-testid="column-step">
          {up ? <End table={e.from_table} column={e.from_column} /> : <End table={e.to_table} column={e.to_column} />}
          <span className="query-meta">
            <span className="muted">
              {up ? `into ${e.to_table}.${e.to_column}` : `from ${e.from_table}.${e.from_column}`}
              {e.model ? ` by SQL model ${e.model}` : ` by pipeline ${e.pipeline}, columns not known`}
              {e.expression && (
                <>
                  : <code>{e.expression}</code>
                </>
              )}
            </span>
          </span>
        </li>
      ))}
    </ul>
  );
}

/** Where the values of a column come from and what is computed from them, through all SQL models (ADR-0095). */
export function ColumnLineageCard({ t }: { t: TableDetail }) {
  const [column, setColumn] = useState("");
  const q = useQuery({
    queryKey: ["column-lineage", t.namespace, t.name, column],
    queryFn: () => api.columnLineage(t.namespace, t.name, column),
    enabled: column !== "",
  });
  return (
    <Card title="Follow a column" testId="column-lineage">
      <div className="stack">
        <label className="inline-field">
          <span>Column</span>
          <select value={column} onChange={(e) => setColumn(e.target.value)}>
            <option value="">Choose a column</option>
            {t.schema.map((c) => (
              <option key={c.id}>{c.name}</option>
            ))}
          </select>
        </label>
        {column && (
          <QueryView q={q} lines={3}>
            {(l) => (
              <div className="stack">
                <strong>Comes from</strong>
                {l.upstream.length ? <Steps edges={l.upstream} up /> : <p className="muted small">No model or pipeline is known to fill it.</p>}
                <strong>Goes into</strong>
                {l.downstream.length ? <Steps edges={l.downstream} up={false} /> : <p className="muted small">No SQL model computes a column from it.</p>}
                <p className="muted small">
                  Columns that only filter, join or sort are not listed; Used by has those too.
                  {l.unread_models.length > 0 && ` Not read: ${l.unread_models.join(", ")}.`}
                </p>
              </div>
            )}
          </QueryView>
        )}
      </div>
    </Card>
  );
}

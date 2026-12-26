import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { ColumnChange, ColumnEffect, TableDetail } from "../api/types";
import { hasRole, useUser } from "../lib/auth";
import { useCatalogEnv } from "../lib/environment";
import { UseList } from "./TableUses";
import { Card, QueryView } from "./ui";

type Row = { key: string; was: string | null; name: string; type: string; drop: boolean };

/** The types a column can change to without rewriting its values. */
export function widerTypes(type: string): string[] {
  if (type === "int") return ["long"];
  if (type === "float") return ["double"];
  const m = /^decimal\((\d+),\s*(\d+)\)$/.exec(type);
  if (!m) return [];
  return [18, 28, 38].filter((p) => p > Number(m[1])).map((p) => `decimal(${p}, ${m[2]})`);
}

export function changesOf(rows: Row[], t: TableDetail): ColumnChange[] {
  return rows.flatMap((r): ColumnChange[] => {
    const name = r.name.trim();
    if (r.was === null) return r.drop || !name ? [] : [{ op: "add", name, type: r.type }];
    if (r.drop) return [{ op: "drop", name: r.was }];
    if (name !== r.was) return [{ op: "rename", name: r.was, to: name }];
    const was = t.schema.find((c) => c.name === r.was);
    return was && was.type !== r.type ? [{ op: "widen", name: r.was, type: r.type }] : [];
  });
}

function inWords(c: ColumnChange): string {
  if (c.op === "add") return `Add ${c.name} (${c.type})`;
  if (c.op === "drop") return `Drop ${c.name}`;
  if (c.op === "rename") return `Rename ${c.name} to ${c.to}`;
  return `Change ${c.name} to ${c.type}`;
}

/** What a change of columns does, and what it breaks. Also shown for requests from connected apps. */
export function ColumnEffectList({ changes, effect }: { changes: ColumnChange[]; effect: ColumnEffect }) {
  return (
    <>
      <ul>
        {changes.map((c) => (
          <li key={`${c.op}${c.name}`}>{inWords(c)}</li>
        ))}
      </ul>
      {effect.used_by.length > 0 && (
        <>
          <p>
            <strong>These may use a column that is renamed or dropped, and would then fail until you change them:</strong>
          </p>
          <UseList uses={effect.used_by} />
        </>
      )}
      {effect.written_by.length > 0 && (
        <p className="muted small">
          Written by {effect.written_by.join(", ")}. A next run may fail, or add a column again that was renamed or dropped.
        </p>
      )}
    </>
  );
}

/** Add, rename, widen and drop columns, see first what that breaks, and go back (ADR-0094). */
export function ColumnChanges({ t }: { t: TableDetail }) {
  const { env } = useCatalogEnv();
  const user = useUser();
  const engineer = hasRole(user, "engineer");
  const qc = useQueryClient();
  const [rows, setRows] = useState<Row[] | null>(null);
  const key = ["columns", t.namespace, t.name, env];
  const history = useQuery({ queryKey: key, queryFn: () => api.columnHistory(t.namespace, t.name, env), enabled: engineer });
  const done = (updated: TableDetail) => {
    qc.setQueryData(["table", t.namespace, t.name, env], updated);
    void qc.invalidateQueries({ queryKey: key });
    for (const k of ["preview", "profile"]) void qc.invalidateQueries({ queryKey: [k, t.namespace, t.name] });
    void qc.invalidateQueries({ queryKey: ["table-usage", t.namespace, t.name] });
    setRows(null);
    check.reset();
  };
  const check = useMutation({
    mutationFn: (b: { changes: ColumnChange[]; schema_id: number }) => api.checkColumns(t.namespace, t.name, b, env),
  });
  const apply = useMutation({
    mutationFn: (b: { changes: ColumnChange[]; schema_id: number }) =>
      api.changeColumns(t.namespace, t.name, { ...b, accept_uses: true }, env),
    onSuccess: done,
  });
  const back = useMutation({
    mutationFn: (b: { to_schema_id: number; schema_id: number }) => api.restoreColumns(t.namespace, t.name, b, env),
    onSuccess: done,
  });
  if (!engineer) return null;

  const start = () => {
    apply.reset();
    back.reset();
    setRows(t.schema.map((c) => ({ key: String(c.id), was: c.name, name: c.name, type: c.type, drop: false })));
  };
  const set = (k: string, part: Partial<Row>) => {
    check.reset();
    apply.reset();
    setRows((rs) => rs && rs.map((r) => (r.key === k ? { ...r, ...part } : r)));
  };
  const add = () => {
    check.reset();
    setRows((rs) => rs && [...rs, { key: `new${Date.now()}${rs.length}`, was: null, name: "", type: "string", drop: false }]);
  };

  return (
    <Card title="Change columns" testId="column-changes">
      <QueryView q={history} lines={2}>
        {(h) => {
          if (h.built_by_model) return <p className="muted small">A SQL model builds this table, so its columns come from the SQL of the model.</p>;
          const changes = rows ? changesOf(rows, t) : [];
          const body = { changes, schema_id: h.schema_id };
          const failed = check.error ?? apply.error ?? back.error;
          return (
            <div className="stack">
              {rows ? (
                <>
                  <div className="table-scroll">
                    <table className="list">
                      <thead>
                        <tr>
                          <th scope="col">Column</th>
                          <th scope="col">Type</th>
                          <th scope="col">Drop</th>
                        </tr>
                      </thead>
                      <tbody>
                        {rows.map((r) => {
                          const now = t.schema.find((c) => c.name === r.was)?.type;
                          const types = r.was === null ? h.types : [now!, ...widerTypes(now!)];
                          const label = r.was ?? "new column";
                          return (
                            <tr key={r.key}>
                              <td>
                                <input
                                  aria-label={`Name of ${label}`}
                                  className="mono"
                                  value={r.name}
                                  disabled={r.drop}
                                  maxLength={128}
                                  onChange={(e) =>
                                    // One change per column at a time: a new name puts its type back.
                                    set(r.key, now && e.target.value !== r.was ? { name: e.target.value, type: now } : { name: e.target.value })
                                  }
                                />
                              </td>
                              <td>
                                <select
                                  aria-label={`Type of ${label}`}
                                  value={r.type}
                                  disabled={r.drop || types.length < 2 || (r.was !== null && r.name !== r.was)}
                                  onChange={(e) => set(r.key, { type: e.target.value })}
                                >
                                  {types.map((x) => (
                                    <option key={x}>{x}</option>
                                  ))}
                                </select>
                              </td>
                              <td>
                                <input
                                  type="checkbox"
                                  aria-label={`Drop ${label}`}
                                  checked={r.drop}
                                  onChange={(e) => set(r.key, { drop: e.target.checked })}
                                />
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                  <div className="toolbar">
                    <button type="button" className="btn" onClick={add}>
                      Add a column
                    </button>
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={changes.length === 0 || check.isPending}
                      onClick={() => check.mutate(body)}
                      data-testid="columns-review"
                    >
                      {check.isPending ? "Checking" : "Review"}
                    </button>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => {
                        setRows(null);
                        check.reset();
                      }}
                    >
                      Cancel
                    </button>
                  </div>
                  {check.data && (
                    <div className="stack" data-testid="columns-effect">
                      <ColumnEffectList changes={changes} effect={check.data} />
                      <p className="muted small">No data is rewritten. You can go back below.</p>
                      <div>
                        <button
                          type="button"
                          className="btn btn-primary"
                          disabled={apply.isPending}
                          onClick={() => apply.mutate(body)}
                          data-testid="columns-apply"
                        >
                          {apply.isPending ? "Changing" : check.data.used_by.length > 0 ? "Change anyway" : "Change the table"}
                        </button>
                      </div>
                    </div>
                  )}
                </>
              ) : (
                <div>
                  <button type="button" className="btn" onClick={start} data-testid="columns-edit">
                    Add, rename or drop columns
                  </button>
                </div>
              )}
              {failed && (
                <p className="error" role="alert">
                  {errorMessage(failed)}
                </p>
              )}
              {!rows && h.earlier.length > 0 && (
                <details data-testid="columns-earlier">
                  <summary>Earlier columns ({h.earlier.length})</summary>
                  <ul className="query-list">
                    {h.earlier.map((e) => (
                      <li key={e.schema_id}>
                        <span>
                          Going back {e.going_back.join(", ") || "only changes the order"}.
                          {e.blocked && <span className="muted"> Not possible: {e.blocked}.</span>}
                        </span>
                        {!e.blocked && (
                          <div>
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={back.isPending}
                              onClick={() => back.mutate({ to_schema_id: e.schema_id, schema_id: h.schema_id })}
                            >
                              Go back
                            </button>
                          </div>
                        )}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </div>
          );
        }}
      </QueryView>
    </Card>
  );
}

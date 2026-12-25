import { useMutation, useQuery } from "@tanstack/react-query";
import { errorMessage } from "../api/client";
import type { AssetVersion, DeletedAsset } from "../api/types";
import { fmtDate, fmtRelative } from "../lib/format";
import { Icon } from "./Icon";
import { SqlDiff } from "./ModelChange";
import { Card, QueryView } from "./ui";

const DID = { update: "changed", restore: "restored an earlier version:", delete: "deleted it:", edit: "worked on it in the editor:" };

const codeOf = (v: AssetVersion) => v.content.sql ?? v.content.source;

/** Earlier versions of a SQL model, dashboard or notebook, each with a way back (ADR-0084, ADR-0088). `code` is the SQL or
 * source it has now. */
export function History({
  queryKey,
  load,
  restore,
  onRestored,
  code,
  note,
}: {
  queryKey: unknown[];
  load: () => Promise<AssetVersion[]>;
  restore: (version: string) => Promise<unknown>;
  onRestored: () => void;
  code?: string;
  note: string;
}) {
  const q = useQuery({ queryKey, queryFn: load });
  const back = useMutation({ mutationFn: restore, onSuccess: onRestored });
  return (
    <Card title="History">
      <QueryView q={q}>
        {(versions) =>
          versions.length === 0 ? (
            <p className="muted small">No changes since it was created. From now on, every change keeps the version before it.</p>
          ) : (
            <div className="stack" data-testid="history">
              <p className="muted small">{note}</p>
              {versions.map((v, i) => {
                const before = codeOf(v);
                const after = i === 0 ? code : codeOf(versions[i - 1]!);
                return (
                  <div key={v.id} className="stack" data-testid="history-version">
                    <div className="row-wrap">
                      <span className="small">
                        <strong>{v.changed_by}</strong> {DID[v.action]} {v.action === "delete" ? "" : v.changes.join(", ")}{" "}
                        <span className="muted" title={fmtDate(v.changed_at)}>
                          {fmtRelative(v.changed_at)}
                        </span>
                      </span>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={back.isPending}
                        onClick={() => back.mutate(v.id)}
                        aria-label={`Go back to before the change by ${v.changed_by} on ${fmtDate(v.changed_at)}`}
                        data-testid="history-restore"
                      >
                        <Icon name="refresh" /> Go back to before this
                      </button>
                    </div>
                    {before !== undefined && after !== undefined && before !== after && (
                      <details>
                        <summary className="small">What changed in the {v.content.sql === undefined ? "code" : "SQL"}</summary>
                        <SqlDiff before={before} after={after} testId="history-diff" />
                      </details>
                    )}
                  </div>
                );
              })}
              {back.isError && (
                <div className="err small" role="alert" data-testid="history-error">
                  {errorMessage(back.error)}
                </div>
              )}
            </div>
          )
        }
      </QueryView>
    </Card>
  );
}

/** What was deleted and can come back. Shows nothing when there is nothing to restore. */
export function Deleted({
  queryKey,
  load,
  restore,
  onRestored,
}: {
  queryKey: unknown[];
  load: () => Promise<DeletedAsset[]>;
  restore: (a: DeletedAsset) => Promise<unknown>;
  onRestored: (a: DeletedAsset) => void;
}) {
  const q = useQuery({ queryKey, queryFn: load });
  const back = useMutation({ mutationFn: restore, onSuccess: (_, a) => onRestored(a) });
  if (!q.data?.length) return null;
  return (
    <Card title="Recently deleted">
      <ul className="stack" data-testid="deleted-assets">
        {q.data.map((a) => (
          <li key={a.version_id} className="row-wrap">
            <span className="small">
              <strong>{a.name}</strong>{" "}
              <span className="muted" title={fmtDate(a.deleted_at)}>
                deleted by {a.deleted_by} {fmtRelative(a.deleted_at)}
              </span>
            </span>
            <button type="button" className="btn btn-sm" disabled={back.isPending} onClick={() => back.mutate(a)} aria-label={`Restore ${a.name}`} data-testid="deleted-restore">
              <Icon name="refresh" /> Restore
            </button>
          </li>
        ))}
      </ul>
      {back.isError && (
        <div className="err small" role="alert">
          {errorMessage(back.error)}
        </div>
      )}
    </Card>
  );
}

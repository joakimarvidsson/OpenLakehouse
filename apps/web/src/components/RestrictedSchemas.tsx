import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import { fmtDate } from "../lib/format";
import { Card, Dialog, EmptyState, QueryView } from "./ui";

/** Schemas whose tables only engineers and admins can read (ADR-0086). Engineers see the list, admins change it. */
export function RestrictedSchemas({ canEdit }: { canEdit: boolean }) {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["restricted-schemas"], queryFn: api.restrictedSchemas });
  const all = useQuery({ queryKey: ["namespaces", "prod"], queryFn: () => api.namespaces(), enabled: canEdit });
  const [name, setName] = useState("");
  const [reason, setReason] = useState("");
  const [lifting, setLifting] = useState<string | null>(null);
  const done = () => {
    for (const key of ["restricted-schemas", "namespaces", "tables"]) void qc.invalidateQueries({ queryKey: [key] });
  };
  const restrict = useMutation({
    mutationFn: () => api.restrictSchema(name.trim(), reason.trim()),
    onSuccess: () => {
      setName("");
      setReason("");
    },
    onSettled: done, // a restriction can be saved without being in force yet
  });
  const lift = useMutation({ mutationFn: (ns: string) => api.unrestrictSchema(ns), onSettled: done });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (name.trim()) restrict.mutate();
  };
  const error = restrict.error ?? lift.error;
  return (
    <Card title="Restricted schemas">
      <p className="muted small">
        Only engineers and admins can read the tables of a restricted schema, in every environment and with every engine. Its name stays
        visible. To share a part of it, build a table in another schema with a SQL model.
      </p>
      <QueryView q={list}>
        {(rows) =>
          rows.length === 0 ? (
            <EmptyState title="No restricted schemas">Everyone who can sign in can read every table.</EmptyState>
          ) : (
            <ul className="plain-list">
              {rows.map((r) => (
                <li key={r.name} data-testid={`restricted-${r.name}`}>
                  <span className="mono">{r.name}</span>{" "}
                  <span className={r.enforced ? "muted small" : "err small"}>
                    {r.enforced ? "" : "Not in force yet, trying again every minute. "}
                    {r.reason && `${r.reason}. `}
                    By {r.created_by}, {fmtDate(r.created_at)}
                  </span>{" "}
                  {canEdit && (
                    <button type="button" className="btn btn-sm" onClick={() => setLifting(r.name)} data-testid={`unrestrict-${r.name}`}>
                      Remove restriction
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )
        }
      </QueryView>
      {canEdit && (
        <form className="form" onSubmit={submit}>
          <label className="field">
            <span>Schema</span>
            <input list="restrict-names" value={name} onChange={(e) => setName(e.target.value)} placeholder="gld_hr" data-testid="restrict-name" />
            <datalist id="restrict-names">
              {(all.data ?? []).filter((n) => !n.restricted).map((n) => (
                <option key={n.name} value={n.name} />
              ))}
            </datalist>
          </label>
          <label className="field">
            <span>Reason (optional)</span>
            <input value={reason} maxLength={300} onChange={(e) => setReason(e.target.value)} data-testid="restrict-reason" />
          </label>
          <button type="submit" className="btn btn-primary" disabled={!name.trim() || restrict.isPending} data-testid="restrict-submit">
            {restrict.isPending ? "Restricting…" : "Restrict schema"}
          </button>
        </form>
      )}
      {error && (
        <div className="banner banner-err" role="alert">
          {errorMessage(error)}
        </div>
      )}
      <Dialog
        title={`Let everyone read ${lifting ?? ""}?`}
        open={lifting !== null}
        onClose={() => setLifting(null)}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setLifting(null)}>
              Cancel
            </button>
            <button
              type="button"
              className="btn btn-primary"
              data-testid="unrestrict-confirm"
              onClick={() => {
                if (lifting) lift.mutate(lifting);
                setLifting(null);
              }}
            >
              Remove restriction
            </button>
          </>
        }
      >
        <p>Viewers and analysts can then read all its tables. You can restrict it again at any time.</p>
      </Dialog>
    </Card>
  );
}

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { Group } from "../api/types";
import { fmtDate } from "../lib/format";
import { Card, Dialog, EmptyState, QueryView } from "./ui";

const members = (g: Group) => `${g.members} ${g.members === 1 ? "member" : "members"}`;

/** The people (ADR-0110) and groups (ADR-0114) a restricted schema is shared with. */
function SharedWith({ schema, people, groups, canEdit, onDone }: { schema: string; people: string[]; groups: Group[]; canEdit: boolean; onDone: () => void }) {
  const [name, setName] = useState("");
  const users = useQuery({ queryKey: ["users"], queryFn: api.users, enabled: canEdit });
  const share = useMutation({
    mutationFn: () => api.shareSchema(schema, name.trim()),
    onSuccess: () => setName(""),
    onSettled: onDone, // a share can be saved without being in force yet
  });
  const stop = useMutation({ mutationFn: (who: string) => api.unshareSchema(schema, who), onSettled: onDone });
  const all = useQuery({ queryKey: ["groups"], queryFn: api.groups, enabled: canEdit });
  const shareGroup = useMutation({ mutationFn: (id: string) => api.shareSchemaWithGroup(schema, id), onSettled: onDone });
  const stopGroup = useMutation({ mutationFn: (id: string) => api.unshareSchemaWithGroup(schema, id), onSettled: onDone });
  const others = (all.data ?? []).filter((g) => !groups.some((x) => x.id === g.id));
  const could = (users.data ?? []).filter((u) => !u.disabled && (u.role === "viewer" || u.role === "analyst") && !people.includes(u.username));
  const error = share.error ?? stop.error ?? shareGroup.error ?? stopGroup.error;
  const nobody = people.length + groups.length === 0;
  if (!canEdit && nobody) return null;
  return (
    <div className="row-wrap small" data-testid={`shared-${schema}`}>
      <span className="muted">{nobody ? "Shared with nobody." : "Shared with"}</span>
      {people.map((who) => (
        <span key={who} className="badge badge-muted" style={{ textTransform: "none" }}>
          {who}
          {canEdit && (
            <button type="button" className="btn btn-ghost btn-xs btn-icon" aria-label={`Stop sharing ${schema} with ${who}`} disabled={stop.isPending} onClick={() => stop.mutate(who)}>
              ×
            </button>
          )}
        </span>
      ))}
      {groups.map((g) => (
        <span key={g.id} className="badge badge-muted" style={{ textTransform: "none" }}>
          group {g.name} ({members(g)})
          {canEdit && (
            <button type="button" className="btn btn-ghost btn-xs btn-icon" aria-label={`Stop sharing ${schema} with the group ${g.name}`} disabled={stopGroup.isPending} onClick={() => stopGroup.mutate(g.id)}>
              ×
            </button>
          )}
        </span>
      ))}
      {canEdit && (
        <form
          className="row-wrap"
          onSubmit={(e) => {
            e.preventDefault();
            if (name.trim()) share.mutate();
          }}
        >
          <input
            list={`people-${schema}`}
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="username"
            aria-label={`Share ${schema} with`}
            data-testid={`share-name-${schema}`}
          />
          <datalist id={`people-${schema}`}>
            {could.map((u) => (
              <option key={u.id} value={u.username} />
            ))}
          </datalist>
          <button type="submit" className="btn btn-sm" disabled={!name.trim() || share.isPending} data-testid={`share-${schema}`}>
            Share
          </button>
        </form>
      )}
      {canEdit && others.length > 0 && (
        <select
          value=""
          onChange={(e) => shareGroup.mutate(e.target.value)}
          disabled={shareGroup.isPending}
          aria-label={`Share ${schema} with a group`}
          data-testid={`share-group-${schema}`}
        >
          <option value="" disabled>
            Share with a group
          </option>
          {others.map((g) => (
            <option key={g.id} value={g.id}>
              {g.name} ({members(g)})
            </option>
          ))}
        </select>
      )}
      {error && (
        <span className="err" role="alert">
          {errorMessage(error)}
        </span>
      )}
    </div>
  );
}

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
        visible. You can share it with chosen viewers and analysts, or with a group from your identity provider, who then read it in the Data Explorer, the SQL editor and metrics.
        The assistant, connected apps, notebooks and dashboards never show it to them. To share a part of it, build a table in another
        schema with a SQL model.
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
                  <SharedWith schema={r.name} people={r.people ?? []} groups={r.groups ?? []} canEdit={canEdit} onDone={done} />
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

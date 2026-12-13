import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useSearchParams } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { Connection, ConnectionKind, ConnectionTestResult } from "../api/types";
import { Icon } from "../components/Icon";
import { IngestPanel } from "../components/Ingest";
import { Card, EmptyState, PageHeader, QueryView } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { fmtDate, fmtRelative } from "../lib/format";
import {
  buildCreatePayload,
  buildPatchPayload,
  CONNECTION_KINDS,
  connectionSummary,
  emptyConnectionForm,
  formFromConnection,
  HTTP_AUTH_TYPES,
  NAME_PATTERN,
  secretApplies,
  secretLabel,
  SSL_MODES,
  type ConnectionForm,
  type HttpAuthType,
} from "../lib/connections";

const ENGINEER_NOTE = "Managing connections and ingesting data requires the engineer role.";

// ---------------------------------------------------------------- form

export function ConnectionFormView({ initial, onDone }: { initial?: Connection; onDone?: (c: Connection) => void }) {
  const qc = useQueryClient();
  const editing = Boolean(initial);
  const [form, setForm] = useState<ConnectionForm>(() => (initial ? formFromConnection(initial) : emptyConnectionForm()));
  const [formError, setFormError] = useState<string | null>(null);
  const set = <K extends keyof ConnectionForm>(k: K, v: ConnectionForm[K]) => setForm((f) => ({ ...f, [k]: v }));

  const save = useMutation({
    mutationFn: (f: ConnectionForm) => (initial ? api.updateConnection(initial.id, buildPatchPayload(f)) : api.createConnection(buildCreatePayload(f))),
    onSuccess: (c) => {
      // The secret is write-only: drop it from local state as soon as the API has it.
      setForm(initial ? { ...formFromConnection(c) } : emptyConnectionForm(form.kind));
      void qc.invalidateQueries({ queryKey: ["connections"] });
      onDone?.(c);
    },
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    setFormError(null);
    save.reset();
    if (!editing && !NAME_PATTERN.test(form.name.trim())) {
      setFormError("Name must start with a lowercase letter and use lowercase letters, digits, - and _ (max 64).");
      return;
    }
    try {
      // Build once here so client-side errors (bad port, malformed header line) show before the request.
      if (initial) buildPatchPayload(form);
      else buildCreatePayload(form);
    } catch (err) {
      setFormError(errorMessage(err));
      return;
    }
    save.mutate(form);
  };
  const error = formError ?? (save.isError ? errorMessage(save.error) : null);
  const isSql = form.kind === "postgres" || form.kind === "mysql";
  const showSecret = secretApplies(form);
  const keepHint = editing && initial?.has_secret ? "Leave blank to keep the stored secret" : undefined;

  return (
    <form className="form" onSubmit={submit} data-testid="connection-form" autoComplete="off">
      <div className="row-wrap">
        <label className="field">
          <span>Name</span>
          <input
            value={form.name}
            onChange={(e) => set("name", e.target.value)}
            required
            maxLength={64}
            disabled={editing}
            placeholder="crm-db"
            className="mono"
            data-testid="connection-name"
          />
        </label>
        <label className="field">
          <span>Kind</span>
          <select value={form.kind} onChange={(e) => set("kind", e.target.value as ConnectionKind)} disabled={editing} data-testid="connection-kind">
            {CONNECTION_KINDS.map((k) => (
              <option key={k} value={k}>
                {k}
              </option>
            ))}
          </select>
        </label>
      </div>
      {editing && <small className="muted">Name and kind cannot be changed.</small>}
      <label className="field">
        <span>Description (optional)</span>
        <input value={form.description} onChange={(e) => set("description", e.target.value)} maxLength={2000} data-testid="connection-description" />
      </label>

      {isSql && (
        <>
          <div className="row-wrap">
            <label className="field">
              <span>Host</span>
              <input value={form.host} onChange={(e) => set("host", e.target.value)} required placeholder="db.internal" data-testid="connection-host" />
            </label>
            <label className="field">
              <span>Port</span>
              <input
                type="number"
                min={1}
                max={65535}
                value={form.port}
                onChange={(e) => set("port", e.target.value)}
                placeholder={form.kind === "postgres" ? "5432" : "3306"}
                data-testid="connection-port"
              />
            </label>
          </div>
          <div className="row-wrap">
            <label className="field">
              <span>Database</span>
              <input value={form.database} onChange={(e) => set("database", e.target.value)} required data-testid="connection-database" />
            </label>
            <label className="field">
              <span>User name</span>
              <input value={form.username} onChange={(e) => set("username", e.target.value)} required data-testid="connection-username" />
            </label>
          </div>
          {form.kind === "postgres" && (
            <label className="field">
              <span>SSL mode</span>
              <select value={form.sslmode} onChange={(e) => set("sslmode", e.target.value)} data-testid="connection-sslmode">
                {SSL_MODES.map((m) => (
                  <option key={m} value={m}>
                    {m || "driver default"}
                  </option>
                ))}
              </select>
            </label>
          )}
        </>
      )}

      {form.kind === "http" && (
        <>
          <label className="field">
            <span>Base URL</span>
            <input
              value={form.baseUrl}
              onChange={(e) => set("baseUrl", e.target.value)}
              required
              placeholder="https://api.example.com/v1"
              className="mono"
              data-testid="connection-base-url"
            />
            <small className="muted">No credentials in the URL; use authentication below.</small>
          </label>
          <label className="field">
            <span>Headers (optional, one “Name: value” per line)</span>
            <textarea
              value={form.headers}
              onChange={(e) => set("headers", e.target.value)}
              rows={2}
              className="mono"
              placeholder="Accept: application/json"
              data-testid="connection-headers"
            />
            <small className="muted">Non-secret headers only; credential-like header names are rejected.</small>
          </label>
          <div className="row-wrap">
            <label className="field">
              <span>Authentication</span>
              <select value={form.authType} onChange={(e) => set("authType", e.target.value as HttpAuthType)} data-testid="connection-auth-type">
                {HTTP_AUTH_TYPES.map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
            </label>
            {form.authType === "api_key" && (
              <>
                <label className="field">
                  <span>Key name</span>
                  <input value={form.authName} onChange={(e) => set("authName", e.target.value)} required placeholder="X-API-Key" data-testid="connection-auth-name" />
                </label>
                <label className="field">
                  <span>Sent in</span>
                  <select value={form.authLocation} onChange={(e) => set("authLocation", e.target.value as "header" | "query")} data-testid="connection-auth-location">
                    <option value="header">header</option>
                    <option value="query">query</option>
                  </select>
                </label>
              </>
            )}
            {form.authType === "basic" && (
              <label className="field">
                <span>User name</span>
                <input value={form.authUsername} onChange={(e) => set("authUsername", e.target.value)} required data-testid="connection-auth-username" />
              </label>
            )}
          </div>
          <label className="field">
            <span>Test path (optional)</span>
            <input value={form.testPath} onChange={(e) => set("testPath", e.target.value)} placeholder="/health" className="mono" data-testid="connection-test-path" />
          </label>
        </>
      )}

      {form.kind === "s3" && (
        <>
          <div className="row-wrap">
            <label className="field">
              <span>Bucket</span>
              <input value={form.bucket} onChange={(e) => set("bucket", e.target.value)} required className="mono" data-testid="connection-bucket" />
            </label>
            <label className="field">
              <span>Region</span>
              <input value={form.region} onChange={(e) => set("region", e.target.value)} data-testid="connection-region" />
            </label>
          </div>
          <label className="field">
            <span>Access key ID</span>
            <input value={form.accessKeyId} onChange={(e) => set("accessKeyId", e.target.value)} required className="mono" data-testid="connection-access-key-id" />
          </label>
          <label className="field">
            <span>Endpoint URL (optional, omit for AWS)</span>
            <input
              value={form.endpointUrl}
              onChange={(e) => set("endpointUrl", e.target.value)}
              placeholder="https://minio.internal:9000"
              className="mono"
              data-testid="connection-endpoint-url"
            />
          </label>
          <label className="field field-check">
            <input type="checkbox" checked={form.pathStyle} onChange={(e) => set("pathStyle", e.target.checked)} data-testid="connection-path-style" />
            <span>Path-style addressing</span>
          </label>
        </>
      )}

      {showSecret && (
        <label className="field">
          <span>{secretLabel(form)}</span>
          <input
            type="password"
            value={form.secret}
            onChange={(e) => set("secret", e.target.value)}
            autoComplete="new-password"
            required={!editing || !initial?.has_secret}
            disabled={form.clearSecret}
            placeholder={keepHint}
            data-testid="connection-secret"
          />
          <small className="muted">Write-only: stored encrypted and never shown again.</small>
        </label>
      )}
      {editing && initial?.has_secret && (
        <label className="field field-check">
          <input type="checkbox" checked={form.clearSecret} onChange={(e) => set("clearSecret", e.target.checked)} data-testid="connection-clear-secret" />
          <span>Remove the stored secret</span>
        </label>
      )}

      {error && (
        <div className="banner banner-err mono-wrap" role="alert" data-testid="connection-error">
          {error}
        </div>
      )}
      {save.isSuccess && (
        <div className="banner banner-ok" role="status" data-testid="connection-saved">
          Connection “{save.data.name}” {editing ? "updated" : "created"}.
        </div>
      )}
      <div className="form-actions">
        {editing && onDone && initial && (
          <button type="button" className="btn" onClick={() => onDone(initial)} data-testid="connection-cancel">
            Cancel
          </button>
        )}
        <button type="submit" className="btn btn-primary" disabled={(!editing && !form.name.trim()) || save.isPending} data-testid="connection-save">
          <Icon name={editing ? "save" : "plus"} /> {save.isPending ? "Saving…" : editing ? "Save changes" : "Create connection"}
        </button>
      </div>
    </form>
  );
}

// ---------------------------------------------------------------- table

function TestResultView({ r }: { r: ConnectionTestResult }) {
  return (
    <div className={`small ${r.ok ? "" : "err"} mono-wrap`} role="status" data-testid="connection-test-result" data-ok={r.ok ? "true" : "false"}>
      <span className={`chip chip-${r.ok ? "ok" : "err"}`}>{r.ok ? "ok" : "error"}</span> {r.message}{" "}
      <span className="muted">({r.elapsed_ms} ms)</span>
    </div>
  );
}

function ConnectionRow({ c, canMutate, editing, onEdit }: { c: Connection; canMutate: boolean; editing: boolean; onEdit: () => void }) {
  const qc = useQueryClient();
  const test = useMutation({ mutationFn: () => api.testConnection(c.id) });
  const remove = useMutation({
    mutationFn: () => api.deleteConnection(c.id),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["connections"] }),
  });
  const err = test.error ?? remove.error;
  const busy = test.isPending || remove.isPending;
  return (
    <tr data-testid="connection-row" data-connection-name={c.name} className={editing ? "row-selected" : undefined}>
      <td>
        <strong className="mono">{c.name}</strong>
        {c.description && <div className="muted small">{c.description}</div>}
        {test.data && <TestResultView r={test.data} />}
        {err && (
          <div className="err small mono-wrap" role="alert" data-testid="connection-row-error">
            {errorMessage(err)}
          </div>
        )}
      </td>
      <td>
        <span className="chip chip-muted" data-testid="connection-kind-value">
          {c.kind}
        </span>
      </td>
      <td className="mono small" data-testid="connection-summary">
        {connectionSummary(c)}
      </td>
      <td>
        <span className={`chip chip-${c.has_secret ? "ok" : "muted"}`} data-testid="connection-has-secret" data-has-secret={c.has_secret ? "true" : "false"}>
          {c.has_secret ? "secret set" : "no secret"}
        </span>
      </td>
      <td title={fmtDate(c.created_at)}>
        {c.created_by}
        <div className="muted small">{fmtRelative(c.created_at)}</div>
      </td>
      <td className="actions">
        {canMutate && (
          <span className="row-wrap">
            <button type="button" className="btn btn-sm" disabled={busy} onClick={() => test.mutate()} data-testid="connection-test" title="Connect with the stored settings">
              {test.isPending ? "Testing…" : "Test"}
            </button>
            <button type="button" className="btn btn-sm" disabled={busy} onClick={onEdit} aria-label={`Edit connection ${c.name}`} data-testid="connection-edit">
              <Icon name="edit" />
            </button>
            <button
              type="button"
              className="btn btn-sm btn-danger"
              disabled={busy}
              aria-label={`Delete connection ${c.name}`}
              onClick={() => {
                if (window.confirm(`Delete connection “${c.name}”?`)) remove.mutate();
              }}
              data-testid="connection-delete"
            >
              <Icon name="trash" />
            </button>
          </span>
        )}
      </td>
    </tr>
  );
}

// ---------------------------------------------------------------- page

export default function ConnectionsPage() {
  const user = useUser();
  const canMutate = hasRole(user, "engineer");
  const [params, setParams] = useSearchParams();
  const ingestOpen = canMutate && params.get("ingest") === "1";
  const [editingId, setEditingId] = useState<string | null>(null);
  const connections = useQuery({ queryKey: ["connections"], queryFn: api.connections });
  const editing = connections.data?.find((c) => c.id === editingId) ?? null;
  const setIngest = (open: boolean) =>
    setParams(
      (p) => {
        const next = new URLSearchParams(p);
        if (open) next.set("ingest", "1");
        else next.delete("ingest");
        return next;
      },
      { replace: true },
    );

  return (
    <div className="page">
      <PageHeader
        title="Connections"
        subtitle="External sources for the ingestion connectors; secrets are encrypted and write-only"
        actions={
          canMutate ? (
            <button type="button" className="btn btn-primary btn-sm" onClick={() => setIngest(!ingestOpen)} aria-expanded={ingestOpen} data-testid="ingest-open">
              <Icon name="upload" /> {ingestOpen ? "Close ingest" : "Ingest data"}
            </button>
          ) : (
            <span className="muted small">{ENGINEER_NOTE}</span>
          )
        }
      />
      {ingestOpen && <IngestPanel connections={connections.data ?? []} onClose={() => setIngest(false)} />}
      <Card title="Connections">
        <QueryView q={connections}>
          {(list) =>
            list.length === 0 ? (
              <EmptyState title="No connections yet">{canMutate ? "Create one to ingest from a database, an API or S3." : ENGINEER_NOTE}</EmptyState>
            ) : (
              <div className="table-scroll">
                <table className="list" data-testid="connections-table">
                  <thead>
                    <tr>
                      <th scope="col">Name</th>
                      <th scope="col">Kind</th>
                      <th scope="col">Settings</th>
                      <th scope="col">Secret</th>
                      <th scope="col">Created by</th>
                      <th scope="col">
                        <span className="sr-only">Actions</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {list.map((c) => (
                      <ConnectionRow
                        key={c.id}
                        c={c}
                        canMutate={canMutate}
                        editing={c.id === editingId}
                        onEdit={() => setEditingId(c.id === editingId ? null : c.id)}
                      />
                    ))}
                  </tbody>
                </table>
              </div>
            )
          }
        </QueryView>
      </Card>
      {canMutate ? (
        <div className="grid-2">
          {editing ? (
            <Card title={`Edit ${editing.name}`} testId="connection-edit-card">
              <ConnectionFormView key={editing.id} initial={editing} onDone={() => setEditingId(null)} />
            </Card>
          ) : (
            <Card title="New connection">
              <ConnectionFormView />
            </Card>
          )}
        </div>
      ) : (
        <p className="muted">{ENGINEER_NOTE}</p>
      )}
    </div>
  );
}

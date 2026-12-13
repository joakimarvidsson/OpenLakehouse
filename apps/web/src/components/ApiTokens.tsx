import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { ApiTokenCreated, Role } from "../api/types";
import { hasRole, useUser } from "../lib/auth";
import { fmtDate, fmtRelative } from "../lib/format";
import { Card, EmptyState, QueryView, StatusChip } from "./ui";

const ROLES: Role[] = ["viewer", "analyst", "engineer", "admin"];
const NAME = /^[a-z][a-z0-9_-]{1,62}$/;

/** The MCP endpoint on this workspace origin (ADR-0025). */
export function mcpUrl(origin: string = window.location.origin): string {
  return `${origin}/api/mcp`;
}

/** Shell command that registers this workspace as an MCP server in Claude Code. */
export function claudeMcpCommand(token: string, origin?: string): string {
  return `claude mcp add --transport http openlakehouse ${mcpUrl(origin)} --header "Authorization: Bearer ${token}"`;
}

function CopyButton({ text, label, testId }: { text: string; label: string; testId?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      className="btn btn-sm"
      data-testid={testId}
      onClick={() => {
        void navigator.clipboard?.writeText(text).then(() => setDone(true));
      }}
    >
      {done ? "Copied" : label}
    </button>
  );
}

/** Shown once after a token is created; the secret lives only in this component's state. */
export function NewTokenNotice({ created, onDismiss }: { created: ApiTokenCreated; onDismiss: () => void }) {
  const cmd = claudeMcpCommand(created.token);
  return (
    <div className="banner banner-ok stack" role="status" data-testid="token-created">
      <strong>
        Token “{created.name}” for {created.service_account} ({created.role}) created. Copy it now: it is not shown again.
      </strong>
      <div className="row-wrap">
        <code className="mono small" data-testid="token-secret" style={{ wordBreak: "break-all" }}>
          {created.token}
        </code>
        <CopyButton text={created.token} label="Copy token" testId="token-copy" />
      </div>
      <div className="small">
        Connect an AI assistant (read-only MCP server). For Claude Code, run this, after trusting the workspace CA
        (<span className="mono">export NODE_EXTRA_CA_CERTS=$(./olh tls-ca)</span>):
      </div>
      <div className="row-wrap">
        <code className="mono small" data-testid="token-mcp-command" style={{ wordBreak: "break-all" }}>
          {cmd}
        </code>
        <CopyButton text={cmd} label="Copy command" />
      </div>
      <div className="form-actions">
        <button type="button" className="btn btn-sm" onClick={onDismiss} data-testid="token-dismiss">
          Done, hide the token
        </button>
      </div>
    </div>
  );
}

function CreateAccountForm() {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const create = useMutation({
    mutationFn: () => api.createServiceAccount({ name: name.trim(), description: description.trim() }),
    onSuccess: () => {
      setName("");
      setDescription("");
      void qc.invalidateQueries({ queryKey: ["service-accounts"] });
    },
  });
  const valid = NAME.test(name.trim());
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (valid) create.mutate();
  };
  return (
    <form className="form" onSubmit={submit} data-testid="create-service-account-form" autoComplete="off">
      <label className="field">
        <span>Name</span>
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="claude-assistant"
          required
          data-testid="service-account-name"
          aria-invalid={name !== "" && !valid}
        />
      </label>
      {name !== "" && !valid && <p className="muted small">Lowercase letters, digits, - and _; starts with a letter.</p>}
      <label className="field">
        <span>Description</span>
        <input value={description} onChange={(e) => setDescription(e.target.value)} maxLength={500} />
      </label>
      {create.isError && (
        <div className="banner banner-err" role="alert">
          {errorMessage(create.error)}
        </div>
      )}
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={!valid || create.isPending} data-testid="service-account-create">
          {create.isPending ? "Creating…" : "Create service account"}
        </button>
      </div>
    </form>
  );
}

function CreateTokenForm({ onCreated }: { onCreated: (t: ApiTokenCreated) => void }) {
  const me = useUser();
  const qc = useQueryClient();
  const accounts = useQuery({ queryKey: ["service-accounts"], queryFn: api.serviceAccounts });
  const active = (accounts.data ?? []).filter((a) => !a.disabled);
  const [accountId, setAccountId] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState<Role>("analyst");
  const [days, setDays] = useState("90");
  const chosen = accountId || active[0]?.id || "";
  const create = useMutation({
    mutationFn: () =>
      api.createApiToken(chosen, { name: name.trim(), role, expires_in_days: days === "never" ? undefined : Number(days) }),
    onSuccess: (t) => {
      setName("");
      onCreated(t);
      void qc.invalidateQueries({ queryKey: ["api-tokens"] });
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (chosen && name.trim()) create.mutate();
  };
  if (active.length === 0) return <EmptyState title="Create a service account first" />;
  return (
    <form className="form" onSubmit={submit} data-testid="create-token-form" autoComplete="off">
      <label className="field">
        <span>Service account</span>
        <select value={chosen} onChange={(e) => setAccountId(e.target.value)} data-testid="token-account">
          {active.map((a) => (
            <option key={a.id} value={a.id}>
              {a.name}
            </option>
          ))}
        </select>
      </label>
      <label className="field">
        <span>Token name</span>
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="mcp" required maxLength={128} data-testid="token-name" />
      </label>
      <label className="field">
        <span>Role</span>
        <select value={role} onChange={(e) => setRole(e.target.value as Role)} data-testid="token-role">
          {ROLES.filter((r) => hasRole(me, r)).map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
        </select>
      </label>
      <label className="field">
        <span>Expires</span>
        <select value={days} onChange={(e) => setDays(e.target.value)} data-testid="token-expiry">
          {["7", "30", "90", "365"].map((d) => (
            <option key={d} value={d}>
              in {d} days
            </option>
          ))}
          <option value="never">never</option>
        </select>
      </label>
      <p className="muted small">A token never carries a role above yours. Analyst is enough for read-only SQL and the MCP server.</p>
      {create.isError && (
        <div className="banner banner-err" role="alert">
          {errorMessage(create.error)}
        </div>
      )}
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={!name.trim() || create.isPending} data-testid="token-create">
          {create.isPending ? "Creating…" : "Create token"}
        </button>
      </div>
    </form>
  );
}

export function ApiTokensTab() {
  const qc = useQueryClient();
  const [created, setCreated] = useState<ApiTokenCreated | null>(null);
  const accounts = useQuery({ queryKey: ["service-accounts"], queryFn: api.serviceAccounts });
  const tokens = useQuery({ queryKey: ["api-tokens"], queryFn: api.apiTokens });
  const revoke = useMutation({
    mutationFn: api.revokeApiToken,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["api-tokens"] }),
  });
  const disable = useMutation({
    mutationFn: api.disableServiceAccount,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["service-accounts"] });
      void qc.invalidateQueries({ queryKey: ["api-tokens"] });
    },
  });
  const err = revoke.error ?? disable.error;
  return (
    <div className="stack">
      {created && <NewTokenNotice created={created} onDismiss={() => setCreated(null)} />}
      {err && (
        <div className="banner banner-err" role="alert">
          {errorMessage(err)}
        </div>
      )}
      <div className="grid-2">
        <Card title="API tokens" className="span-2-lg">
          <QueryView q={tokens}>
            {(list) =>
              list.length === 0 ? (
                <EmptyState title="No tokens yet">Tokens let scripts, CI and AI assistants call the API without a password.</EmptyState>
              ) : (
                <div className="table-scroll">
                  <table className="list" data-testid="tokens-table">
                    <thead>
                      <tr>
                        <th scope="col">Token</th>
                        <th scope="col">Role</th>
                        <th scope="col">Status</th>
                        <th scope="col">Expires</th>
                        <th scope="col">Last used</th>
                        <th scope="col">
                          <span className="sr-only">Actions</span>
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {list.map((t) => (
                        <tr key={t.id} data-testid={`token-row-${t.id}`}>
                          <td>
                            <strong>{t.name}</strong>
                            <div className="muted small">
                              {t.service_account} · by @{t.created_by}
                            </div>
                          </td>
                          <td>{t.role}</td>
                          <td>
                            <StatusChip status={t.status} />
                          </td>
                          <td>{t.expires_at ? fmtDate(t.expires_at) : "never"}</td>
                          <td>{t.last_used_at ? fmtRelative(t.last_used_at) : "never"}</td>
                          <td className="actions">
                            {t.status === "active" && (
                              <button
                                type="button"
                                className="btn btn-sm btn-danger"
                                disabled={revoke.isPending}
                                onClick={() => revoke.mutate(t.id)}
                                data-testid={`token-revoke-${t.id}`}
                              >
                                Revoke
                              </button>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )
            }
          </QueryView>
        </Card>
        <Card title="Create token">
          <CreateTokenForm onCreated={setCreated} />
        </Card>
      </div>
      <div className="grid-2">
        <Card title="Service accounts" className="span-2-lg">
          <QueryView q={accounts}>
            {(list) =>
              list.length === 0 ? (
                <EmptyState title="No service accounts" />
              ) : (
                <div className="table-scroll">
                  <table className="list" data-testid="service-accounts-table">
                    <thead>
                      <tr>
                        <th scope="col">Account</th>
                        <th scope="col">Owner</th>
                        <th scope="col">Status</th>
                        <th scope="col">Created</th>
                        <th scope="col">
                          <span className="sr-only">Actions</span>
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {list.map((a) => (
                        <tr key={a.id}>
                          <td>
                            <strong>{a.name}</strong>
                            {a.description && <div className="muted small">{a.description}</div>}
                          </td>
                          <td>@{a.owner}</td>
                          <td>
                            <StatusChip status={a.disabled ? "disabled" : "active"} />
                          </td>
                          <td>{fmtDate(a.created_at)}</td>
                          <td className="actions">
                            {!a.disabled && (
                              <button
                                type="button"
                                className="btn btn-sm btn-danger"
                                disabled={disable.isPending}
                                title="Disables the account and revokes all its tokens"
                                onClick={() => disable.mutate(a.id)}
                              >
                                Disable
                              </button>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )
            }
          </QueryView>
        </Card>
        <Card title="New service account">
          <CreateAccountForm />
        </Card>
      </div>
    </div>
  );
}

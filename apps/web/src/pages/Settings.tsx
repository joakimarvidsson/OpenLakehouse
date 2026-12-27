import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState, type FormEvent } from "react";
import { useSearchParams } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { Role, User } from "../api/types";
import { ApiTokensTab } from "../components/ApiTokens";
import { ConnectedAppsTab } from "../components/ConnectedApps";
import { useCapabilities } from "../components/Capability";
import { ServiceList } from "../components/Health";
import { NotifyTargets } from "../components/NotifyTargets";
import { RestrictedSchemas } from "../components/RestrictedSchemas";
import { Card, EmptyState, KeyValues, LayerBadge, PageHeader, QueryView, StatusChip, Tabs } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { fmtDate, fmtRelative } from "../lib/format";

const ROLES: Role[] = ["viewer", "analyst", "engineer", "admin"];

function CreateUserForm() {
  const qc = useQueryClient();
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<Role>("analyst");
  const create = useMutation({
    mutationFn: () => api.createUser({ username: username.trim(), password, role, display_name: displayName.trim() || undefined }),
    onSuccess: () => {
      setUsername("");
      setDisplayName("");
      setPassword("");
      void qc.invalidateQueries({ queryKey: ["users"] });
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (username.trim() && password) create.mutate();
  };
  return (
    <form className="form" onSubmit={submit} data-testid="create-user-form" autoComplete="off">
      <label className="field">
        <span>Username</span>
        <input value={username} onChange={(e) => setUsername(e.target.value)} required data-testid="new-user-username" autoComplete="off" />
      </label>
      <label className="field">
        <span>Display name</span>
        <input value={displayName} onChange={(e) => setDisplayName(e.target.value)} />
      </label>
      <label className="field">
        <span>Initial password</span>
        <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required autoComplete="new-password" data-testid="new-user-password" />
      </label>
      <label className="field">
        <span>Role</span>
        <select value={role} onChange={(e) => setRole(e.target.value as Role)} data-testid="new-user-role">
          {ROLES.map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
        </select>
      </label>
      {create.isError && (
        <div className="banner banner-err" role="alert">
          {errorMessage(create.error)}
        </div>
      )}
      {create.isSuccess && (
        <div className="banner banner-ok" role="status">
          User “{create.data.username}” created.
        </div>
      )}
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={!username.trim() || !password || create.isPending} data-testid="new-user-create">
          {create.isPending ? "Creating…" : "Create user"}
        </button>
      </div>
    </form>
  );
}

function UsersTab({ me }: { me: User }) {
  const qc = useQueryClient();
  const users = useQuery({ queryKey: ["users"], queryFn: api.users });
  const update = useMutation({
    mutationFn: ({ id, body }: { id: User["id"]; body: { role?: Role; disabled?: boolean } }) => api.updateUser(id, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["users"] }),
  });
  return (
    <div className="grid-2">
      <Card title="Users & roles" className="span-2-lg">
        {update.isError && (
          <div className="banner banner-err" role="alert">
            {errorMessage(update.error)}
          </div>
        )}
        <QueryView q={users}>
          {(list) =>
            list.length === 0 ? (
              <EmptyState title="No users" />
            ) : (
              <div className="table-scroll">
                <table className="list" data-testid="users-table">
                  <thead>
                    <tr>
                      <th scope="col">User</th>
                      <th scope="col">Role</th>
                      <th scope="col">Status</th>
                      <th scope="col">Created</th>
                      <th scope="col">
                        <span className="sr-only">Actions</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {list.map((u) => {
                      const self = String(u.id) === String(me.id);
                      const sso = u.auth_source === "oidc";
                      return (
                        <tr key={u.id}>
                          <td>
                            <strong>{u.display_name || u.username}</strong>
                            <div className="muted small">
                              @{u.username}
                              {sso && " · single sign-on"}
                            </div>
                          </td>
                          <td>
                            <select
                              value={u.role}
                              aria-label={`Role for ${u.username}`}
                              disabled={self || sso || update.isPending}
                              title={
                                self
                                  ? "You cannot change your own role"
                                  : sso
                                    ? "Set by the identity provider's groups at each sign-in"
                                    : undefined
                              }
                              onChange={(e) => update.mutate({ id: u.id, body: { role: e.target.value as Role } })}
                            >
                              {ROLES.map((r) => (
                                <option key={r} value={r}>
                                  {r}
                                </option>
                              ))}
                            </select>
                          </td>
                          <td>
                            <StatusChip status={u.disabled ? "disabled" : "active"} />
                          </td>
                          <td>{fmtDate(u.created_at)}</td>
                          <td className="actions">
                            <button
                              type="button"
                              className={`btn btn-sm${u.disabled ? "" : " btn-danger"}`}
                              disabled={self || update.isPending}
                              onClick={() => update.mutate({ id: u.id, body: { disabled: !u.disabled } })}
                            >
                              {u.disabled ? "Enable" : "Disable"}
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )
          }
        </QueryView>
      </Card>
      <Card title="Create user">
        <CreateUserForm />
      </Card>
    </div>
  );
}

function AuditTab() {
  const [limit, setLimit] = useState(100);
  const [filter, setFilter] = useState("");
  const q = useQuery({ queryKey: ["audit", limit], queryFn: () => api.audit(limit), refetchInterval: 15_000 });
  return (
    <Card
      title="Audit log"
      actions={
        <div className="row-wrap">
          <input type="search" placeholder="Filter" aria-label="Filter audit log" value={filter} onChange={(e) => setFilter(e.target.value)} />
          <select value={limit} onChange={(e) => setLimit(Number(e.target.value))} aria-label="Entries">
            {[100, 250, 500].map((n) => (
              <option key={n} value={n}>
                last {n}
              </option>
            ))}
          </select>
        </div>
      }
    >
      <QueryView q={q}>
        {(items) => {
          const f = filter.toLowerCase();
          const rows = f ? items.filter((a) => `${a.username} ${a.action} ${a.resource} ${a.outcome} ${a.detail}`.toLowerCase().includes(f)) : items;
          return rows.length === 0 ? (
            <EmptyState title="No audit entries" />
          ) : (
            <div className="table-scroll">
              <table className="list" data-testid="audit-table">
                <thead>
                  <tr>
                    <th scope="col">Time</th>
                    <th scope="col">User</th>
                    <th scope="col">Action</th>
                    <th scope="col">Resource</th>
                    <th scope="col">Outcome</th>
                    <th scope="col">Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((a) => (
                    <tr key={a.id}>
                      <td title={a.at}>{fmtDate(a.at)}</td>
                      <td>{a.username ?? "—"}</td>
                      <td className="mono">{a.action}</td>
                      <td className="mono small">{a.resource ?? "—"}</td>
                      <td>
                        <StatusChip status={a.outcome} />
                      </td>
                      <td className="small">{a.detail ?? ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        }}
      </QueryView>
    </Card>
  );
}

function HealthTab() {
  const q = useQuery({ queryKey: ["health"], queryFn: api.health, refetchInterval: 15_000 });
  return (
    <Card title="System health" actions={q.data && <StatusChip status={q.data.status} />}>
      <QueryView q={q}>{(h) => <ServiceList services={h.services} />}</QueryView>
      {q.dataUpdatedAt > 0 && <p className="muted small">Checked {fmtRelative(new Date(q.dataUpdatedAt).toISOString())}</p>}
    </Card>
  );
}

function CapabilitiesTab() {
  const q = useCapabilities();
  const [status, setStatus] = useState("all");
  return (
    <Card
      title="Capabilities matrix"
      actions={
        <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Filter by status">
          <option value="all">All statuses</option>
          <option value="implemented">Implemented</option>
          <option value="partial">Partial</option>
          <option value="planned">Planned</option>
          <option value="unsupported">Unsupported</option>
        </select>
      }
    >
      <QueryView q={q}>
        {(caps) => {
          const rows = caps.filter((c) => status === "all" || c.status === status);
          const counts = caps.reduce<Record<string, number>>((m, c) => ({ ...m, [c.status]: (m[c.status] ?? 0) + 1 }), {});
          return (
            <div className="stack">
              <div className="row-wrap">
                {Object.entries(counts).map(([s, n]) => (
                  <span key={s} className="row-wrap">
                    <StatusChip status={s} /> <span className="muted">{n}</span>
                  </span>
                ))}
              </div>
              <div className="table-scroll">
                <table className="list" data-testid="capabilities-table">
                  <thead>
                    <tr>
                      <th scope="col">Area</th>
                      <th scope="col">Feature</th>
                      <th scope="col">Status</th>
                      <th scope="col">Milestone</th>
                      <th scope="col">Note</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((c) => (
                      <tr key={`${c.area}/${c.feature}`}>
                        <td>{c.area}</td>
                        <td>{c.feature}</td>
                        <td>
                          <StatusChip status={c.status} />
                        </td>
                        <td>{c.milestone ?? "—"}</td>
                        <td className="muted small">{c.note ?? ""}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          );
        }}
      </QueryView>
    </Card>
  );
}

function CatalogsTab({ isAdmin, isEngineer }: { isAdmin: boolean; isEngineer: boolean }) {
  const schema = useQuery({ queryKey: ["sql-schema", "prod"], queryFn: () => api.sqlSchema(), staleTime: 60_000 });
  const nss = useQuery({ queryKey: ["namespaces", "prod"], queryFn: () => api.namespaces() });
  const byLayer = useMemo(() => {
    const m = new Map<string, number>();
    for (const n of nss.data ?? []) m.set(n.layer, (m.get(n.layer) ?? 0) + 1);
    return [...m.entries()];
  }, [nss.data]);
  return (
    <div className="grid-2">
      <Card title="Lakehouse catalog">
        <QueryView q={schema}>
          {(s) => (
            <KeyValues
              items={[
                ["Catalog name", <span className="mono">{s.catalog}</span>],
                ["Format", "Apache Iceberg (REST catalog)"],
                ["Tables", String(s.tables.length)],
                ["SQL addressing", <span className="mono">{s.catalog}.&lt;namespace&gt;.&lt;table&gt;</span>],
              ]}
            />
          )}
        </QueryView>
      </Card>
      <Card title="Namespaces by layer">
        <QueryView q={nss}>
          {() =>
            byLayer.length === 0 ? (
              <EmptyState title="No namespaces" />
            ) : (
              <KeyValues items={byLayer.map(([l, n]) => [<LayerBadge layer={l} />, `${n} namespace${n === 1 ? "" : "s"}`])} />
            )
          }
        </QueryView>
        <p className="muted small">Namespace prefixes: brz_ (bronze), slv_ (silver), gld_ (gold), plt_ (platform), sbx_ (sandbox).</p>
      </Card>
      {isEngineer && <RestrictedSchemas canEdit={isAdmin} />}
    </div>
  );
}

export default function SettingsPage() {
  const me = useUser();
  const isAdmin = hasRole(me, "admin");
  const isEngineer = hasRole(me, "engineer");
  const [params, setParams] = useSearchParams();
  const tabs = [
    ...(isAdmin
      ? [
          { id: "users", label: "Users & roles" },
          { id: "audit", label: "Audit log" },
          { id: "notifications", label: "Notifications" },
        ]
      : []),
    ...(isEngineer ? [{ id: "tokens", label: "API tokens" }] : []),
    { id: "apps", label: "Connected apps" },
    { id: "health", label: "System health" },
    { id: "capabilities", label: "Capabilities" },
    { id: "catalogs", label: "Catalogs" },
  ];
  const requested = params.get("tab");
  const tab = tabs.some((t) => t.id === requested) ? requested! : tabs[0]!.id;
  return (
    <div className="page">
      <PageHeader title="Settings" subtitle={isAdmin ? "Administration and platform status" : "Platform status (administration requires the admin role)"} />
      <Tabs tabs={tabs} active={tab} onChange={(id) => setParams({ tab: id }, { replace: true })} testIdPrefix="settings-tab" />
      <div role="tabpanel" className="tabpanel">
        {tab === "users" && isAdmin && <UsersTab me={me} />}
        {tab === "audit" && isAdmin && <AuditTab />}
        {tab === "notifications" && isAdmin && <NotifyTargets />}
        {tab === "tokens" && isEngineer && <ApiTokensTab />}
        {tab === "apps" && <ConnectedAppsTab />}
        {tab === "health" && <HealthTab />}
        {tab === "capabilities" && <CapabilitiesTab />}
        {tab === "catalogs" && <CatalogsTab isAdmin={isAdmin} isEngineer={isEngineer} />}
      </div>
    </div>
  );
}

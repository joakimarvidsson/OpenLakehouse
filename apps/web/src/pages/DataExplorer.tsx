import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { Namespace, TableDetail } from "../api/types";
import { CapabilityGate } from "../components/Capability";
import { AiColumnsDialog } from "../components/AiColumns";
import { ColumnChanges } from "../components/ColumnChanges";
import { ColumnLineageCard } from "../components/ColumnLineageCard";
import { FlowGraph } from "../components/FlowGraph";
import { Icon } from "../components/Icon";
import { ResultTable } from "../components/ResultTable";
import { RowSearch } from "../components/RowSearch";
import { TableJoins } from "../components/TableJoins";
import { TableMetrics } from "../components/TableMetrics";
import { TableUses } from "../components/TableUses";
import {
  Card,
  Dialog,
  EmptyState,
  ErrorState,
  KeyValues,
  LayerBadge,
  PageHeader,
  QueryView,
  Skeleton,
  StatusChip,
  Tabs,
} from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { PROD, useCatalogEnv } from "../lib/environment";
import { fmtBytes, fmtCell, fmtDate, fmtNumber, fmtRelative } from "../lib/format";

const LAYER_ORDER = ["bronze", "silver", "gold", "platform", "sandbox", "other"];
const LAYER_TITLE: Record<string, string> = {
  bronze: "Bronze",
  silver: "Silver",
  gold: "Gold",
  platform: "Platform",
  sandbox: "Sandbox",
  other: "Other",
};
const PREFIXES = ["brz_", "slv_", "gld_", "plt_", "sbx_"];

const tableHref = (ns: string, t: string, tab?: string) =>
  `/data/${encodeURIComponent(ns)}/${encodeURIComponent(t)}${tab ? `?tab=${tab}` : ""}`;

function groupByLayer(nss: Namespace[]): [string, Namespace[]][] {
  const groups = new Map<string, Namespace[]>();
  for (const n of nss) {
    const l = LAYER_ORDER.includes(n.layer) ? n.layer : "other";
    groups.set(l, [...(groups.get(l) ?? []), n]);
  }
  return LAYER_ORDER.filter((l) => groups.has(l)).map((l) => [l, groups.get(l)!.sort((a, b) => a.name.localeCompare(b.name))]);
}

function NamespaceTables({ ns, activeTable }: { ns: string; activeTable?: string }) {
  const { env } = useCatalogEnv();
  const q = useQuery({ queryKey: ["tables", ns, env], queryFn: () => api.tables(ns, env) });
  if (q.isPending) return <div className="tree-msg muted">Loading…</div>;
  if (q.isError) return <div className="tree-msg err">{errorMessage(q.error)}</div>;
  if (q.data.length === 0) return <div className="tree-msg muted">No tables</div>;
  return (
    <ul className="tree-children" role="group">
      {q.data.map((t) => (
        <li key={t.name}>
          <Link
            to={tableHref(ns, t.name)}
            className={`tree-leaf${activeTable === t.name ? " active" : ""}`}
            data-testid="tree-table"
            aria-current={activeTable === t.name ? "page" : undefined}
          >
            <Icon name="table" size={14} />
            <span>{t.name}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function CatalogTree({ activeNs, activeTable }: { activeNs?: string; activeTable?: string }) {
  const { env } = useCatalogEnv();
  const nss = useQuery({ queryKey: ["namespaces", env], queryFn: () => api.namespaces(env) });
  const [open, setOpen] = useState<Set<string>>(() => new Set(activeNs ? [activeNs] : []));
  const [filter, setFilter] = useState("");
  useEffect(() => {
    if (activeNs) setOpen((s) => (s.has(activeNs) ? s : new Set(s).add(activeNs)));
  }, [activeNs]);
  const toggle = (n: string) =>
    setOpen((s) => {
      const next = new Set(s);
      if (next.has(n)) next.delete(n);
      else next.add(n);
      return next;
    });

  return (
    <nav className="tree" aria-label="Catalog" data-testid="catalog-tree">
      <input
        type="search"
        className="tree-filter"
        placeholder="Filter namespaces"
        aria-label="Filter namespaces"
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
      />
      <QueryView q={nss} lines={6}>
        {(list) => {
          const filtered = list.filter((n) => n.name.toLowerCase().includes(filter.toLowerCase()));
          if (list.length === 0) return <EmptyState title="No namespaces" />;
          return groupByLayer(filtered).map(([layer, items]) => (
            <div key={layer} className="tree-group">
              <div className="tree-group-head">
                <LayerBadge layer={layer} />
                <span className="muted">{items.length}</span>
              </div>
              <ul className="tree-root" role="tree">
                {items.map((n) => (
                  <li key={n.name} role="treeitem" aria-expanded={open.has(n.name)}>
                    <button
                      type="button"
                      className={`tree-node${activeNs === n.name ? " active" : ""}`}
                      onClick={() => toggle(n.name)}
                      data-testid="tree-namespace"
                    >
                      <Icon name="chevron" size={12} className={`chev${open.has(n.name) ? " chev-open" : ""}`} />
                      <span>{n.name}</span>
                      {n.restricted && (
                        <span className="muted small" title="Only engineers and admins can read its tables">
                          restricted
                        </span>
                      )}
                    </button>
                    {open.has(n.name) && <NamespaceTables ns={n.name} activeTable={activeNs === n.name ? activeTable : undefined} />}
                  </li>
                ))}
              </ul>
            </div>
          ));
        }}
      </QueryView>
    </nav>
  );
}

function CreateNamespaceDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const { env } = useCatalogEnv();
  const [name, setName] = useState("");
  const [props, setProps] = useState("");
  const valid = PREFIXES.some((p) => name.startsWith(p) && name.length > p.length) && /^[a-z0-9_]+$/.test(name);
  const create = useMutation({
    mutationFn: () => {
      const properties: Record<string, string> = {};
      for (const line of props.split("\n")) {
        const idx = line.indexOf("=");
        if (idx > 0) properties[line.slice(0, idx).trim()] = line.slice(idx + 1).trim();
      }
      return api.createNamespace({ name, properties: Object.keys(properties).length ? properties : undefined }, env);
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["namespaces"] });
      setName("");
      setProps("");
      onClose();
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (valid) create.mutate();
  };
  return (
    <Dialog
      title="Create namespace"
      open={open}
      onClose={onClose}
      testId="create-namespace-dialog"
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" form="ns-form" className="btn btn-primary" disabled={!valid || create.isPending} data-testid="namespace-create">
            {create.isPending ? "Creating…" : "Create"}
          </button>
        </>
      }
    >
      <form id="ns-form" className="form" onSubmit={submit}>
        <label className="field">
          <span>Name</span>
          <input
            value={name}
            onChange={(e) => setName(e.target.value.toLowerCase())}
            placeholder="slv_sales"
            data-testid="namespace-name"
            aria-invalid={name !== "" && !valid}
          />
          <small className={name && !valid ? "err" : "muted"}>
            Must start with a layer prefix: {PREFIXES.join(", ")} (bronze, silver, gold, platform, sandbox). Lowercase letters, digits and
            underscores only.
          </small>
        </label>
        <label className="field">
          <span>Properties (optional, one key=value per line)</span>
          <textarea rows={3} value={props} onChange={(e) => setProps(e.target.value)} placeholder="owner=data-team" />
        </label>
        {create.isError && (
          <div className="banner banner-err" role="alert">
            {errorMessage(create.error)}
          </div>
        )}
      </form>
    </Dialog>
  );
}

function OverviewTab({ t }: { t: TableDetail }) {
  return (
    <div className="grid-2">
      <Card title="Table">
        <KeyValues
          items={[
            ["Location", <span className="mono wrap">{t.location}</span>],
            ["Format version", `Iceberg v${t.format_version}`],
            ["Table UUID", <span className="mono">{t.table_uuid}</span>],
            ["Current snapshot", <span className="mono">{t.current_snapshot_id ?? "—"}</span>],
            ["Last updated", `${fmtDate(t.last_updated)} (${fmtRelative(t.last_updated)})`],
            ["Records", fmtNumber(t.total_records)],
            ["Data files", fmtNumber(t.total_files)],
            ["Size", fmtBytes(t.total_size_bytes)],
            ["Snapshots", fmtNumber(t.snapshots.length)],
            [
              "Partitioning",
              t.partition_spec.length ? t.partition_spec.map((p) => `${p.transform}(${p.source})`).join(", ") : "Unpartitioned",
            ],
          ]}
        />
      </Card>
      <Card title="Properties">
        {Object.keys(t.properties).length === 0 ? (
          <EmptyState title="No properties" />
        ) : (
          <KeyValues items={Object.entries(t.properties).sort(([a], [b]) => a.localeCompare(b)).map(([k, v]) => [<span className="mono">{k}</span>, <span className="mono wrap">{v}</span>])} />
        )}
      </Card>
    </div>
  );
}

type DocsDraft = {
  comment: string;
  columns: Record<string, string>;
  via?: string;
};

export function SchemaTab({ t }: { t: TableDetail }) {
  const { env } = useCatalogEnv();
  const user = useUser();
  const qc = useQueryClient();
  const canSave = hasRole(user, "engineer");
  const [draft, setDraft] = useState<DocsDraft | null>(null);
  const current = (): DocsDraft => ({
    comment: t.properties.comment ?? "",
    columns: Object.fromEntries(t.schema.map((c) => [c.name, c.doc ?? ""])),
  });
  const suggest = useMutation({
    mutationFn: () => api.describeTable(`${t.namespace}.${t.name}`, env),
    onSuccess: (d) =>
      setDraft({
        comment: d.comment.suggested || d.comment.current,
        columns: Object.fromEntries(
          d.columns.map((c) => [c.name, c.suggested || c.current]),
        ),
        via: `${d.model} via ${d.provider}`,
      }),
  });
  const save = useMutation({
    mutationFn: (d: DocsDraft) =>
      api.setTableDocs(
        t.namespace,
        t.name,
        { comment: d.comment, columns: d.columns },
        env,
      ),
    onSuccess: (updated) => {
      qc.setQueryData(["table", t.namespace, t.name, env], updated);
      setDraft(null);
    },
  });
  const setCol = (name: string, v: string) =>
    setDraft((d) => (d ? { ...d, columns: { ...d.columns, [name]: v } } : d));

  return (
    <div className="stack">
      <div className="toolbar">
        {draft ? (
          <>
            {canSave ? (
              <button
                type="button"
                className="btn primary"
                onClick={() => save.mutate(draft)}
                disabled={save.isPending}
                data-testid="docs-save"
              >
                {save.isPending ? "Saving…" : "Save descriptions"}
              </button>
            ) : (
              <span className="muted small" data-testid="docs-readonly">
                Only data engineers can save descriptions. Copy what you need,
                or ask one to save it.
              </span>
            )}
            <button
              type="button"
              className="btn"
              onClick={() => setDraft(null)}
              data-testid="docs-discard"
            >
              Discard
            </button>
            {draft.via && (
              <span className="muted small" data-testid="docs-via">
                Draft by {draft.via}. Review before saving.
              </span>
            )}
          </>
        ) : (
          <>
            <button
              type="button"
              className="btn"
              onClick={() => suggest.mutate()}
              disabled={suggest.isPending}
              data-testid="describe-table"
              title="Drafts descriptions from column names and types. No table rows are sent."
            >
              <Icon name="chat" />{" "}
              {suggest.isPending ? "Drafting…" : "Suggest descriptions"}
            </button>
            {canSave && (
              <button
                type="button"
                className="btn"
                onClick={() => setDraft(current())}
                data-testid="docs-edit"
              >
                Edit descriptions
              </button>
            )}
          </>
        )}
      </div>
      {suggest.isError && (
        <p className="error" role="alert" data-testid="describe-error">
          {errorMessage(suggest.error)}
        </p>
      )}
      {save.isError && (
        <p className="error" role="alert">
          {errorMessage(save.error)}
        </p>
      )}
      {draft ? (
        <label className="field">
          <span>Table description</span>
          <textarea
            rows={2}
            maxLength={1000}
            value={draft.comment}
            onChange={(e) => setDraft({ ...draft, comment: e.target.value })}
            data-testid="docs-comment"
          />
        </label>
      ) : (
        t.properties.comment && (
          <p data-testid="table-comment">{t.properties.comment}</p>
        )
      )}
      <div className="table-scroll">
        <table className="list" data-testid="schema-table">
          <thead>
            <tr>
              <th scope="col" className="num">
                ID
              </th>
              <th scope="col">Column</th>
              <th scope="col">Type</th>
              <th scope="col">Required</th>
              <th scope="col">Description</th>
            </tr>
          </thead>
          <tbody>
            {t.schema.map((c) => (
              <tr key={c.id}>
                <td className="num muted">{c.id}</td>
                <td className="mono">{c.name}</td>
                <td className="mono">{c.type}</td>
                <td>{c.required ? "yes" : "no"}</td>
                <td>
                  {draft ? (
                    <input
                      aria-label={`Description of ${c.name}`}
                      maxLength={500}
                      value={draft.columns[c.name] ?? ""}
                      onChange={(e) => setCol(c.name, e.target.value)}
                      data-testid={`docs-col-${c.name}`}
                    />
                  ) : (
                    (c.doc ?? <span className="muted">—</span>)
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function PreviewTab({ t, snapshot, setSnapshot }: { t: TableDetail; snapshot: string; setSnapshot: (s: string) => void }) {
  const { env } = useCatalogEnv();
  const q = useQuery({
    queryKey: ["preview", t.namespace, t.name, snapshot, env],
    queryFn: () => api.preview(t.namespace, t.name, snapshot || null, 100, env),
  });
  const snaps = [...t.snapshots].sort((a, b) => b.timestamp.localeCompare(a.timestamp));
  return (
    <div className="stack">
      <div className="toolbar">
        <label className="inline-field">
          <span>Snapshot</span>
          <select value={snapshot} onChange={(e) => setSnapshot(e.target.value)} data-testid="snapshot-select">
            <option value="">Current{t.current_snapshot_id != null ? ` (${t.current_snapshot_id})` : ""}</option>
            {snaps.map((s) => (
              <option key={String(s.snapshot_id)} value={String(s.snapshot_id)}>
                {s.snapshot_id} · {s.operation ?? "?"} · {fmtDate(s.timestamp)}
              </option>
            ))}
          </select>
        </label>
        {snapshot && <span className="chip chip-info">Time travel</span>}
        {q.data && <span className="muted">{fmtNumber(q.data.row_count)} rows</span>}
      </div>
      {!snapshot && t.schema.some((c) => c.type === "string") && <RowSearch key={`${env}.${t.namespace}.${t.name}`} ns={t.namespace} table={t.name} />}
      <QueryView q={q} lines={8}>
        {(rs) => <ResultTable columns={rs.columns} rows={rs.rows} testId="preview-table" />}
      </QueryView>
    </div>
  );
}

function SnapshotsTab({ t, onPreview }: { t: TableDetail; onPreview: (id: string) => void }) {
  const snaps = [...t.snapshots].sort((a, b) => b.timestamp.localeCompare(a.timestamp));
  if (snaps.length === 0) return <EmptyState title="No snapshots" />;
  return (
    <div className="table-scroll">
      <table className="list" data-testid="snapshots-table">
        <thead>
          <tr>
            <th scope="col">Snapshot</th>
            <th scope="col">Committed</th>
            <th scope="col">Operation</th>
            <th scope="col">Summary</th>
            <th scope="col">
              <span className="sr-only">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {snaps.map((s) => (
            <tr key={String(s.snapshot_id)}>
              <td className="mono">
                {s.snapshot_id}
                {String(s.snapshot_id) === String(t.current_snapshot_id) && <span className="chip chip-ok ml">current</span>}
                {s.parent_id != null && <div className="muted small">parent {s.parent_id}</div>}
              </td>
              <td title={s.timestamp}>{fmtDate(s.timestamp)}</td>
              <td>{s.operation ?? "—"}</td>
              <td className="small">
                {Object.entries(s.summary)
                  .filter(([k]) => /added|deleted|total-records|total-data-files|records/.test(k))
                  .slice(0, 6)
                  .map(([k, v]) => (
                    <span key={k} className="summary-pair">
                      {k}=<strong>{v}</strong>
                    </span>
                  ))}
              </td>
              <td className="actions">
                <button type="button" className="btn btn-sm" onClick={() => onPreview(String(s.snapshot_id))}>
                  Preview
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function fmtMean(v: number | string | null | undefined): string {
  if (v === null || v === undefined || v === "") return "—";
  const n = typeof v === "number" ? v : Number(v);
  // The API returns means as strings (dates average to timestamps); format numerics only.
  return Number.isFinite(n) ? n.toLocaleString(undefined, { maximumFractionDigits: 4 }) : String(v);
}

function ProfileTab({ t }: { t: TableDetail }) {
  const { env } = useCatalogEnv();
  const q = useQuery({ queryKey: ["profile", t.namespace, t.name, env], queryFn: () => api.profile(t.namespace, t.name, env), staleTime: 60_000 });
  return (
    <QueryView q={q} lines={6}>
      {(p) => (
        <div className="stack">
          <p className="muted">Profiled {fmtNumber(p.row_count)} rows.</p>
          <div className="table-scroll">
            <table className="list" data-testid="profile-table">
              <thead>
                <tr>
                  <th scope="col">Column</th>
                  <th scope="col">Type</th>
                  <th scope="col" className="num">
                    Nulls
                  </th>
                  <th scope="col" className="num">
                    Distinct (approx.)
                  </th>
                  <th scope="col">Min</th>
                  <th scope="col">Max</th>
                  <th scope="col" className="num">
                    Mean
                  </th>
                </tr>
              </thead>
              <tbody>
                {p.columns.map((c) => (
                  <tr key={c.name}>
                    <td className="mono">{c.name}</td>
                    <td className="mono muted">{c.type}</td>
                    <td className="num tabular">
                      {fmtNumber(c.null_count)}
                      {p.row_count > 0 && c.null_count != null && <span className="muted"> ({((c.null_count / p.row_count) * 100).toFixed(1)}%)</span>}
                    </td>
                    <td className="num tabular">{fmtNumber(c.distinct_approx)}</td>
                    <td className="mono trunc">{c.min === null || c.min === undefined ? "—" : fmtCell(c.min)}</td>
                    <td className="mono trunc">{c.max === null || c.max === undefined ? "—" : fmtCell(c.max)}</td>
                    <td className="num tabular">{fmtMean(c.mean)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </QueryView>
  );
}

function QualityTab({ t }: { t: TableDetail }) {
  const { env } = useCatalogEnv();
  const q = useQuery({ queryKey: ["quality", t.namespace, t.name, env], queryFn: () => api.quality(t.namespace, t.name, env) });
  return (
    <QueryView q={q}>
      {(checks) =>
        checks.length === 0 ? (
          <EmptyState title="No quality checks recorded">Checks are recorded when a pipeline with expectations writes this table.</EmptyState>
        ) : (
          <div className="table-scroll">
            <table className="list" data-testid="quality-table">
              <thead>
                <tr>
                  <th scope="col">Check</th>
                  <th scope="col">Status</th>
                  <th scope="col">Observed</th>
                  <th scope="col">Expected</th>
                  <th scope="col">Run</th>
                  <th scope="col">At</th>
                </tr>
              </thead>
              <tbody>
                {checks.map((c, i) => (
                  <tr key={`${c.check}-${i}`}>
                    <td>{c.check}</td>
                    <td>
                      <StatusChip status={c.status} />
                    </td>
                    <td className="mono">{fmtCell(c.observed)}</td>
                    <td className="mono">{fmtCell(c.expected)}</td>
                    <td>{c.run_id ? <Link to={`/pipelines/runs/${encodeURIComponent(c.run_id)}`} className="mono">{c.run_id.slice(0, 8)}</Link> : "—"}</td>
                    <td>{fmtRelative(c.at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )
      }
    </QueryView>
  );
}

/** Lineage node ids are not specified by the contract; match a table node by id or label. */
function nodeMatchesTable(n: { id: string; label: string }, ns: string, table: string): boolean {
  const fq = `${ns}.${table}`;
  return [n.id, n.label].some((v) => v === fq || v.endsWith(`.${fq}`) || v === table);
}

function LineageTab({ t }: { t: TableDetail }) {
  const navigate = useNavigate();
  const { env } = useCatalogEnv();
  const q = useQuery({ queryKey: ["lineage", t.namespace, t.name, env], queryFn: () => api.tableLineage(t.namespace, t.name, env) });
  return (
    <QueryView q={q}>
      {(g) => {
        if (g.nodes.length === 0) return <EmptyState title="No lineage recorded">Lineage is captured when pipelines read or write this table.</EmptyState>;
        const self = g.nodes.find((n) => nodeMatchesTable(n, t.namespace, t.name));
        return (
          <div className="stack">
            <FlowGraph
              testId="lineage-graph"
              height={420}
              highlight={self?.id}
              nodes={g.nodes.map((n) => ({ id: n.id, label: n.label, kind: n.kind, layer: n.layer ?? null }))}
              edges={g.edges.map((e) => ({ source: e.source, target: e.target, label: e.pipeline }))}
              onNodeClick={(n) => {
                if (n.kind !== "table") return;
                const parts = n.label.split(".");
                if (parts.length >= 2) navigate(tableHref(parts[parts.length - 2]!, parts[parts.length - 1]!, "lineage"));
              }}
            />
            <p className="muted small">Click a table node to open it. Edges are labelled with the pipeline that produced them.</p>
          </div>
        );
      }}
    </QueryView>
  );
}

function AccessTab({ t }: { t: TableDetail }) {
  const { env } = useCatalogEnv();
  const q = useQuery({ queryKey: ["access", t.namespace, t.name, env], queryFn: () => api.access(t.namespace, t.name, env) });
  return (
    <QueryView q={q}>
      {(a) => (
        <div className="stack">
          <p>
            Access is enforced by <strong>{a.enforced_by}</strong>.
            {a.principal && (
              <>
                {" "}
                Your requests use the Polaris principal{" "}
                <span className="mono" data-testid="access-principal">
                  {a.principal}
                </span>{" "}
                with the role <span className="mono">{a.principal_role}</span>.
              </>
            )}
          </p>
          {a.note && <p className="muted">{a.note}</p>}
          {a.grants.length === 0 ? (
            <EmptyState title="No grants" />
          ) : (
            <table className="list" data-testid="access-table">
              <thead>
                <tr>
                  <th scope="col">Catalog role</th>
                  <th scope="col">Platform roles</th>
                  <th scope="col">Scope</th>
                  <th scope="col">Privileges</th>
                </tr>
              </thead>
              <tbody>
                {a.grants.map((g) => (
                  <tr key={g.role}>
                    <td className="mono">{g.role}</td>
                    <td>
                      {(g.platform_roles ?? []).length === 0
                        ? "—"
                        : g.platform_roles!.map((r) => (
                            <span key={r} className={`role role-${r} ml-r`}>
                              {r}
                            </span>
                          ))}
                    </td>
                    <td>{g.scope ?? "—"}</td>
                    <td>
                      {g.privileges.map((p) => (
                        <span key={p} className="chip chip-muted ml-r">
                          {p}
                        </span>
                      ))}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}
    </QueryView>
  );
}

const MAINT_OPS = [
  { id: "rewrite_data_files", label: "Compact small files" },
  { id: "expire_snapshots", label: "Expire snapshots" },
  { id: "remove_orphan_files", label: "Remove orphan files" },
];

function MaintenanceTab({ t }: { t: TableDetail }) {
  const qc = useQueryClient();
  const ident = `${t.namespace}.${t.name}`;
  const { env } = useCatalogEnv();
  const q = useQuery({ queryKey: ["maintenance", t.namespace, t.name, env], queryFn: () => api.tableMaintenance(t.namespace, t.name, env) });
  const [ops, setOps] = useState<string[]>(MAINT_OPS.map((o) => o.id));
  const [dryRun, setDryRun] = useState(true);
  const [retain, setRetain] = useState(5);
  const [olderH, setOlderH] = useState(120);
  const [orphanH, setOrphanH] = useState(72);
  const run = useMutation({
    mutationFn: () =>
      api.startRun("table_maintenance", {
        tables: ident,
        operations: ops.join(","),
        dry_run: dryRun,
        retain_last: retain,
        older_than_hours: olderH,
        orphan_older_than_hours: orphanH,
      }, { environment: env }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["maintenance", t.namespace, t.name, env] }),
  });
  return (
    <QueryView q={q}>
      {(m) => (
        <div className="stack" data-testid="maintenance-panel">
          <div className="maint-stats">
            <KeyValues items={[["Snapshots", <span key="s" data-testid="maintenance-snapshots">{fmtNumber(m.snapshot_count)}</span>]]} />
            <KeyValues items={[["Data files", <span key="f" data-testid="maintenance-files">{fmtNumber(m.data_files)}</span>]]} />
            <KeyValues items={[["Avg file size", <span key="a" data-testid="maintenance-avg-size">{fmtBytes(m.avg_file_size_bytes)}</span>]]} />
            <KeyValues items={[["Delete files", fmtNumber(m.delete_files)]]} />
            <KeyValues
              items={[
                [
                  "Last maintenance",
                  <span key="l" data-testid="maintenance-last">
                    {m.last_maintenance ? `${m.last_maintenance.operation} ${fmtRelative(m.last_maintenance.at)}` : "never"}
                  </span>,
                ],
              ]}
            />
          </div>
          <p className="muted small">
            Expiring snapshots removes them from time travel and from later backups. Branch heads and tagged snapshots ({m.refs.map((r) => r.name).join(", ") || "none"}) are never
            expired; orphan files younger than {fmtNumber(Math.round(m.orphan_min_age_s / 60))} min are never deleted.
          </p>
          {m.can_run && (
            <Card title="Run maintenance">
              <form
                className="form"
                onSubmit={(e) => {
                  e.preventDefault();
                  run.mutate();
                }}
              >
                <div className="row-wrap">
                  {MAINT_OPS.map((o) => (
                    <label key={o.id} className="field field-inline">
                      <input
                        type="checkbox"
                        checked={ops.includes(o.id)}
                        onChange={(e) => setOps((cur) => (e.target.checked ? [...cur, o.id] : cur.filter((x) => x !== o.id)))}
                        data-testid={`maintenance-op-${o.id}`}
                      />
                      <span>{o.label}</span>
                    </label>
                  ))}
                  <label className="field field-inline">
                    <input type="checkbox" checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} data-testid="maintenance-dry-run" />
                    <span>Dry run (report only)</span>
                  </label>
                </div>
                <div className="row-wrap">
                  <label className="field">
                    <span>Keep last snapshots</span>
                    <input type="number" min={1} value={retain} onChange={(e) => setRetain(Number(e.target.value))} data-testid="maintenance-retain" />
                  </label>
                  <label className="field">
                    <span>Expire older than (h)</span>
                    <input type="number" min={0} step="any" value={olderH} onChange={(e) => setOlderH(Number(e.target.value))} />
                  </label>
                  <label className="field">
                    <span>Orphans older than (h)</span>
                    <input type="number" min={1} step="any" value={orphanH} onChange={(e) => setOrphanH(Number(e.target.value))} />
                  </label>
                </div>
                {run.isError && (
                  <div className="err small" role="alert">
                    {errorMessage(run.error)}
                  </div>
                )}
                {run.data && (
                  <p className="small" data-testid="maintenance-run-link">
                    Started <Link to={`/pipelines/runs/${run.data.id}`}>run {run.data.id.slice(0, 8)}</Link>.
                  </p>
                )}
                <div className="form-actions">
                  <button type="submit" className="btn btn-primary" disabled={ops.length === 0 || run.isPending} data-testid="maintenance-run">
                    <Icon name="play" /> {dryRun ? "Dry run" : "Run maintenance"}
                  </button>
                </div>
              </form>
            </Card>
          )}
          {m.history.length > 0 && (
            <div className="table-scroll">
              <table className="list" data-testid="maintenance-history">
                <thead>
                  <tr>
                    <th scope="col">When</th>
                    <th scope="col">Operation</th>
                    <th scope="col">Status</th>
                    <th scope="col">Result</th>
                  </tr>
                </thead>
                <tbody>
                  {m.history.map((h, i) => (
                    <tr key={i}>
                      <td title={h.at}>{fmtRelative(h.at)}</td>
                      <td>
                        {h.operation}
                        {h.dry_run && <span className="chip chip-muted ml">dry run</span>}
                      </td>
                      <td>
                        <StatusChip status={h.status} />
                      </td>
                      <td className="small mono-wrap">
                        {Object.entries(h.detail)
                          .filter(([, v]) => typeof v === "number" || typeof v === "string")
                          .slice(0, 6)
                          .map(([k, v]) => `${k}=${String(v)}`)
                          .join(" · ")}
                        {h.run_id && (
                          <>
                            {" "}
                            <Link to={`/pipelines/runs/${h.run_id}`}>run</Link>
                          </>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </QueryView>
  );
}

const TABS = [
  { id: "overview", label: "Overview" },
  { id: "schema", label: "Schema" },
  { id: "preview", label: "Preview" },
  { id: "snapshots", label: "Snapshots" },
  { id: "profile", label: "Profile" },
  { id: "quality", label: "Quality" },
  { id: "lineage", label: "Lineage" },
  { id: "access", label: "Access" },
  { id: "maintenance", label: "Maintenance" },
];

function TableView({ ns, table }: { ns: string; table: string }) {
  const [params, setParams] = useSearchParams();
  const tab = TABS.some((t) => t.id === params.get("tab")) ? params.get("tab")! : "overview";
  const snapshot = params.get("snapshot") ?? "";
  const { env } = useCatalogEnv();
  const user = useUser();
  const [promoting, setPromoting] = useState(false);
  const [asking, setAsking] = useState(false);
  const q = useQuery({ queryKey: ["table", ns, table, env], queryFn: () => api.table(ns, table, env) });

  const setTab = (id: string) =>
    setParams(
      (p) => {
        const n = new URLSearchParams(p);
        n.set("tab", id);
        return n;
      },
      { replace: true },
    );
  const setSnapshot = (id: string) =>
    setParams(
      (p) => {
        const n = new URLSearchParams(p);
        n.set("tab", "preview");
        if (id) n.set("snapshot", id);
        else n.delete("snapshot");
        return n;
      },
      { replace: true },
    );

  if (q.isPending) return <Skeleton lines={8} />;
  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} title={`Cannot load ${ns}.${table}`} />;
  const t = q.data;
  const sql = `SELECT * FROM lakehouse.${ns}.${table} LIMIT 100`;

  return (
    <div className="stack">
      <PageHeader
        title={
          <span className="title-row">
            <span className="mono">
              {t.namespace}.<strong>{t.name}</strong>
            </span>
            <LayerBadge layer={t.layer} />
            {env !== PROD && (
              <span className="env-chip" data-testid="table-env">
                {env}
              </span>
            )}
          </span>
        }
        subtitle={`${fmtNumber(t.total_records)} records · ${fmtBytes(t.total_size_bytes)} · updated ${fmtRelative(t.last_updated)}`}
        actions={
          <>
            {hasRole(user, "engineer") && (
              <button type="button" className="btn" onClick={() => setAsking(true)} data-testid="ai-columns-open">
                <Icon name="chat" /> AI columns
              </button>
            )}
            {hasRole(user, "engineer") && (
              <button type="button" className="btn" onClick={() => setPromoting(true)} data-testid="promote-table">
                <Icon name="upload" /> Promote
              </button>
            )}
            <Link className="btn" to={`/sql?sql=${encodeURIComponent(sql)}`} data-testid="query-table">
              <Icon name="code" /> Query in SQL Editor
            </Link>
          </>
        }
      />
      <Tabs tabs={TABS} active={tab} onChange={setTab} testIdPrefix="table-tab" />
      <div role="tabpanel" aria-labelledby={`table-tab-${tab}`} className="tabpanel">
        {tab === "overview" && (
          <div className="stack">
            <OverviewTab t={t} />
            <TableJoins ns={t.namespace} table={t.name} env={env} />
            {env === PROD && <TableMetrics ns={t.namespace} table={t.name} />}
          </div>
        )}
        {tab === "schema" && (
          <div className="stack">
            <SchemaTab t={t} />
            <ColumnChanges key={`${env}.${t.namespace}.${t.name}`} t={t} />
          </div>
        )}
        {tab === "preview" && <PreviewTab t={t} snapshot={snapshot} setSnapshot={setSnapshot} />}
        {tab === "snapshots" && <SnapshotsTab t={t} onPreview={setSnapshot} />}
        {tab === "profile" && (
          <CapabilityGate keys={["explorer:profile", "profile"]} title="Profiling" fallback="available">
            <ProfileTab t={t} />
          </CapabilityGate>
        )}
        {tab === "quality" && (
          <CapabilityGate keys={["explorer:quality", "quality"]} title="Data quality" fallback="available">
            <QualityTab t={t} />
          </CapabilityGate>
        )}
        {tab === "lineage" && (
          <CapabilityGate keys={["explorer:lineage", "lineage"]} title="Lineage" fallback="available">
            <div className="stack">
              <LineageTab t={t} />
              {env === PROD && <ColumnLineageCard key={`${t.namespace}.${t.name}`} t={t} />}
              {env === PROD && <TableUses ns={t.namespace} table={t.name} />}
            </div>
          </CapabilityGate>
        )}
        {tab === "maintenance" && <MaintenanceTab t={t} />}
        {tab === "access" && (
          <CapabilityGate keys={["security:catalog-enforced", "access"]} title="Access control" fallback="available">
            <AccessTab t={t} />
          </CapabilityGate>
        )}
      </div>
      {asking && <AiColumnsDialog t={t} open onClose={() => setAsking(false)} />}
      <PromoteDialog ns={ns} table={table} open={promoting} onClose={() => setPromoting(false)} />
    </div>
  );
}

/** Copy the current snapshot of a table into another catalog environment (ADR-0034). */
export function PromoteDialog({ ns, table, open, onClose }: { ns: string; table: string; open: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const user = useUser();
  const { env } = useCatalogEnv();
  const envs = useQuery({ queryKey: ["environments"], queryFn: api.environments, staleTime: 5 * 60_000, enabled: open });
  const targets = (envs.data ?? []).filter((e) => e.name !== env);
  const [target, setTarget] = useState("");
  const chosen = targets.find((e) => e.name === target) ?? targets[0];
  const allowed = chosen ? hasRole(user, chosen.promote_requires) : false;
  const promote = useMutation({
    mutationFn: () => api.promote({ namespace: ns, table, from_environment: env, to_environment: chosen!.name }),
    onSuccess: (r) => void qc.invalidateQueries({ queryKey: ["table", ns, table, r.to_environment] }),
  });
  const close = () => {
    promote.reset();
    onClose();
  };
  return (
    <Dialog
      title={`Promote ${ns}.${table}`}
      open={open}
      onClose={close}
      testId="promote-dialog"
      footer={
        <>
          <button type="button" className="btn" onClick={close}>
            {promote.isSuccess ? "Close" : "Cancel"}
          </button>
          {!promote.isSuccess && (
            <button
              type="button"
              className="btn btn-primary"
              disabled={!chosen || !allowed || promote.isPending}
              onClick={() => promote.mutate()}
              data-testid="promote-confirm"
            >
              {promote.isPending ? "Promoting…" : `Promote to ${chosen?.name ?? "…"}`}
            </button>
          )}
        </>
      }
    >
      <div className="form">
        <p className="muted">
          Copies the current snapshot from <strong>{env}</strong> into the target environment in one atomic commit. An existing target
          table keeps its history (time travel) and gains any new columns.
        </p>
        <label className="field">
          <span>Target environment</span>
          <select value={chosen?.name ?? ""} onChange={(e) => setTarget(e.target.value)} data-testid="promote-target">
            {targets.map((e) => (
              <option key={e.name} value={e.name}>
                {e.name}
              </option>
            ))}
          </select>
          {chosen && !allowed && <small className="err">Promoting into {chosen.name} requires the {chosen.promote_requires} role.</small>}
        </label>
        {promote.isError && (
          <div className="banner banner-err" role="alert">
            {errorMessage(promote.error)}
          </div>
        )}
        {promote.isSuccess && (
          <div className="banner banner-ok" role="status" data-testid="promote-result">
            Promoted {fmtNumber(promote.data.rows)} rows to {promote.data.to_environment}
            {promote.data.created ? " (new table)" : ""}, snapshot <span className="mono">{promote.data.snapshot_id}</span>.
          </div>
        )}
      </div>
    </Dialog>
  );
}

function CatalogHome({ canCreate, onCreate }: { canCreate: boolean; onCreate: () => void }) {
  const { env } = useCatalogEnv();
  const nss = useQuery({ queryKey: ["namespaces", env], queryFn: () => api.namespaces(env) });
  const groups = useMemo(() => groupByLayer(nss.data ?? []), [nss.data]);
  return (
    <div className="stack">
      <PageHeader
        title="Data Explorer"
        subtitle={env === PROD ? "Iceberg namespaces and tables in the lakehouse catalog" : `Iceberg namespaces and tables in the ${env} catalog`}
        actions={
          canCreate && (
            <button type="button" className="btn btn-primary" onClick={onCreate} data-testid="create-namespace">
              <Icon name="plus" /> Create namespace
            </button>
          )
        }
      />
      <QueryView q={nss}>
        {(list) =>
          list.length === 0 ? (
            <EmptyState title="The catalog is empty">{canCreate ? "Create a namespace or run a pipeline." : "Ask an engineer to run a pipeline."}</EmptyState>
          ) : (
            <div className="grid-layers">
              {groups.map(([layer, items]) => (
                <Card key={layer} title={<span className="title-row"><LayerBadge layer={layer} /> {LAYER_TITLE[layer]}</span>}>
                  <ul className="plain-list">
                    {items.map((n) => (
                      <li key={n.name}>
                        <Link to={`/data?ns=${encodeURIComponent(n.name)}`} className="mono">
                          {n.name}
                        </Link>
                        {n.properties.comment && <span className="muted small"> — {n.properties.comment}</span>}
                      </li>
                    ))}
                  </ul>
                </Card>
              ))}
            </div>
          )
        }
      </QueryView>
    </div>
  );
}

export default function DataExplorerPage() {
  const { ns, table } = useParams();
  const [params] = useSearchParams();
  const user = useUser();
  const [creating, setCreating] = useState(false);
  const canCreate = hasRole(user, "engineer");
  const activeNs = ns ?? params.get("ns") ?? undefined;
  const { env } = useCatalogEnv();

  return (
    <div className="split">
      <aside className="split-side">
        <div className="split-side-head">
          <strong>Catalog</strong>
          {canCreate && (
            <button
              type="button"
              className="btn btn-ghost btn-icon btn-sm"
              aria-label="Create namespace"
              title="Create namespace"
              onClick={() => setCreating(true)}
            >
              <Icon name="plus" />
            </button>
          )}
        </div>
        <CatalogTree activeNs={activeNs} activeTable={table} />
      </aside>
      <section className="split-main">
        {ns && table ? <TableView key={`${ns}.${table}.${env}`} ns={ns} table={table} /> : <CatalogHome canCreate={canCreate} onCreate={() => setCreating(true)} />}
      </section>
      <CreateNamespaceDialog open={creating} onClose={() => setCreating(false)} />
    </div>
  );
}

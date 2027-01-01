import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { FeatureView, Run } from "../api/types";
import { Icon } from "../components/Icon";
import { Card, EmptyState, PageHeader, QueryView } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { fmtNumber, fmtRelative } from "../lib/format";

/** "1d", "6h", "90m", "45s" or a plain number of seconds → seconds; null when it does not parse. */
export function parseDuration(raw: string): number | null {
  const m = raw.trim().toLowerCase().match(/^(\d+)\s*([dhms]?)$/);
  if (!m) return null;
  const mult = { d: 86400, h: 3600, m: 60, s: 1, "": 1 }[m[2] as "d" | "h" | "m" | "s" | ""];
  return Number(m[1]) * mult;
}

export function fmtDuration(s: number | null): string {
  if (s === null) return "—";
  if (s === 0) return "0";
  for (const [unit, n] of [
    ["d", 86400],
    ["h", 3600],
    ["m", 60],
  ] as const) {
    if (s % n === 0) return `${s / n}${unit}`;
  }
  return `${s}s`;
}

const csv = (raw: string) =>
  raw
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);

export function CreateViewForm({ onCreated }: { onCreated?: (v: FeatureView) => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [table, setTable] = useState("");
  const [entity, setEntity] = useState("");
  const [time, setTime] = useState("");
  const [features, setFeatures] = useState("");
  const [lag, setLag] = useState("0");
  const [ttl, setTtl] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<string | null>(null);
  const create = useMutation({
    mutationFn: api.createFeatureView,
    onSuccess: (v) => {
      setName("");
      setFeatures("");
      void qc.invalidateQueries({ queryKey: ["feature-views"] });
      onCreated?.(v);
    },
    onError: (e) => setError(errorMessage(e)),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    const lagS = parseDuration(lag || "0");
    const ttlS = ttl.trim() ? parseDuration(ttl) : null;
    if (lagS === null || (ttl.trim() && ttlS === null)) {
      setError("Durations are a number with an optional unit: 30s, 15m, 6h, 1d");
      return;
    }
    create.mutate({
      name: name.trim(),
      description: description.trim(),
      source_table: table.trim(),
      entity_column: entity.trim(),
      time_column: time.trim(),
      features: csv(features),
      availability_lag_s: lagS,
      ttl_s: ttlS,
    });
  };
  const ready = name.trim() && table.trim() && entity.trim() && time.trim() && csv(features).length > 0;
  return (
    <form className="form" onSubmit={submit} data-testid="feature-view-form" autoComplete="off">
      <div className="row-wrap">
        <label className="field">
          <span>Name</span>
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="price_momentum" data-testid="fv-name" />
        </label>
        <label className="field field-grow">
          <span>Source table</span>
          <input value={table} onChange={(e) => setTable(e.target.value)} placeholder="gld_markets.fct_daily_features" data-testid="fv-table" />
        </label>
      </div>
      <div className="row-wrap">
        <label className="field">
          <span>Entity column</span>
          <input value={entity} onChange={(e) => setEntity(e.target.value)} placeholder="symbol" data-testid="fv-entity" />
        </label>
        <label className="field">
          <span>Event time column</span>
          <input value={time} onChange={(e) => setTime(e.target.value)} placeholder="trade_date" data-testid="fv-time" />
        </label>
        <label className="field" title="How long after the event time the values can be used (e.g. 1d for data published next morning)">
          <span>Available after</span>
          <input value={lag} onChange={(e) => setLag(e.target.value)} data-testid="fv-lag" />
        </label>
        <label className="field" title="Values older than this are not used (empty: no limit)">
          <span>Valid for</span>
          <input value={ttl} onChange={(e) => setTtl(e.target.value)} placeholder="no limit" data-testid="fv-ttl" />
        </label>
      </div>
      <label className="field">
        <span>Feature columns (comma-separated, numeric)</span>
        <input value={features} onChange={(e) => setFeatures(e.target.value)} placeholder="ret_1d, ret_5d, vol_20d" data-testid="fv-features" />
      </label>
      <label className="field">
        <span>Description</span>
        <input value={description} onChange={(e) => setDescription(e.target.value)} data-testid="fv-description" />
      </label>
      {error && (
        <div className="err" role="alert" data-testid="fv-error">
          {error}
        </div>
      )}
      <div>
        <button type="submit" className="btn btn-primary" disabled={!ready || create.isPending} data-testid="fv-create">
          <Icon name="plus" /> Create feature view
        </button>
      </div>
    </form>
  );
}

export function BuildTrainingSetForm({ views }: { views: FeatureView[] }) {
  const [name, setName] = useState("");
  const [spine, setSpine] = useState("");
  const [entity, setEntity] = useState("symbol");
  const [time, setTime] = useState("trade_date");
  const [labels, setLabels] = useState("");
  const [chosen, setChosen] = useState<string[]>([]);
  const [run, setRun] = useState<Run | null>(null);
  const [error, setError] = useState<string | null>(null);
  const start = useMutation({
    mutationFn: () =>
      api.startRun("build_training_set", {
        name: name.trim(),
        spine_table: spine.trim(),
        entity_column: entity.trim(),
        time_column: time.trim(),
        labels: csv(labels).join(","),
        feature_views: chosen.join(","),
      }),
    onSuccess: (r) => setRun(r),
    onError: (e) => setError(errorMessage(e)),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setRun(null);
    start.mutate();
  };
  const toggle = (v: string) => setChosen((cur) => (cur.includes(v) ? cur.filter((x) => x !== v) : [...cur, v]));
  const ready = name.trim() && spine.trim() && entity.trim() && time.trim() && csv(labels).length > 0 && chosen.length > 0;
  return (
    <form className="form" onSubmit={submit} data-testid="training-set-form" autoComplete="off">
      <div className="row-wrap">
        <label className="field">
          <span>Training set name</span>
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="markets_ret5d" data-testid="ts-name" />
        </label>
        <label className="field field-grow">
          <span>Label table</span>
          <input value={spine} onChange={(e) => setSpine(e.target.value)} placeholder="gld_markets.fct_daily_features" data-testid="ts-spine" />
        </label>
      </div>
      <div className="row-wrap">
        <label className="field">
          <span>Entity column</span>
          <input value={entity} onChange={(e) => setEntity(e.target.value)} data-testid="ts-entity" />
        </label>
        <label className="field">
          <span>Time column</span>
          <input value={time} onChange={(e) => setTime(e.target.value)} data-testid="ts-time" />
        </label>
        <label className="field field-grow">
          <span>Label columns (target_*, label_* or y_*)</span>
          <input value={labels} onChange={(e) => setLabels(e.target.value)} placeholder="target_ret_fwd_5d" data-testid="ts-labels" />
        </label>
      </div>
      <fieldset className="field">
        <legend>Feature views</legend>
        <div className="row-wrap">
          {views.map((v) => (
            <label key={v.name} className="field-check">
              <input type="checkbox" checked={chosen.includes(v.name)} onChange={() => toggle(v.name)} data-testid={`ts-view-${v.name}`} />{" "}
              <span className="mono">{v.name}</span>
            </label>
          ))}
        </div>
      </fieldset>
      {error && (
        <div className="err" role="alert" data-testid="ts-error">
          {error}
        </div>
      )}
      {run && (
        <div className="banner" role="status" data-testid="ts-started">
          Building <span className="mono">gld_ml.training_{name.trim()}</span>:{" "}
          <Link to={`/pipelines/runs/${run.id}`}>follow the run</Link>
        </div>
      )}
      <div>
        <button type="submit" className="btn btn-primary" disabled={!ready || start.isPending} data-testid="ts-build">
          <Icon name="play" /> Build training set
        </button>
      </div>
    </form>
  );
}

/** Whether a view is in the online store, and for engineers the buttons to put it there and take it out. */
export function OnlineCell({ view, canEdit }: { view: FeatureView; canEdit: boolean }) {
  const qc = useQueryClient();
  const publish = useMutation({ mutationFn: () => api.startRun("publish_features", { feature_views: view.name }) });
  const offline = useMutation({
    mutationFn: () => api.takeFeatureViewOffline(view.name),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["feature-views"] }),
  });
  const failed = publish.error ?? offline.error;
  return (
    <div data-testid={`online-${view.name}`}>
      {view.online ? (
        <div className="small">
          {fmtNumber(view.online.entities)} {view.online.entities === 1 ? "entity" : "entities"}, {fmtRelative(view.online.published_at)}
        </div>
      ) : (
        <div className="muted small">no</div>
      )}
      {publish.data ? (
        <Link className="small" to={`/pipelines/runs/${publish.data.id}`}>
          Follow the run
        </Link>
      ) : (
        canEdit && (
          <button type="button" className="btn btn-sm btn-ghost" onClick={() => publish.mutate()} disabled={publish.isPending}>
            {view.online ? "Refresh" : "Put online"}
          </button>
        )
      )}
      {canEdit && view.online && (
        <button type="button" className="btn btn-sm btn-ghost" onClick={() => offline.mutate()} disabled={offline.isPending}>
          Take offline
        </button>
      )}
      {failed && (
        <div className="err small" role="alert">
          {errorMessage(failed)}
        </div>
      )}
    </div>
  );
}

export default function FeaturesPage() {
  const user = useUser();
  const canEdit = hasRole(user, "engineer");
  const qc = useQueryClient();
  const views = useQuery({ queryKey: ["feature-views"], queryFn: api.featureViews });
  const sets = useQuery({ queryKey: ["training-sets"], queryFn: api.trainingSets });
  const remove = useMutation({
    mutationFn: api.deleteFeatureView,
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["feature-views"] }),
  });
  return (
    <div className="page" data-testid="features-page">
      <PageHeader
        title="Features"
        subtitle="Feature views name the features of a table by entity and event time. Training sets join them onto labels as of each label's time, so no model sees a value from its future."
      />
      <Card title="Feature views">
        <QueryView q={views} lines={4}>
          {(list) =>
            list.length === 0 ? (
              <EmptyState title="No feature views yet">
                {canEdit ? "Create one below from any table with an entity and a time column." : "An engineer can create them."}
              </EmptyState>
            ) : (
              <div className="table-scroll">
                <table className="list" data-testid="feature-views-table">
                  <thead>
                    <tr>
                      <th scope="col">View</th>
                      <th scope="col">Source</th>
                      <th scope="col">Entity · time</th>
                      <th scope="col">Features</th>
                      <th scope="col">Available after</th>
                      <th scope="col">Valid for</th>
                      <th scope="col" title="The newest values of each entity, ready in milliseconds for models that answer at once">
                        Online
                      </th>
                      <th scope="col">
                        <span className="sr-only">Actions</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {list.map((v) => (
                      <tr key={v.name} data-testid="feature-view-row" data-view={v.name}>
                        <td>
                          <strong className="mono">{v.name}</strong>
                          {v.description && <div className="muted small">{v.description}</div>}
                        </td>
                        <td className="mono small">{v.source_table}</td>
                        <td className="mono small">
                          {v.entity_column} · {v.time_column}
                        </td>
                        <td className="mono small">{v.features.join(", ")}</td>
                        <td>{fmtDuration(v.availability_lag_s)}</td>
                        <td>{v.ttl_s === null ? "no limit" : fmtDuration(v.ttl_s)}</td>
                        <td>
                          <OnlineCell view={v} canEdit={canEdit} />
                        </td>
                        <td className="actions">
                          {canEdit && (
                            <button
                              type="button"
                              className="btn btn-sm btn-ghost btn-icon"
                              aria-label={`Delete feature view ${v.name}`}
                              onClick={() => remove.mutate(v.name)}
                              disabled={remove.isPending}
                            >
                              <Icon name="trash" />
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
        {remove.isError && (
          <div className="err" role="alert">
            {errorMessage(remove.error)}
          </div>
        )}
      </Card>
      {canEdit && (
        <Card title="New feature view">
          <CreateViewForm />
        </Card>
      )}
      {canEdit && views.data && views.data.length > 0 && (
        <Card title="Build a training set">
          <BuildTrainingSetForm views={views.data} />
        </Card>
      )}
      <Card title="Training sets">
        <QueryView q={sets} lines={3}>
          {(list) =>
            list.length === 0 ? (
              <EmptyState title="No training sets yet">
                Built sets appear here as <span className="mono">gld_ml.training_&lt;name&gt;</span>; train on one with the{" "}
                <Link to="/pipelines">train_tabular</Link> pipeline.
              </EmptyState>
            ) : (
              <table className="list" data-testid="training-sets-table">
                <thead>
                  <tr>
                    <th scope="col">Table</th>
                    <th scope="col">Labels</th>
                    <th scope="col">Views</th>
                    <th scope="col" className="num">
                      Rows
                    </th>
                    <th scope="col">Built</th>
                  </tr>
                </thead>
                <tbody>
                  {list.map((t) => (
                    <tr key={t.table} data-testid="training-set-row">
                      <td>
                        <Link className="mono" to={`/data/${t.table.split(".")[0]}/${t.table.split(".")[1]}`}>
                          {t.table}
                        </Link>
                      </td>
                      <td className="mono small">{t.definition.labels.join(", ")}</td>
                      <td className="mono small">{t.definition.views.map((v) => v.name).join(", ")}</td>
                      <td className="num">{t.rows ?? "—"}</td>
                      <td>{fmtRelative(t.built_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )
          }
        </QueryView>
      </Card>
    </div>
  );
}

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { MlCompare, MlModel, MlModelVersion, MlPredictIn, MlStatus } from "../api/types";
import { AskModel, canBeAsked } from "../components/AskModel";
import { Icon } from "../components/Icon";
import { Card, EmptyState, PageHeader, QueryView } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { fmtRelative } from "../lib/format";
import { bestIndex, canPromote, comparedFamilies, fmtMetric, higherIsBetter, lastCheck, mainColumns, mlflowUrl, runLink, shownMetrics } from "../lib/ml";

type Selected = { model: string; version: number; runId: string };

function openMlflow(sub: string, onError: (msg: string) => void) {
  // Open the tab synchronously (popup blockers), then point it at the ML origin once the cookie is set.
  const w = window.open("about:blank", "_blank");
  api
    .mlUiSession()
    .then((s) => {
      const url = mlflowUrl(s, window.location, sub);
      if (w) {
        w.opener = null;
        w.location.href = url;
      } else window.open(url, "_blank", "noopener");
    })
    .catch((e) => {
      w?.close();
      onError(errorMessage(e));
    });
}

function VersionRow({
  model,
  v,
  metrics,
  canEdit,
  selected,
  onToggle,
  onOpen,
}: {
  model: MlModel;
  v: MlModelVersion;
  metrics: ReturnType<typeof shownMetrics>;
  canEdit: boolean;
  selected: boolean;
  onToggle: () => void;
  onOpen: (sub: string) => void;
}) {
  const qc = useQueryClient();
  const promote = useMutation({
    mutationFn: () => api.mlPromote(model.name, { version: v.version, alias: "champion" }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["ml-models"] }),
  });
  const family = v.params.model_family ?? v.tags["olh.model_family"] ?? "—";
  const rests = mainColumns(v.tags["olh.main_columns"]);
  const compared = comparedFamilies(v.tags["olh.compared"]);
  const check = lastCheck(v.tags["olh.check"]);
  const giveaway = v.tags["olh.gives_answer_away"];
  const snapshot = v.params.feature_snapshot_id ?? v.tags["olh.feature_snapshot_id"];
  return (
    <tr data-testid="model-row" data-model={model.name} data-version={v.version} data-aliases={v.aliases.join(",")}>
      <td>
        <input
          type="checkbox"
          checked={selected}
          disabled={!v.run_id}
          onChange={onToggle}
          aria-label={`Compare ${model.name} version ${v.version}`}
          data-testid="model-compare-select"
        />
      </td>
      <td>
        <strong className="mono">{model.name}</strong>
      </td>
      <td className="mono">v{v.version}</td>
      <td>
        <span className="row-wrap">
          {v.aliases.map((a) => (
            <span key={a} className={`chip ${a === "champion" ? "chip-ok" : ""}`} data-testid="model-alias">
              @{a}
            </span>
          ))}
          {check && (
            <span
              className={`chip ${check.good ? "" : "chip-warn"}`}
              title={`Last check on new rows: ${check.advice}`}
              data-testid="model-check"
            >
              {check.status}
            </span>
          )}
        </span>
      </td>
      <td className="small" title={rests ? `Rests on ${rests}` : undefined}>
        {family}
        {compared && (
          <span className="chip" title={`Compared on later training rows: ${compared.text}`} data-testid="model-compared">
            best of {compared.count}
          </span>
        )}
        {giveaway && (
          <span
            className="chip chip-warn"
            title={`Nearly all of the result comes from ${giveaway}. If it is filled in once the answer is known, train without it.`}
            data-testid="model-giveaway"
          >
            check {giveaway}
          </span>
        )}
      </td>
      {metrics.map((m) => (
        <td key={m.key} className="mono small num">
          {fmtMetric(v.metrics[m.key])}
        </td>
      ))}
      <td className="small mono" title={v.tags["olh.feature_table"]}>
        {snapshot ?? "—"}
      </td>
      <td className="small">{v.created_at ? fmtRelative(new Date(v.created_at).toISOString()) : "—"}</td>
      <td className="actions">
        <span className="row-wrap">
          {v.run_id && (
            <button
              type="button"
              className="btn btn-sm btn-ghost"
              onClick={() => onOpen(runLink(v.run_id!, v.experiment_id))}
              title="Open the training run in MLflow"
              data-testid="model-open-run"
            >
              <Icon name="external" /> Run
            </button>
          )}
          {canEdit && canPromote(v) && (
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={promote.isPending}
              onClick={() => {
                if (window.confirm(`Promote ${model.name} v${v.version} to champion? Batch inference will use it.`)) promote.mutate();
              }}
              data-testid="model-promote"
            >
              {promote.isPending ? "Promoting…" : "Promote to champion"}
            </button>
          )}
        </span>
        {promote.isError && (
          <div className="err small" role="alert" data-testid="model-promote-error">
            {errorMessage(promote.error)}
          </div>
        )}
      </td>
    </tr>
  );
}

function CompareView({ selected }: { selected: Selected[] }) {
  const ids = selected.map((s) => s.runId);
  const q = useQuery({ queryKey: ["ml-compare", ids], queryFn: () => api.mlCompare(ids), enabled: ids.length >= 2 });
  if (ids.length < 2) return <p className="muted small">Select two or more versions to compare their runs.</p>;
  return (
    <QueryView q={q} lines={4}>
      {(c: MlCompare) => {
        const label = (runId: string) => {
          const s = selected.find((x) => x.runId === runId);
          return s ? `${s.model} v${s.version}` : runId.slice(0, 8);
        };
        return (
          <div className="stack" data-testid="runs-compare">
            <table className="list small">
              <thead>
                <tr>
                  <th scope="col">Metric</th>
                  {c.runs.map((r) => (
                    <th key={r.run_id} scope="col" className="mono">
                      {label(r.run_id)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {c.metrics.map((m) => {
                  const values = c.runs.map((r) => r.metrics[m]);
                  const best = bestIndex(values, higherIsBetter(m));
                  return (
                    <tr key={m} data-metric={m}>
                      <td className="mono">{m}</td>
                      {values.map((v, i) => (
                        <td key={c.runs[i]!.run_id} className={`mono num${i === best ? " best" : ""}`}>
                          {i === best ? <strong>{fmtMetric(v)}</strong> : fmtMetric(v)}
                        </td>
                      ))}
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {c.differing_params.length > 0 && (
              <table className="list small" data-testid="runs-compare-params">
                <thead>
                  <tr>
                    <th scope="col">Parameter (differs)</th>
                    {c.runs.map((r) => (
                      <th key={r.run_id} scope="col" className="mono">
                        {label(r.run_id)}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {c.differing_params.map((p) => (
                    <tr key={p}>
                      <td className="mono">{p}</td>
                      {c.runs.map((r) => (
                        <td key={r.run_id} className="mono-wrap">
                          {r.params[p] ?? "—"}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        );
      }}
    </QueryView>
  );
}

/** Parse the "Try it" form into a predict request; returns an error message for bad input. */
export function buildPredictRequest(form: {
  target: string;
  mode: "lookup" | "instances";
  entities: string;
  asOf: string;
  instances: string;
}): MlPredictIn | string {
  const body: MlPredictIn = {};
  const t = form.target.trim();
  if (/^v?\d+$/.test(t)) body.version = Number(t.replace(/^v/, ""));
  else if (/^@?[a-z][a-z0-9_-]{0,63}$/.test(t)) body.alias = t.replace(/^@/, "");
  else return "Target must be an alias such as champion or a version number";
  if (form.mode === "lookup") {
    const entities = form.entities
      .split(/[\s,]+/)
      .map((e) => e.trim())
      .filter(Boolean);
    if (entities.length === 0) return "Enter at least one entity";
    body.lookup = form.asOf ? { entities, as_of: form.asOf } : { entities };
  } else {
    let parsed: unknown;
    try {
      parsed = JSON.parse(form.instances);
    } catch (e) {
      return `Instances must be JSON: ${(e as Error).message}`;
    }
    const list = Array.isArray(parsed) ? parsed : [parsed];
    if (list.length === 0 || list.some((x) => typeof x !== "object" || x === null || Array.isArray(x)))
      return "Instances must be an object or a list of objects of feature values";
    body.instances = list as Record<string, number | string | null>[];
  }
  return body;
}

export function PredictPanel({ models }: { models: MlModel[] }) {
  const [model, setModel] = useState(models[0]?.name ?? "");
  const [target, setTarget] = useState("champion");
  const [mode, setMode] = useState<"lookup" | "instances">("lookup");
  const [entities, setEntities] = useState("");
  const [asOf, setAsOf] = useState("");
  const [instances, setInstances] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const predict = useMutation({ mutationFn: (body: MlPredictIn) => api.mlPredict(model, body) });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const body = buildPredictRequest({ target, mode, entities, asOf, instances });
    if (typeof body === "string") {
      setFormError(body);
      return;
    }
    setFormError(null);
    predict.mutate(body);
  };
  const res = predict.data;
  const yesNo = res?.task === "classification";
  const labels = res?.task === "categories";
  const keys = res ? Object.keys(res.predictions[0] ?? {}).filter((k) => !["prediction", "probability", "probabilities"].includes(k)) : [];
  return (
    <form className="form" onSubmit={submit} data-testid="predict-form">
      <div className="row-wrap">
        <label className="field">
          <span>Model</span>
          <select value={model} onChange={(e) => setModel(e.target.value)} data-testid="predict-model">
            {models.map((m) => (
              <option key={m.name} value={m.name}>
                {m.name}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>Alias or version</span>
          <input value={target} onChange={(e) => setTarget(e.target.value)} data-testid="predict-target" />
        </label>
        <label className="field">
          <span>Input</span>
          <select value={mode} onChange={(e) => setMode(e.target.value as "lookup" | "instances")} data-testid="predict-mode">
            <option value="lookup">Look up features by entity</option>
            <option value="instances">Feature values (JSON)</option>
          </select>
        </label>
      </div>
      {mode === "lookup" ? (
        <div className="row-wrap">
          <label className="field">
            <span>Entities (comma separated)</span>
            <input value={entities} onChange={(e) => setEntities(e.target.value)} placeholder="SYM001, SYM002" data-testid="predict-entities" />
          </label>
          <label className="field">
            <span>As of (optional)</span>
            <input type="date" value={asOf} onChange={(e) => setAsOf(e.target.value)} data-testid="predict-asof" />
          </label>
        </div>
      ) : (
        <label className="field">
          <span>Instances</span>
          <textarea
            rows={4}
            className="mono"
            value={instances}
            onChange={(e) => setInstances(e.target.value)}
            placeholder='[{"ret_1d": 0.01, "vol_20d": 0.2}]'
            data-testid="predict-instances"
          />
        </label>
      )}
      <div>
        <button type="submit" className="btn btn-primary" disabled={!model || predict.isPending} data-testid="predict-run">
          <Icon name="play" /> {predict.isPending ? "Predicting…" : "Predict"}
        </button>
      </div>
      {(formError || predict.isError) && (
        <div className="err" role="alert" data-testid="predict-error">
          {formError ?? errorMessage(predict.error)}
        </div>
      )}
      {res && (
        <div className="stack" data-testid="predict-result">
          <p className="muted small">
            {model} v{res.version}
            {res.alias ? ` (@${res.alias})` : ""} · features {res.features.join(", ")} · {res.inference_ms} ms
          </p>
          <table className="list">
            <thead>
              <tr>
                {keys.map((k) => (
                  <th key={k} scope="col">
                    {k}
                  </th>
                ))}
                {labels && <th scope="col">prediction</th>}
                <th scope="col" className="num">
                  {labels ? "probability" : yesNo ? "probability of yes" : "prediction"}
                </th>
              </tr>
            </thead>
            <tbody>
              {res.predictions.map((p, i) => (
                <tr key={i} data-testid="prediction-row">
                  {keys.map((k) => (
                    <td key={k} className="mono">
                      {String(p[k] ?? "")}
                    </td>
                  ))}
                  {labels && <td>{String(p.prediction)}</td>}
                  <td className="num mono">{labels ? `${(Number(p.probability) * 100).toFixed(1)}%` : yesNo ? `${(p.prediction * 100).toFixed(1)}%` : p.prediction.toPrecision(6)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </form>
  );
}

/** One line on what training can use (ADR-0040). */
export function computeLine(c: NonNullable<MlStatus["compute"]>): string {
  if (!c.torch) return "Training runs on CPU (PyTorch is not installed in this image).";
  if (c.cuda_available && c.devices.length)
    return `Training can use ${c.devices.length} GPU${c.devices.length > 1 ? "s" : ""} (${c.devices.join(", ")}; CUDA ${c.cuda_version}, PyTorch ${c.torch}).`;
  return `Training runs on CPU (PyTorch ${c.torch}; no CUDA GPU visible). The pytorch-mlp and tabicl families use a GPU when one is.`;
}

export default function ModelsPage() {
  const user = useUser();
  const canEdit = hasRole(user, "engineer");
  const status = useQuery({ queryKey: ["ml-status"], queryFn: api.mlStatus, staleTime: 15_000 });
  const models = useQuery({ queryKey: ["ml-models"], queryFn: api.mlModels, enabled: status.data?.configured !== false });
  const [selected, setSelected] = useState<Selected[]>([]);
  const [openError, setOpenError] = useState<string | null>(null);
  const toggle = (s: Selected) =>
    setSelected((cur) =>
      cur.some((x) => x.runId === s.runId) ? cur.filter((x) => x.runId !== s.runId) : [...cur, s].slice(-10),
    );
  const open = (sub: string) => {
    setOpenError(null);
    openMlflow(sub, setOpenError);
  };
  const st = status.data;
  return (
    <div className="page" data-testid="models-page">
      <PageHeader
        title="Models"
        subtitle="Registered models tracked in MLflow: versions, aliases and test metrics. Train with the train_tabular pipeline; batch_inference scores with @champion."
        actions={
          <button type="button" className="btn" onClick={() => open("#/models")} disabled={!st?.configured} data-testid="mlflow-open">
            <Icon name="external" /> Open MLflow
          </button>
        }
      />
      {openError && (
        <div className="err" role="alert" data-testid="mlflow-open-error">
          {openError}
        </div>
      )}
      {st && !st.configured && (
        <Card>
          <EmptyState title="MLflow is not configured in this deployment">
            Start the mlflow service (it is part of the default profile) and set OLH_MLFLOW_TRACKING_URI for the API.
          </EmptyState>
        </Card>
      )}
      {st?.compute && (
        <p className="muted" data-testid="training-compute">
          {computeLine(st.compute)}
        </p>
      )}
      {st?.configured && st.reachable === false && (
        <div className="err" role="alert" data-testid="mlflow-down">
          MLflow is not reachable: {st.error}
        </div>
      )}
      {st?.configured && (
        <Card title="Registered models">
          <QueryView q={models} lines={5}>
            {(list) =>
              list.length === 0 ? (
                <EmptyState title="No registered models yet">
                  Run the <Link to="/pipelines">train_tabular</Link> pipeline: each run registers a new version as{" "}
                  <span className="mono">@challenger</span>.
                </EmptyState>
              ) : (
                <div className="table-scroll">
                  <table className="list" data-testid="models-table">
                    <thead>
                      <tr>
                        <th scope="col">
                          <span className="sr-only">Compare</span>
                        </th>
                        <th scope="col">Model</th>
                        <th scope="col">Version</th>
                        <th scope="col">Aliases</th>
                        <th scope="col">Family</th>
                        {shownMetrics(list).map((m) => (
                          <th key={m.key} scope="col" className="num" title={m.hint ?? m.key}>
                            {m.label}
                          </th>
                        ))}
                        <th scope="col">Feature snapshot</th>
                        <th scope="col">Created</th>
                        <th scope="col">
                          <span className="sr-only">Actions</span>
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {list.flatMap((m) =>
                        m.versions.map((v) => (
                          <VersionRow
                            key={`${m.name}/${v.version}`}
                            model={m}
                            v={v}
                            metrics={shownMetrics(list)}
                            canEdit={canEdit}
                            selected={selected.some((s) => s.runId === v.run_id)}
                            onToggle={() => v.run_id && toggle({ model: m.name, version: v.version, runId: v.run_id })}
                            onOpen={open}
                          />
                        )),
                      )}
                    </tbody>
                  </table>
                </div>
              )
            }
          </QueryView>
          {!canEdit && <p className="muted small">Promoting a version to champion requires the engineer role.</p>}
        </Card>
      )}
      {st?.configured && hasRole(user, "analyst") && models.data?.some(canBeAsked) && (
        <Card title="Ask a model">
          <p className="muted small">
            Fill in what you know about one case and leave the rest empty. The assistant can do this too: ask it in your own words.
          </p>
          <AskModel models={models.data} />
        </Card>
      )}
      {st?.configured && hasRole(user, "analyst") && (models.data?.length ?? 0) > 0 && (
        <Card title="Try a model">
          <p className="muted small">
            Online predictions from a registered model (default <span className="mono">@champion</span>), the same as batch_inference
            gives for the same features. API: <span className="mono">POST /api/ml/models/&lt;name&gt;/predict</span>.
          </p>
          <PredictPanel models={models.data!} />
        </Card>
      )}
      {st?.configured && (
        <Card title="Compare runs">
          <CompareView selected={selected} />
        </Card>
      )}
    </div>
  );
}

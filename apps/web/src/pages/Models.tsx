import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { MlCompare, MlModel, MlModelVersion } from "../api/types";
import { Icon } from "../components/Icon";
import { Card, EmptyState, PageHeader, QueryView } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { fmtRelative } from "../lib/format";
import { bestIndex, canPromote, fmtMetric, higherIsBetter, KEY_METRICS, mlflowUrl, runLink } from "../lib/ml";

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
  canEdit,
  selected,
  onToggle,
  onOpen,
}: {
  model: MlModel;
  v: MlModelVersion;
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
        </span>
      </td>
      <td className="small">{family}</td>
      {KEY_METRICS.map((m) => (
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
                        {KEY_METRICS.map((m) => (
                          <th key={m.key} scope="col" className="num" title={m.key}>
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
      {st?.configured && (
        <Card title="Compare runs">
          <CompareView selected={selected} />
        </Card>
      )}
    </div>
  );
}

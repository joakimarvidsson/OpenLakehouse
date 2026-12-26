import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { Pipeline, PipelineParam } from "../api/types";
import { FlowGraph, stepGraph } from "../components/FlowGraph";
import { Icon } from "../components/Icon";
import { RealData } from "../components/RealData";
import { isActiveRun, RunsTable } from "../components/Runs";
import { Card, Dialog, EmptyState, PageHeader, QueryView, StatusChip } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { fmtRelative } from "../lib/format";
import { clampRetries } from "../lib/orchestration";
import { EnvironmentField } from "../components/EnvironmentField";
import { PROD, useCatalogEnv } from "../lib/environment";

type Kind = "number" | "integer" | "boolean" | "json" | "date" | "text";

function paramKind(p: PipelineParam): Kind {
  const t = (p.type ?? "").toLowerCase();
  if (/^(int|integer|long)$/.test(t)) return "integer";
  if (/^(float|double|number|decimal)$/.test(t)) return "number";
  if (/^(bool|boolean)$/.test(t)) return "boolean";
  if (/^(list|array|dict|object|json)/.test(t)) return "json";
  if (t === "date") return "date";
  return "text";
}

function initialValue(p: PipelineParam): string | boolean {
  const k = paramKind(p);
  if (k === "boolean") return p.default === true || p.default === "true";
  if (p.default === null || p.default === undefined) return "";
  return k === "json" ? JSON.stringify(p.default) : String(p.default);
}

export function coerceParams(params: PipelineParam[], values: Record<string, string | boolean>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const p of params) {
    const v = values[p.name];
    const k = paramKind(p);
    if (k === "boolean") out[p.name] = Boolean(v);
    else if (v === "" || v === undefined) continue; // let the server apply its default
    else if (k === "integer") out[p.name] = parseInt(String(v), 10);
    else if (k === "number") out[p.name] = Number(v);
    else if (k === "json") out[p.name] = JSON.parse(String(v));
    else out[p.name] = v;
  }
  return out;
}

function RunDialog({ pipeline, open, onClose }: { pipeline: Pipeline; open: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [values, setValues] = useState<Record<string, string | boolean>>(() =>
    Object.fromEntries(pipeline.params.map((p) => [p.name, initialValue(p)])),
  );
  const [retries, setRetries] = useState("0");
  const [retryDelay, setRetryDelay] = useState("60");
  const { env: currentEnv } = useCatalogEnv();
  const [environment, setEnvironment] = useState(currentEnv);
  const [formError, setFormError] = useState<string | null>(null);
  const start = useMutation({
    mutationFn: (params: Record<string, unknown>) => {
      const max_retries = clampRetries(retries);
      const opts = max_retries > 0 ? { max_retries, retry_delay_s: Math.max(0, Math.min(3600, parseInt(retryDelay, 10) || 0)) } : {};
      return api.startRun(pipeline.name, params, environment === PROD ? opts : { ...opts, environment });
    },
    onSuccess: (run) => {
      void qc.invalidateQueries({ queryKey: ["runs"] });
      void qc.invalidateQueries({ queryKey: ["pipelines"] });
      onClose();
      navigate(`/pipelines/runs/${encodeURIComponent(run.id)}`);
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setFormError(null);
    let params: Record<string, unknown>;
    try {
      params = coerceParams(pipeline.params, values);
    } catch (err) {
      setFormError(`Invalid JSON parameter: ${errorMessage(err)}`);
      return;
    }
    start.mutate(params);
  };
  return (
    <Dialog
      title={`Run ${pipeline.title || pipeline.name}`}
      open={open}
      onClose={onClose}
      testId="run-dialog"
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" form={`run-form-${pipeline.name}`} className="btn btn-primary" disabled={start.isPending} data-testid="run-confirm">
            <Icon name="play" /> {start.isPending ? "Starting…" : "Start run"}
          </button>
        </>
      }
    >
      <form id={`run-form-${pipeline.name}`} className="form" onSubmit={submit} data-testid="run-params-form">
        {pipeline.params.length === 0 && <p className="muted">This pipeline has no parameters.</p>}
        {pipeline.params.map((p) => {
          const k = paramKind(p);
          const v = values[p.name];
          return (
            <label key={p.name} className={`field${k === "boolean" ? " field-check" : ""}`}>
              {k === "boolean" ? (
                <>
                  <input
                    type="checkbox"
                    checked={Boolean(v)}
                    onChange={(e) => setValues((s) => ({ ...s, [p.name]: e.target.checked }))}
                    data-testid={`param-${p.name}`}
                  />
                  <span>
                    <span className="mono">{p.name}</span>
                  </span>
                </>
              ) : (
                <>
                  <span>
                    <span className="mono">{p.name}</span> <span className="muted small">({p.type})</span>
                  </span>
                  <input
                    type={k === "integer" || k === "number" ? "number" : k === "date" ? "date" : "text"}
                    step={k === "integer" ? 1 : k === "number" ? "any" : undefined}
                    value={String(v ?? "")}
                    placeholder={p.default != null ? `default: ${typeof p.default === "object" ? JSON.stringify(p.default) : String(p.default)}` : ""}
                    onChange={(e) => setValues((s) => ({ ...s, [p.name]: e.target.value }))}
                    data-testid={`param-${p.name}`}
                    className={k === "json" ? "mono" : undefined}
                  />
                </>
              )}
              {p.description && <small className="muted">{p.description}</small>}
            </label>
          );
        })}
        <EnvironmentField value={environment} onChange={setEnvironment} testId="run-environment" />
        <div className="row-wrap">
          <label className="field">
            <span>Automatic retries</span>
            <input
              type="number"
              min={0}
              max={10}
              step={1}
              value={retries}
              onChange={(e) => setRetries(e.target.value)}
              data-testid="run-retries"
            />
          </label>
          <label className="field">
            <span>Retry delay (s)</span>
            <input
              type="number"
              min={0}
              max={3600}
              step={1}
              value={retryDelay}
              disabled={clampRetries(retries) === 0}
              onChange={(e) => setRetryDelay(e.target.value)}
              data-testid="run-retry-delay"
            />
          </label>
        </div>
        <small className="muted">A failed run is re-queued up to this many times (0–10).</small>
        {(formError || start.isError) && (
          <div className="banner banner-err" role="alert">
            {formError ?? errorMessage(start.error)}
          </div>
        )}
      </form>
    </Dialog>
  );
}

function PipelineCard({ p, canRun }: { p: Pipeline; canRun: boolean }) {
  const [running, setRunning] = useState(false);
  const statusByStep = Object.fromEntries((p.last_run?.steps ?? []).map((s) => [s.name, s.status]));
  const g = stepGraph(p.steps, statusByStep);
  return (
    <Card
      testId={`pipeline-${p.name}`}
      title={
        <span className="title-row">
          {p.title || p.name}
          {p.domain && <span className="chip chip-muted">{p.domain}</span>}
        </span>
      }
      actions={
        <button
          type="button"
          className="btn btn-primary btn-sm"
          disabled={!canRun}
          title={canRun ? "Start a run" : "Running pipelines requires the engineer role"}
          onClick={() => setRunning(true)}
          data-testid="pipeline-run"
          data-pipeline={p.name}
        >
          <Icon name="play" /> Run
        </button>
      }
    >
      <div className="stack">
        {p.description && <p className="muted">{p.description}</p>}
        <div className="row-wrap small">
          <span className="mono muted">{p.name}</span>
          <span className="muted">· {p.steps.length} steps</span>
          {p.params.length > 0 && <span className="muted">· params: {p.params.map((x) => x.name).join(", ")}</span>}
          <span className="toolbar-spacer" />
          {p.last_run ? (
            <span className="row-wrap">
              <span className="muted">Last run</span>
              <StatusChip status={p.last_run.status} testId="pipeline-last-status" />
              <Link to={`/pipelines/runs/${encodeURIComponent(p.last_run.id)}`}>{fmtRelative(p.last_run.created_at)}</Link>
            </span>
          ) : (
            <span className="muted">Never run</span>
          )}
        </div>
        {p.steps.length > 0 ? <FlowGraph nodes={g.nodes} edges={g.edges} height={180} testId="pipeline-graph" /> : <EmptyState title="No steps defined" />}
      </div>
      {running && <RunDialog pipeline={p} open={running} onClose={() => setRunning(false)} />}
    </Card>
  );
}

export default function PipelinesPage() {
  const user = useUser();
  const canRun = hasRole(user, "engineer");
  const [filter, setFilter] = useState("");
  const pipelines = useQuery({ queryKey: ["pipelines"], queryFn: api.pipelines });
  const runs = useQuery({
    queryKey: ["runs", filter],
    queryFn: () => api.runs(filter || undefined, 50),
    refetchInterval: (q) => (q.state.data?.some(isActiveRun) ? 3000 : false),
  });
  const active = runs.data?.filter(isActiveRun).length ?? 0;

  return (
    <div className="page">
      <PageHeader
        title="Pipelines"
        subtitle="Declarative ingestion and transformation pipelines"
        actions={
          <>
            {!canRun && <span className="muted small">Running pipelines requires the engineer role.</span>}
            {canRun && (
              <Link to="/connections?ingest=1" className="btn btn-sm" data-testid="pipelines-ingest-link">
                <Icon name="upload" /> Ingest data
              </Link>
            )}
            <Link to="/schedules" className="btn btn-sm" data-testid="pipelines-schedules-link">
              <Icon name="clock" /> Schedules &amp; backfills
            </Link>
          </>
        }
      />
      <QueryView q={pipelines}>
        {(list) =>
          list.length === 0 ? (
            <EmptyState title="No pipelines registered" />
          ) : (
            <div className="grid-pipelines">
              {list.map((p) => (
                <PipelineCard key={p.name} p={p} canRun={canRun} />
              ))}
            </div>
          )
        }
      </QueryView>
      <RealData />
      <Card
        title={
          <span className="title-row">
            Runs {active > 0 && <span className="chip chip-info">{active} active · refreshing every 3s</span>}
          </span>
        }
        actions={
          <label className="inline-field">
            <span>Pipeline</span>
            <select value={filter} onChange={(e) => setFilter(e.target.value)} data-testid="runs-filter">
              <option value="">All</option>
              {pipelines.data?.map((p) => (
                <option key={p.name} value={p.name}>
                  {p.title || p.name}
                </option>
              ))}
            </select>
          </label>
        }
      >
        <QueryView q={runs}>{(list) => <RunsTable runs={list} />}</QueryView>
      </Card>
    </div>
  );
}

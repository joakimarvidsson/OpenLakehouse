import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { BackfillUnit, Pipeline, Run, Schedule } from "../api/types";
import { Icon } from "../components/Icon";
import { BackfillProgress, RunsTable } from "../components/Runs";
import { Card, EmptyState, PageHeader, QueryView, StatusChip, Tabs } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { fmtDate, fmtNumber, fmtRelative } from "../lib/format";
import { backfillRange, clampRetries, fmtUntil, parseParamsJson } from "../lib/orchestration";
import { EnvironmentField } from "../components/EnvironmentField";
import { PROD, useCatalogEnv } from "../lib/environment";

const ENGINEER_NOTE = "Managing schedules and backfills requires the engineer role.";

function timeZones(): string[] {
  try {
    const supported = (Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf;
    if (supported) return ["UTC", ...supported("timeZone").filter((z) => z !== "UTC")];
  } catch {
    /* older runtime */
  }
  return ["UTC"];
}

function runPath(id: string) {
  return `/pipelines/runs/${encodeURIComponent(id)}`;
}

function OrchestrationStatusBar() {
  const q = useQuery({ queryKey: ["orchestration-status"], queryFn: api.orchestrationStatus, refetchInterval: 10_000 });
  if (!q.data) return null;
  const s = q.data;
  return (
    <Card testId="orchestration-status">
      <div className="stack">
        <div className="stats">
          <span className="stat">
            <span className="muted">Scheduler</span>
            <StatusChip status={s.scheduler_alive ? "up" : "down"} testId="orchestration-scheduler" />
          </span>
          <span className="stat">
            <span className="muted">Executor</span> <span className="mono">{s.executor}</span>
          </span>
          <span className="stat">
            <span className="muted">Last tick</span> <span title={s.last_tick ?? ""}>{fmtRelative(s.last_tick)}</span>
          </span>
          <span className="stat">
            <span className="muted">Enabled schedules</span> <strong className="tabular">{fmtNumber(s.schedules_enabled)}</strong>
          </span>
          <span className="stat">
            <span className="muted">Backfills running</span> <strong className="tabular">{fmtNumber(s.backfills_running)}</strong>
          </span>
          <span className="stat">
            <span className="muted">Active runs</span> <strong className="tabular">{fmtNumber(s.active_runs.length)}</strong>
          </span>
        </div>
        {s.last_error && (
          <div className="banner banner-warn mono-wrap" role="status">
            Scheduler error: {s.last_error}
          </div>
        )}
      </div>
    </Card>
  );
}

// ---------------------------------------------------------------- schedules

/** Split the watched-tables input into identifiers. */
export function splitTables(text: string): string[] {
  return text
    .split(/[\s,]+/)
    .map((t) => t.trim())
    .filter(Boolean);
}

export function CreateScheduleForm({ pipelines }: { pipelines: Pipeline[] }) {
  const qc = useQueryClient();
  const zones = useMemo(timeZones, []);
  const [name, setName] = useState("");
  const [pipeline, setPipeline] = useState("");
  const [cron, setCron] = useState("");
  const [triggerType, setTriggerType] = useState<"cron" | "table" | "file">("cron");
  const [watch, setWatch] = useState("");
  const [timezone, setTimezone] = useState("UTC");
  const [retries, setRetries] = useState("0");
  const [retryDelay, setRetryDelay] = useState("60");
  const [params, setParams] = useState("");
  const [enabled, setEnabled] = useState(true);
  const { env: currentEnv } = useCatalogEnv();
  const [environment, setEnvironment] = useState(currentEnv);
  const [formError, setFormError] = useState<string | null>(null);
  const selected = pipeline || pipelines[0]?.name || "";

  const create = useMutation({
    mutationFn: (p: Record<string, unknown>) =>
      api.createSchedule({
        name: name.trim(),
        pipeline: selected,
        ...(triggerType === "table"
          ? { watch_tables: splitTables(watch) }
          : triggerType === "file"
            ? { watch_path: watch.trim() }
            : { cron: cron.trim() }),
        timezone: timezone.trim() || "UTC",
        params: p,
        enabled,
        max_retries: clampRetries(retries),
        retry_delay_s: Math.max(0, Math.min(3600, parseInt(retryDelay, 10) || 0)),
        ...(environment === PROD ? {} : { environment }),
      }),
    onSuccess: () => {
      setName("");
      setCron("");
      setWatch("");
      setParams("");
      setRetries("0");
      void qc.invalidateQueries({ queryKey: ["schedules"] });
      void qc.invalidateQueries({ queryKey: ["orchestration-status"] });
    },
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    setFormError(null);
    create.reset();
    let p: Record<string, unknown>;
    try {
      p = parseParamsJson(params);
    } catch (err) {
      setFormError(errorMessage(err));
      return;
    }
    create.mutate(p);
  };
  const error = formError ?? (create.isError ? errorMessage(create.error) : null);

  return (
    <form className="form" onSubmit={submit} data-testid="create-schedule-form" autoComplete="off">
      <label className="field">
        <span>Name</span>
        <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={128} placeholder="nightly-markets" data-testid="schedule-name" />
      </label>
      <label className="field">
        <span>Pipeline</span>
        <select value={selected} onChange={(e) => setPipeline(e.target.value)} data-testid="schedule-pipeline">
          {pipelines.map((p) => (
            <option key={p.name} value={p.name}>
              {p.title || p.name}
            </option>
          ))}
        </select>
      </label>
      <div className="row-wrap">
        <label className="field">
          <span>Trigger</span>
          <select value={triggerType} onChange={(e) => setTriggerType(e.target.value as "cron" | "table" | "file")} data-testid="schedule-trigger-type">
            <option value="cron">Cron</option>
            <option value="table">Table change</option>
            <option value="file">File arrival</option>
          </select>
        </label>
        {triggerType === "cron" ? (
          <label className="field">
            <span>Cron</span>
            <input
              value={cron}
              onChange={(e) => setCron(e.target.value)}
              required
              className="mono"
              placeholder="0 6 * * *"
              data-testid="schedule-cron"
            />
          </label>
        ) : triggerType === "file" ? (
          <label className="field field-grow">
            <span>Landing files (one run per new file, passed as source)</span>
            <input
              value={watch}
              onChange={(e) => setWatch(e.target.value)}
              required
              className="mono"
              placeholder="landing/orders/*.csv"
              data-testid="schedule-watch-path"
            />
          </label>
        ) : (
          <label className="field field-grow">
            <span>Watched tables (namespace.table, comma separated)</span>
            <input
              value={watch}
              onChange={(e) => setWatch(e.target.value)}
              required
              className="mono"
              placeholder="slv_markets.ohlcv_daily"
              data-testid="schedule-watch-tables"
            />
          </label>
        )}
        <label className="field">
          <span>Time zone</span>
          <input
            value={timezone}
            onChange={(e) => setTimezone(e.target.value)}
            list="schedule-timezones"
            data-testid="schedule-timezone"
          />
          <datalist id="schedule-timezones">
            {zones.map((z) => (
              <option key={z} value={z} />
            ))}
          </datalist>
        </label>
      </div>
      <small className="muted">
        Five fields: minute hour day-of-month month day-of-week, e.g. <span className="mono">0 6 * * *</span> (daily 06:00) or{" "}
        <span className="mono">*/15 * * * 1-5</span>.
      </small>
      <EnvironmentField value={environment} onChange={setEnvironment} testId="schedule-environment" />
      <div className="row-wrap">
        <label className="field">
          <span>Retries</span>
          <input type="number" min={0} max={10} step={1} value={retries} onChange={(e) => setRetries(e.target.value)} data-testid="schedule-retries" />
        </label>
        <label className="field">
          <span>Retry delay (s)</span>
          <input type="number" min={0} max={3600} step={1} value={retryDelay} onChange={(e) => setRetryDelay(e.target.value)} data-testid="schedule-retry-delay" />
        </label>
      </div>
      <label className="field">
        <span>Parameters (JSON, optional)</span>
        <textarea
          value={params}
          onChange={(e) => setParams(e.target.value)}
          rows={2}
          className="mono"
          placeholder='{"symbols": 12}'
          data-testid="schedule-params"
        />
      </label>
      <label className="field field-check">
        <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} data-testid="schedule-enabled" />
        <span>Enabled</span>
      </label>
      {error && (
        <div className="banner banner-err mono-wrap" role="alert" data-testid="schedule-error">
          {error}
        </div>
      )}
      {create.isSuccess && (
        <div className="banner banner-ok" role="status">
          Schedule “{create.data.name}” created.
        </div>
      )}
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={!name.trim() || !(triggerType === "cron" ? cron.trim() : watch.trim()) || !selected || create.isPending} data-testid="schedule-create">
          <Icon name="plus" /> {create.isPending ? "Creating…" : "Create schedule"}
        </button>
      </div>
    </form>
  );
}

function ScheduleRow({
  s,
  canMutate,
  selected,
  onSelect,
  onTriggered,
}: {
  s: Schedule;
  canMutate: boolean;
  selected: boolean;
  onSelect: () => void;
  onTriggered: (run: Run) => void;
}) {
  const qc = useQueryClient();
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ["schedules"] });
    void qc.invalidateQueries({ queryKey: ["orchestration-status"] });
  };
  const toggle = useMutation({ mutationFn: (enabled: boolean) => api.updateSchedule(s.id, { enabled }), onSuccess: refresh });
  const trigger = useMutation({
    mutationFn: () => api.triggerSchedule(s.id),
    onSuccess: (run) => {
      refresh();
      void qc.invalidateQueries({ queryKey: ["runs"] });
      void qc.invalidateQueries({ queryKey: ["schedule-runs", s.id] });
      onTriggered(run);
    },
  });
  const remove = useMutation({ mutationFn: () => api.deleteSchedule(s.id), onSuccess: refresh });
  const err = toggle.error ?? trigger.error ?? remove.error;
  const busy = toggle.isPending || trigger.isPending || remove.isPending;

  return (
    <tr data-testid="schedule-row" data-schedule-name={s.name} className={selected ? "row-selected" : undefined}>
      <td>
        <button type="button" className="btn btn-ghost btn-xs" onClick={onSelect} aria-pressed={selected} title="Show this schedule's runs">
          <strong>{s.name}</strong>
        </button>
        {s.environment && s.environment !== "prod" && (
          <span className="env-chip" data-testid="schedule-env">
            {s.environment}
          </span>
        )}
        {err && (
          <div className="err small" role="alert" data-testid="schedule-row-error">
            {errorMessage(err)}
          </div>
        )}
      </td>
      <td>{s.pipeline}</td>
      <td className="nowrap">
        {s.trigger_type === "file" ? (
          <span className="small" data-testid="schedule-watch-value" title={s.last_checked_at ? `last checked ${fmtDate(s.last_checked_at)}` : undefined}>
            new files: <span className="mono">{s.watch_path}</span>
            {(s.pending_files ?? 0) > 0 && <span className="chip chip-warn">{s.pending_files} queued</span>}
          </span>
        ) : s.trigger_type === "table" ? (
          <span className="small" data-testid="schedule-watch-value" title={s.last_checked_at ? `last checked ${fmtDate(s.last_checked_at)}` : undefined}>
            on change: <span className="mono">{(s.watch_tables ?? []).join(", ")}</span>
          </span>
        ) : (
          <>
            <span className="mono" data-testid="schedule-cron-value">
              {s.cron}
            </span>{" "}
            <span className="muted small">{s.timezone}</span>
          </>
        )}
      </td>
      <td data-testid="schedule-next" title={s.next_run_at ? fmtDate(s.next_run_at) : undefined}>
        {s.enabled ? (
          s.next_run_at ? (
            <>
              {fmtUntil(s.next_run_at)}
              <div className="muted small">{fmtDate(s.next_run_at)}</div>
            </>
          ) : s.trigger_type === "table" ? (
            <span className="muted small">on the next table change</span>
          ) : s.trigger_type === "file" ? (
            <span className="muted small">when a new file lands</span>
          ) : (
            "—"
          )
        ) : (
          <span className="muted">paused</span>
        )}
      </td>
      <td>
        {s.last_run_id ? (
          <span className="row-wrap">
            <StatusChip status={s.last_run_status} testId="schedule-last-status" />
            <Link to={runPath(s.last_run_id)} className="small">
              {fmtRelative(s.last_fired_at)}
            </Link>
          </span>
        ) : (
          <span className="muted">never</span>
        )}
        {s.skipped_count > 0 && (
          <div className="muted small" title="Fires skipped because the previous run was still active">
            {fmtNumber(s.skipped_count)} skipped
          </div>
        )}
      </td>
      <td className="small">{s.max_retries > 0 ? `${s.max_retries} × ${s.retry_delay_s}s` : "—"}</td>
      <td>
        <label className="inline-field">
          <input
            type="checkbox"
            role="switch"
            checked={s.enabled}
            disabled={!canMutate || busy}
            aria-label={`${s.enabled ? "Disable" : "Enable"} schedule ${s.name}`}
            title={canMutate ? undefined : ENGINEER_NOTE}
            onChange={(e) => toggle.mutate(e.target.checked)}
            data-testid="schedule-toggle"
          />
          <span>{s.enabled ? "on" : "off"}</span>
        </label>
      </td>
      <td className="actions">
        {canMutate && (
          <span className="row-wrap">
            <button
              type="button"
              className="btn btn-sm"
              disabled={busy || s.trigger_type === "file"}
              onClick={() => trigger.mutate()}
              data-testid="schedule-trigger"
              title={s.trigger_type === "file" ? "Runs once per arriving file" : "Start a run now"}
            >
              <Icon name="play" /> {trigger.isPending ? "Starting…" : "Run now"}
            </button>
            <button
              type="button"
              className="btn btn-sm btn-danger"
              disabled={busy}
              aria-label={`Delete schedule ${s.name}`}
              onClick={() => {
                if (window.confirm(`Delete schedule “${s.name}”?`)) remove.mutate();
              }}
              data-testid="schedule-delete"
            >
              <Icon name="trash" />
            </button>
          </span>
        )}
      </td>
    </tr>
  );
}

function ScheduleRuns({ s }: { s: Schedule }) {
  const runs = useQuery({
    queryKey: ["schedule-runs", s.id],
    queryFn: () => api.scheduleRuns(s.id, 20),
    refetchInterval: (q) => (q.state.data?.some((r) => r.status === "queued" || r.status === "running") ? 3000 : false),
  });
  return (
    <Card title={`Runs of ${s.name}`} testId="schedule-runs">
      <QueryView q={runs}>{(list) => <RunsTable runs={list} showPipeline={false} />}</QueryView>
    </Card>
  );
}

function SchedulesTab({ canMutate, pipelines }: { canMutate: boolean; pipelines: Pipeline[] }) {
  const [params, setParams] = useSearchParams();
  const selectedId = params.get("schedule");
  const [triggered, setTriggered] = useState<Run | null>(null);
  const schedules = useQuery({
    queryKey: ["schedules"],
    queryFn: api.schedules,
    // Next-run and last-run status move on their own; keep the list fresh.
    refetchInterval: 15_000,
  });
  const select = (id: string | null) =>
    setParams(
      (p) => {
        const next = new URLSearchParams(p);
        if (id) next.set("schedule", id);
        else next.delete("schedule");
        return next;
      },
      { replace: true },
    );
  const selected = schedules.data?.find((s) => s.id === selectedId) ?? null;

  return (
    <div className="stack">
      <Card title="Schedules">
          {triggered && (
            <div className="banner banner-ok" role="status" data-testid="schedule-triggered">
              Started run{" "}
              <Link to={runPath(triggered.id)} className="mono">
                {triggered.id.slice(0, 8)}
              </Link>{" "}
              of {triggered.pipeline}.
            </div>
          )}
          <QueryView q={schedules}>
            {(list) =>
              list.length === 0 ? (
                <EmptyState title="No schedules yet">{canMutate ? "Create one to run a pipeline on a cron." : ENGINEER_NOTE}</EmptyState>
              ) : (
                <div className="table-scroll">
                  <table className="list" data-testid="schedules-table">
                    <thead>
                      <tr>
                        <th scope="col">Name</th>
                        <th scope="col">Pipeline</th>
                        <th scope="col">Trigger</th>
                        <th scope="col">Next run</th>
                        <th scope="col">Last run</th>
                        <th scope="col">Retries</th>
                        <th scope="col">Enabled</th>
                        <th scope="col">
                          <span className="sr-only">Actions</span>
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {list.map((s) => (
                        <ScheduleRow
                          key={s.id}
                          s={s}
                          canMutate={canMutate}
                          selected={s.id === selectedId}
                          onSelect={() => select(s.id === selectedId ? null : s.id)}
                          onTriggered={setTriggered}
                        />
                      ))}
                    </tbody>
                  </table>
                </div>
              )
            }
          </QueryView>
      </Card>
      <div className="grid-2">
        <Card title="Create schedule">
          {canMutate ? (
            pipelines.length ? (
              <CreateScheduleForm pipelines={pipelines} />
            ) : (
              <EmptyState title="No pipelines registered" />
            )
          ) : (
            <p className="muted">{ENGINEER_NOTE}</p>
          )}
        </Card>
        {selected ? (
          <ScheduleRuns s={selected} />
        ) : (
          <Card title="Schedule runs">
            <p className="muted">Select a schedule name to see its recent runs.</p>
          </Card>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- backfills

const dateParams = (p: Pipeline | undefined) => (p?.params ?? []).filter((x) => (x.type ?? "").toLowerCase() === "date").map((x) => x.name);

function CreateBackfillForm({ pipelines }: { pipelines: Pipeline[] }) {
  const qc = useQueryClient();
  const eligible = pipelines.filter((p) => dateParams(p).length >= 2);
  const [pipeline, setPipeline] = useState("");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [unit, setUnit] = useState<BackfillUnit>("month");
  const [size, setSize] = useState("1");
  const [retries, setRetries] = useState("0");
  const [params, setParams] = useState("");
  const [startParam, setStartParam] = useState("");
  const [endParam, setEndParam] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const selected = pipeline || eligible[0]?.name || "";
  const def = eligible.find((p) => p.name === selected);
  const dates = dateParams(def);
  const sp = startParam && dates.includes(startParam) ? startParam : dates.includes("start_date") ? "start_date" : (dates[0] ?? "");
  const ep = endParam && dates.includes(endParam) ? endParam : dates.includes("end_date") ? "end_date" : (dates[1] ?? "");

  const create = useMutation({
    mutationFn: (p: Record<string, unknown>) =>
      api.createBackfill({
        pipeline: selected,
        start,
        end,
        unit,
        size: Math.max(1, parseInt(size, 10) || 1),
        start_param: sp,
        end_param: ep,
        params: p,
        max_retries: clampRetries(retries),
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["backfills"] });
      void qc.invalidateQueries({ queryKey: ["orchestration-status"] });
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setFormError(null);
    create.reset();
    if (start && end && start > end) {
      setFormError("Start date must be on or before the end date.");
      return;
    }
    let p: Record<string, unknown>;
    try {
      p = parseParamsJson(params);
    } catch (err) {
      setFormError(errorMessage(err));
      return;
    }
    create.mutate(p);
  };
  const error = formError ?? (create.isError ? errorMessage(create.error) : null);

  if (eligible.length === 0) return <EmptyState title="No pipeline has start/end date parameters" />;
  return (
    <form className="form" onSubmit={submit} data-testid="create-backfill-form" autoComplete="off">
      <label className="field">
        <span>Pipeline</span>
        <select value={selected} onChange={(e) => setPipeline(e.target.value)} data-testid="backfill-pipeline">
          {eligible.map((p) => (
            <option key={p.name} value={p.name}>
              {p.title || p.name}
            </option>
          ))}
        </select>
      </label>
      <div className="row-wrap">
        <label className="field">
          <span>Start</span>
          <input type="date" value={start} onChange={(e) => setStart(e.target.value)} required data-testid="backfill-start" />
        </label>
        <label className="field">
          <span>End</span>
          <input type="date" value={end} onChange={(e) => setEnd(e.target.value)} required data-testid="backfill-end" />
        </label>
      </div>
      <div className="row-wrap">
        <label className="field">
          <span>Window</span>
          <select value={unit} onChange={(e) => setUnit(e.target.value as BackfillUnit)} data-testid="backfill-unit">
            <option value="day">day</option>
            <option value="week">week</option>
            <option value="month">month</option>
          </select>
        </label>
        <label className="field">
          <span>Size</span>
          <input type="number" min={1} max={366} step={1} value={size} onChange={(e) => setSize(e.target.value)} data-testid="backfill-size" />
        </label>
        <label className="field">
          <span>Retries</span>
          <input type="number" min={0} max={10} step={1} value={retries} onChange={(e) => setRetries(e.target.value)} data-testid="backfill-retries" />
        </label>
      </div>
      {dates.length > 2 && (
        <div className="row-wrap">
          <label className="field">
            <span>Start parameter</span>
            <select value={sp} onChange={(e) => setStartParam(e.target.value)}>
              {dates.map((d) => (
                <option key={d}>{d}</option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>End parameter</span>
            <select value={ep} onChange={(e) => setEndParam(e.target.value)}>
              {dates.map((d) => (
                <option key={d}>{d}</option>
              ))}
            </select>
          </label>
        </div>
      )}
      <small className="muted">
        One run per window; each sets <span className="mono">{sp || "start"}</span> and <span className="mono">{ep || "end"}</span>. Windows run one
        after another.
      </small>
      <label className="field">
        <span>Other parameters (JSON, optional)</span>
        <textarea value={params} onChange={(e) => setParams(e.target.value)} rows={2} className="mono" placeholder='{"symbols": 12}' data-testid="backfill-params" />
      </label>
      {error && (
        <div className="banner banner-err mono-wrap" role="alert" data-testid="backfill-error">
          {error}
        </div>
      )}
      {create.isSuccess && (
        <div className="banner banner-ok" role="status" data-testid="backfill-created" data-backfill-id={create.data.id}>
          Backfill started with {create.data.total} window{create.data.total === 1 ? "" : "s"}.{" "}
          <Link to={`/schedules/backfills/${encodeURIComponent(create.data.id)}`}>View</Link>
        </div>
      )}
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={!selected || !start || !end || create.isPending} data-testid="backfill-create">
          <Icon name="play" /> {create.isPending ? "Starting…" : "Start backfill"}
        </button>
      </div>
    </form>
  );
}

function BackfillsTab({ canMutate, pipelines }: { canMutate: boolean; pipelines: Pipeline[] }) {
  const backfills = useQuery({
    queryKey: ["backfills"],
    queryFn: () => api.backfills(50),
    refetchInterval: (q) => (q.state.data?.some((b) => b.status === "running") ? 3000 : 15_000),
  });
  return (
    <div className="stack">
      <Card title="Backfills">
        <QueryView q={backfills}>
          {(list) =>
            list.length === 0 ? (
              <EmptyState title="No backfills yet">Backfills run a pipeline once per date window over a historical range.</EmptyState>
            ) : (
              <div className="table-scroll">
                <table className="list" data-testid="backfills-table">
                  <thead>
                    <tr>
                      <th scope="col">Backfill</th>
                      <th scope="col">Pipeline</th>
                      <th scope="col">Range</th>
                      <th scope="col">Status</th>
                      <th scope="col">Progress</th>
                      <th scope="col">Created</th>
                    </tr>
                  </thead>
                  <tbody>
                    {list.map((b) => (
                      <tr key={b.id} data-testid="backfill-row" data-backfill-id={b.id}>
                        <td>
                          <Link to={`/schedules/backfills/${encodeURIComponent(b.id)}`} className="mono" data-testid="backfill-link">
                            {b.id.slice(0, 8)}
                          </Link>
                        </td>
                        <td>{b.pipeline}</td>
                        <td className="mono small nowrap">{backfillRange(b)}</td>
                        <td>
                          <StatusChip status={b.status} testId="backfill-status" />
                          {b.error && <div className="err small">{b.error}</div>}
                        </td>
                        <td style={{ minWidth: 120 }}>
                          <BackfillProgress completed={b.completed} total={b.total} />
                        </td>
                        <td title={fmtDate(b.created_at)}>
                          {fmtRelative(b.created_at)}
                          <div className="muted small">{b.created_by}</div>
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
      <div className="grid-2">
        <Card title="New backfill">{canMutate ? <CreateBackfillForm pipelines={pipelines} /> : <p className="muted">{ENGINEER_NOTE}</p>}</Card>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- page

const TABS = [
  { id: "schedules", label: "Schedules" },
  { id: "backfills", label: "Backfills" },
];

export default function SchedulesPage() {
  const user = useUser();
  const canMutate = hasRole(user, "engineer");
  const [params, setParams] = useSearchParams();
  const requested = params.get("tab");
  const tab = TABS.some((t) => t.id === requested) ? requested! : "schedules";
  const pipelines = useQuery({ queryKey: ["pipelines"], queryFn: api.pipelines, staleTime: 60_000 });

  return (
    <div className="page">
      <PageHeader
        title="Schedules & backfills"
        subtitle="Run pipelines on a cron, or once per window over a historical date range"
        actions={!canMutate && <span className="muted small">{ENGINEER_NOTE}</span>}
      />
      <OrchestrationStatusBar />
      <Tabs tabs={TABS} active={tab} onChange={(id) => setParams({ tab: id }, { replace: true })} testIdPrefix="orchestration-tab" />
      <div role="tabpanel" className="tabpanel">
        <QueryView q={pipelines}>
          {(list) =>
            tab === "backfills" ? <BackfillsTab canMutate={canMutate} pipelines={list} /> : <SchedulesTab canMutate={canMutate} pipelines={list} />
          }
        </QueryView>
      </div>
    </div>
  );
}

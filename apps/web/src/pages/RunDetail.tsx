import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { Run, RunLog } from "../api/types";
import { FlowGraph, stepGraph } from "../components/FlowGraph";
import { Icon } from "../components/Icon";
import { isActiveRun } from "../components/Runs";
import { Card, EmptyState, ErrorState, KeyValues, PageHeader, Skeleton, StatusChip } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { durationBetween, fmtDate, fmtDuration, fmtNumber, fmtRelative } from "../lib/format";
import { attemptLabel, canCancelRun, canRetryRun, isPendingRetry, triggerLabel } from "../lib/orchestration";

const LOG_POLL_MS = 1500;

/** Polls `/logs?after=<seq>` and appends new lines; keeps polling while `active`, then does one final fetch. */
function useRunLogs(runId: string, active: boolean) {
  const [logs, setLogs] = useState<RunLog[]>([]);
  const [error, setError] = useState<string | null>(null);
  const lastSeq = useRef(0);

  useEffect(() => {
    setLogs([]);
    lastSeq.current = 0;
  }, [runId]);

  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      try {
        const batch = await api.runLogs(runId, lastSeq.current);
        if (!alive) return;
        setError(null);
        if (batch.length) {
          const fresh = batch.filter((l) => l.seq > lastSeq.current);
          if (fresh.length) {
            lastSeq.current = fresh.reduce((m, l) => Math.max(m, l.seq), lastSeq.current);
            setLogs((prev) => [...prev, ...fresh]);
          }
        }
        // Drain quickly when a full page came back.
        if (active || batch.length > 0) timer = setTimeout(tick, batch.length >= 500 ? 50 : LOG_POLL_MS);
      } catch (err) {
        if (!alive) return;
        setError(errorMessage(err));
        if (active) timer = setTimeout(tick, LOG_POLL_MS * 2);
      }
    };
    void tick();
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
    };
  }, [runId, active]);

  return { logs, error };
}

function LogViewer({ logs, error, active }: { logs: RunLog[]; error: string | null; active: boolean }) {
  const [follow, setFollow] = useState(true);
  const [level, setLevel] = useState("all");
  const box = useRef<HTMLDivElement>(null);
  const shown = level === "all" ? logs : logs.filter((l) => l.level.toLowerCase() === level);

  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [shown.length, follow]);

  return (
    <div className="stack">
      <div className="toolbar">
        <label className="inline-field">
          <span>Level</span>
          <select value={level} onChange={(e) => setLevel(e.target.value)}>
            <option value="all">All</option>
            <option value="debug">Debug</option>
            <option value="info">Info</option>
            <option value="warning">Warning</option>
            <option value="error">Error</option>
          </select>
        </label>
        <label className="inline-field">
          <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} />
          <span>Follow</span>
        </label>
        <span className="muted small">
          {fmtNumber(logs.length)} lines{active ? " · live" : ""}
        </span>
      </div>
      {error && (
        <div className="banner banner-err" role="alert">
          Log polling failed: {error}
        </div>
      )}
      <div className="logs" ref={box} data-testid="run-logs" role="log" aria-live="off" tabIndex={0}>
        {shown.length === 0 ? (
          <div className="muted">{active ? "Waiting for log output…" : "No log lines."}</div>
        ) : (
          shown.map((l) => (
            <div key={l.seq} className={`log log-${l.level.toLowerCase()}`}>
              <span className="log-at">{new Date(l.at).toLocaleTimeString()}</span>
              <span className="log-level">{l.level.toUpperCase()}</span>
              {l.step && <span className="log-step">[{l.step}]</span>}
              <span className="log-msg">{l.message}</span>
            </div>
          ))
        )}
      </div>
    </div>
  );
}

/** Retry (finished runs) and Cancel (queued runs) for engineers and above. */
function RunActions({ run }: { run: Run }) {
  const user = useUser();
  const canMutate = hasRole(user, "engineer");
  const qc = useQueryClient();
  const navigate = useNavigate();
  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ["runs"] });
    void qc.invalidateQueries({ queryKey: ["run", run.id] });
    void qc.invalidateQueries({ queryKey: ["pipelines"] });
  };
  const retry = useMutation({
    mutationFn: () => api.retryRun(run.id),
    onSuccess: (next) => {
      invalidate();
      navigate(`/pipelines/runs/${encodeURIComponent(next.id)}`);
    },
  });
  const cancel = useMutation({ mutationFn: () => api.cancelRun(run.id), onSuccess: invalidate });
  if (!canMutate) return null;
  const err = retry.error ?? cancel.error;
  return (
    <div className="row-wrap">
      {canRetryRun(run) && (
        <button type="button" className="btn btn-sm" disabled={retry.isPending} onClick={() => retry.mutate()} data-testid="run-retry">
          <Icon name="refresh" /> {retry.isPending ? "Retrying…" : "Retry"}
        </button>
      )}
      {canCancelRun(run) && (
        <button
          type="button"
          className="btn btn-sm btn-danger"
          disabled={cancel.isPending}
          onClick={() => window.confirm("Cancel this queued run?") && cancel.mutate()}
          data-testid="run-cancel"
        >
          <Icon name="stop" /> {cancel.isPending ? "Cancelling…" : "Cancel run"}
        </button>
      )}
      {err && (
        <span className="err small" role="alert" data-testid="run-action-error">
          {errorMessage(err)}
        </span>
      )}
    </div>
  );
}

function TriggerValue({ r }: { r: Run }) {
  const label = triggerLabel(r);
  if (r.trigger === "backfill" && r.backfill_id)
    return <Link to={`/schedules/backfills/${encodeURIComponent(r.backfill_id)}`}>{label}</Link>;
  if (r.trigger === "schedule" && r.schedule_id)
    return <Link to={`/schedules?schedule=${encodeURIComponent(r.schedule_id)}`}>{label}</Link>;
  return <>{label}</>;
}

/** Written by the assistant after a scheduled run failed (ADR-0071). */
export function Explanation({ e }: { e: NonNullable<Run["explanation"]> }) {
  return (
    <Card title="Why it failed, according to the assistant" testId="run-explanation">
      <p style={{ whiteSpace: "pre-wrap" }}>{e.text}</p>
      <p className="muted small">
        Written by {e.model ?? "the assistant"} {fmtRelative(e.created_at)}. It can be wrong, so check the log.
        {e.same_as && (
          <>
            {" "}
            The same error stopped <Link to={`/pipelines/runs/${encodeURIComponent(e.same_as)}`}>an earlier run</Link>, and this was written
            for that one.
          </>
        )}
      </p>
    </Card>
  );
}

/** What the assistant is asked about a failed build of SQL models; it answers with a change to review (ADR-0073). */
const fixQuestion = (runId: string) =>
  `Run ${runId} of sql_models failed. Find the SQL model that caused it and propose a change that fixes it.`;

export default function RunDetailPage() {
  const user = useUser();
  const { runId = "" } = useParams();
  const run = useQuery({
    queryKey: ["run", runId],
    queryFn: () => api.run(runId),
    refetchInterval: (q) => {
      const d = q.state.data;
      if (d && isActiveRun(d)) return 3000;
      // The explanation of a fresh failure can take the local model some minutes.
      const fresh = d?.finished_at && Date.now() - Date.parse(d.finished_at) < 15 * 60_000;
      return d?.status === "failed" && !d.explanation && fresh ? 15_000 : false;
    },
  });
  const pipelines = useQuery({ queryKey: ["pipelines"], queryFn: api.pipelines, staleTime: 60_000 });
  const active = run.data ? isActiveRun(run.data) : true;
  const { logs, error } = useRunLogs(runId, active);

  if (run.isPending) return <Skeleton lines={8} />;
  if (run.isError) return <ErrorState error={run.error} onRetry={() => void run.refetch()} title={`Cannot load run ${runId}`} />;
  const r = run.data;
  const def = pipelines.data?.find((p) => p.name === r.pipeline);
  const statusByStep = Object.fromEntries(r.steps.map((s) => [s.name, s.status]));
  const graph = def ? stepGraph(def.steps, statusByStep) : stepGraph(r.steps.map((s) => ({ name: s.name, inputs: [], outputs: [] })), statusByStep);

  return (
    <div className="page">
      <div className="crumbs">
        <Link to="/pipelines">Pipelines</Link> / <span>{def?.title ?? r.pipeline}</span> / <span className="mono">{r.id}</span>
      </div>
      <PageHeader
        title={
          <span className="title-row">
            Run of {def?.title ?? r.pipeline} <StatusChip status={r.status} testId="run-detail-status" />
            {r.environment && r.environment !== "prod" && (
              <span className="env-chip" data-testid="run-detail-env">
                {r.environment}
              </span>
            )}
          </span>
        }
        subtitle={<span className="mono">{r.id}</span>}
        actions={<RunActions run={r} />}
      />
      {isPendingRetry(r) && (
        <div className="banner banner-warn" role="status" data-testid="run-retry-pending">
          Automatic retry ({attemptLabel(r, true)}) is scheduled {fmtRelative(r.not_before)} ({fmtDate(r.not_before)}).
        </div>
      )}
      {r.error && (
        <div className="banner banner-err mono-wrap" role="alert" data-testid="run-error">
          {r.error}{" "}
          <Link
            to={`/assistant?q=${encodeURIComponent(`Why did run ${r.id} of ${r.pipeline} fail, and what should I check?`)}`}
            data-testid="run-explain"
          >
            Ask the assistant why
          </Link>
          {r.pipeline === "sql_models" && hasRole(user, "engineer") && (
            <>
              {" · "}
              <Link to={`/assistant?q=${encodeURIComponent(fixQuestion(r.id))}`} data-testid="run-fix">
                Let it propose a fix
              </Link>
            </>
          )}
        </div>
      )}
      {r.explanation && <Explanation e={r.explanation} />}
      <div className="grid-2">
        <Card title="Details">
          <KeyValues
            items={[
              ["Pipeline", <Link to="/pipelines">{r.pipeline}</Link>],
              ["Triggered by", r.triggered_by ?? "—"],
              ["Trigger", <span data-testid="run-detail-trigger"><TriggerValue r={r} /></span>],
              ["Attempt", <span data-testid="run-detail-attempt">{attemptLabel(r, true)}</span>],
              ...(r.retry_of
                ? ([
                    [
                      "Retry of",
                      <Link to={`/pipelines/runs/${encodeURIComponent(r.retry_of)}`} className="mono" data-testid="run-retry-of">
                        {r.retry_of}
                      </Link>,
                    ],
                  ] as [string, ReactNode][])
                : []),
              ...(r.executor
                ? ([
                    [
                      "Executor",
                      <span data-testid="run-detail-executor">
                        {r.executor === "dagster" ? "Dagster" : "In-process"}
                        {r.external_url && r.external_run_id ? (
                          <>
                            {" · "}
                            <a href={r.external_url} target="_blank" rel="noopener noreferrer" className="mono" data-testid="run-external-link">
                              {r.external_run_id.slice(0, 8)}
                            </a>
                          </>
                        ) : null}
                      </span>,
                    ],
                  ] as [string, ReactNode][])
                : []),
              ["Created", fmtDate(r.created_at)],
              ["Started", fmtDate(r.started_at)],
              ["Finished", fmtDate(r.finished_at)],
              ["Duration", r.started_at ? fmtDuration(durationBetween(r.started_at, r.finished_at)) : "—"],
              [
                "Parameters",
                Object.keys(r.params ?? {}).length ? <code className="mono wrap">{JSON.stringify(r.params)}</code> : <span className="muted">none</span>,
              ],
            ]}
          />
        </Card>
        <Card title="Step graph">
          {graph.nodes.length ? <FlowGraph nodes={graph.nodes} edges={graph.edges} height={220} testId="run-graph" /> : <EmptyState title="No steps" />}
        </Card>
      </div>
      <Card title="Steps">
        {r.steps.length === 0 ? (
          <EmptyState title="No steps have started yet" />
        ) : (
          <div className="table-scroll">
            <table className="list" data-testid="run-steps">
              <thead>
                <tr>
                  <th scope="col">Step</th>
                  <th scope="col">Status</th>
                  <th scope="col">Started</th>
                  <th scope="col" className="num">
                    Duration
                  </th>
                  <th scope="col" className="num">
                    Rows in
                  </th>
                  <th scope="col" className="num">
                    Rows out
                  </th>
                  <th scope="col">Snapshot</th>
                  <th scope="col">Message</th>
                </tr>
              </thead>
              <tbody>
                {r.steps.map((s) => (
                  <tr key={s.name} data-testid="run-step">
                    <td className="mono">{s.name}</td>
                    <td>
                      <StatusChip status={s.status} testId="step-status" />
                    </td>
                    <td>{fmtDate(s.started_at)}</td>
                    <td className="num tabular">{s.started_at ? fmtDuration(durationBetween(s.started_at, s.finished_at)) : "—"}</td>
                    <td className="num tabular">{fmtNumber(s.rows_in)}</td>
                    <td className="num tabular">{fmtNumber(s.rows_out)}</td>
                    <td className="mono muted">{s.snapshot_id ?? "—"}</td>
                    <td className="small">{s.message ?? ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
      <Card title="Logs">
        <LogViewer logs={logs} error={error} active={active} />
      </Card>
    </div>
  );
}

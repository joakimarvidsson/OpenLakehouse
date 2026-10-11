import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { RunLog } from "../api/types";
import { FlowGraph, stepGraph } from "../components/FlowGraph";
import { isActiveRun } from "../components/Runs";
import { Card, EmptyState, ErrorState, KeyValues, PageHeader, Skeleton, StatusChip } from "../components/ui";
import { durationBetween, fmtDate, fmtDuration, fmtNumber } from "../lib/format";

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

export default function RunDetailPage() {
  const { runId = "" } = useParams();
  const run = useQuery({
    queryKey: ["run", runId],
    queryFn: () => api.run(runId),
    refetchInterval: (q) => (q.state.data && isActiveRun(q.state.data) ? 3000 : false),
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
          </span>
        }
        subtitle={<span className="mono">{r.id}</span>}
      />
      {r.error && (
        <div className="banner banner-err mono-wrap" role="alert" data-testid="run-error">
          {r.error}
        </div>
      )}
      <div className="grid-2">
        <Card title="Details">
          <KeyValues
            items={[
              ["Pipeline", <Link to="/pipelines">{r.pipeline}</Link>],
              ["Triggered by", r.triggered_by ?? "—"],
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

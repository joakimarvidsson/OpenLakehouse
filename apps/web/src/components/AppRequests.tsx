import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ComponentProps } from "react";
import { Link } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { ActionRequest, ColumnChange, ColumnEffect, MetricIn } from "../api/types";
import { hasRole, useUser } from "../lib/auth";
import { fmtRelative } from "../lib/format";
import { BuildNow } from "./BuildNow";
import { ColumnEffectList } from "./ColumnChanges";
import { MetricChange } from "./MetricChange";
import { ProjectChange, type ProjectChangePayload } from "./ProjectChange";
import { ModelChange } from "./ModelChange";
import { Card } from "./ui";

/** One line saying what a request would do. */
export function describeRequest(r: ActionRequest): string {
  if (r.kind === "pipeline_run") {
    const params = r.payload.params as Record<string, unknown> | undefined;
    const shown = params && Object.keys(params).length ? ` with ${JSON.stringify(params)}` : "";
    return `Start pipeline ${String(r.payload.pipeline)}${shown}`;
  }
  if (r.kind === "schedule") {
    return `Schedule pipeline ${String(r.payload.pipeline)} as “${String(r.payload.name)}” (${String(r.payload.cron)}, ${String(r.payload.timezone)})`;
  }
  if (r.kind === "model_tests") {
    const n = ((r.payload.tests as unknown[] | undefined) ?? []).length;
    return `Add ${n} data test${n === 1 ? "" : "s"} to model ${String(r.payload.project)}/${String(r.payload.model)}`;
  }
  if (r.kind === "sql_model") return `Create SQL model ${String(r.payload.name)} in project ${String(r.payload.project)}`;
  if (r.kind === "model_edit") return `Change SQL model ${String(r.payload.name)} in project ${String(r.payload.project)}`;
  if (r.kind === "project_files") {
    const n = (r.payload as unknown as ProjectChangePayload).changes.length;
    return `Make ${n} change${n === 1 ? "" : "s"} to project ${String(r.payload.project)}`;
  }
  if (r.kind === "metric") return `${r.payload.before ? "Change" : "Define"} metric ${(r.payload.metric as MetricIn).name}`;
  if (r.kind === "table_columns") return `Change the columns of ${String(r.payload.namespace)}.${String(r.payload.table)}`;
  if (r.kind === "dashboard") {
    const n = ((r.payload.widgets as unknown[] | undefined) ?? []).length;
    return `Create dashboard “${String(r.payload.name)}” with ${n} widget${n === 1 ? "" : "s"}`;
  }
  const cols = Object.keys((r.payload.columns as Record<string, string> | undefined) ?? {});
  const parts = [r.payload.comment !== undefined ? "the table description" : "", cols.length ? `${cols.length} column description${cols.length > 1 ? "s" : ""}` : ""];
  return `Update ${parts.filter(Boolean).join(" and ")} of ${String(r.payload.namespace)}.${String(r.payload.table)}`;
}

/** One data test in words, e.g. "unique(symbol)" or "expression: close_usd >= 0". */
export function describeTest(t: Record<string, unknown>): string {
  const warn = t.warn_only ? " (warn only)" : "";
  if (t.type === "expression") return `expression: ${String(t.expression)}${warn}`;
  if (t.type === "min_rows") return `at least ${String(t.min_rows)} rows${warn}`;
  if (t.type === "accepted_values") return `${String(t.column)} in ${JSON.stringify(t.values)}${warn}`;
  return `${String(t.type)}(${String(t.column)})${warn}`;
}

function Details({ r }: { r: ActionRequest }) {
  if (r.kind === "schedule") {
    const params = r.payload.params as Record<string, unknown> | undefined;
    return (
      <ul className="muted small">
        {r.payload.next_run_at !== undefined && <li>First run: {String(r.payload.next_run_at)}</li>}
        {params && Object.keys(params).length > 0 && <li>Parameters: {JSON.stringify(params)}</li>}
      </ul>
    );
  }
  if (r.kind === "model_tests") {
    const tests = (r.payload.tests as Record<string, unknown>[] | undefined) ?? [];
    return (
      <ul className="muted small">
        {tests.map((t, i) => (
          <li key={i}>
            <code>{describeTest(t)}</code>
          </li>
        ))}
      </ul>
    );
  }
  if (r.kind === "sql_model") {
    return (
      <>
        {Boolean(r.payload.description) && <p className="muted small">{String(r.payload.description)}</p>}
        <pre className="code small">{String(r.payload.sql)}</pre>
      </>
    );
  }
  if (r.kind === "model_edit") return <ModelChange p={r.payload as unknown as ComponentProps<typeof ModelChange>["p"]} />;
  if (r.kind === "project_files") return <ProjectChange p={r.payload as unknown as ProjectChangePayload} />;
  if (r.kind === "table_columns")
    return <ColumnEffectList changes={r.payload.changes as ColumnChange[]} effect={r.payload as unknown as ColumnEffect} />;
  if (r.kind === "metric") return <MetricChange p={r.payload as unknown as ComponentProps<typeof MetricChange>["p"]} />;
  if (r.kind === "dashboard") {
    const widgets = (r.payload.widgets as { title: string; sql: string; chart: { type: string } }[] | undefined) ?? [];
    return (
      <ul className="muted small">
        {widgets.map((w, i) => (
          <li key={i}>
            {w.title} ({w.chart.type})<pre className="code small">{w.sql}</pre>
          </li>
        ))}
      </ul>
    );
  }
  if (r.kind !== "table_docs") return null;
  const cols = (r.payload.columns as Record<string, string> | undefined) ?? {};
  return (
    <ul className="muted small">
      {r.payload.comment !== undefined && <li>Table: {String(r.payload.comment) || "(remove the description)"}</li>}
      {Object.entries(cols).map(([c, d]) => (
        <li key={c}>
          <code>{c}</code>: {d || "(remove)"}
        </li>
      ))}
    </ul>
  );
}

/** Requests that connected apps made through MCP write tools (ADR-0052). Nothing happens until you approve. */
export function AppRequests() {
  const me = useUser();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["actions", "pending"], queryFn: () => api.actions("pending"), retry: false });
  const [always, setAlways] = useState<Record<string, boolean>>({});
  const decide = useMutation({
    mutationFn: ({ id, approve }: { id: string; approve: boolean }) =>
      approve ? api.approveAction(id, Boolean(always[id])) : api.rejectAction(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["actions"] }),
  });
  const list = Array.isArray(q.data) ? q.data : [];
  const last = decide.data;
  if (list.length === 0 && !last) return null;
  const canApprove = hasRole(me, "engineer");
  return (
    <Card title="Requests from connected apps" testId="app-requests">
      <div className="stack">
        <p className="muted small">AI tools you connected asked for these changes. Nothing happens until you approve; approving runs it as you.</p>
        {decide.isError && (
          <div className="banner banner-err" role="alert">
            {errorMessage(decide.error)}
          </div>
        )}
        {last && (
          <div className={`banner ${last.status === "approved" ? "banner-ok" : "banner-err"}`} role="status" data-testid="app-request-result">
            {last.status === "approved" && last.kind === "pipeline_run" && last.result?.run_id ? (
              <>
                Started. <Link to={`/pipelines/runs/${String(last.result.run_id)}`}>Open the run</Link>
              </>
            ) : last.status === "approved" && last.kind === "dashboard" && last.result?.dashboard_id ? (
              <>
                Created. <Link to={`/dashboards/${String(last.result.dashboard_id)}`}>Open the dashboard</Link>
              </>
            ) : last.status === "approved" && (last.kind === "sql_model" || last.kind === "model_edit") ? (
              <>
                {last.kind === "sql_model" ? "Created." : "Changed."} <Link to="/transforms">Open Transforms</Link>{" "}
                <BuildNow key={last.id} project={String(last.payload.project)} models={[String(last.payload.name)]} />
              </>
            ) : last.status === "approved" && last.kind === "project_files" ? (
              <>
                Saved. What was replaced is in the history of each model, dashboard and notebook. <Link to="/transforms">Open Transforms</Link>{" "}
                <BuildNow key={last.id} project={String(last.payload.project)} models={(last.result?.models as string[] | undefined) ?? []} />
              </>
            ) : last.status === "approved" && last.kind === "table_columns" ? (
              <>
                Changed. <Link to={`/data/${String(last.payload.namespace)}/${String(last.payload.table)}?tab=schema`}>Open the table</Link>, where you
                can also go back.
              </>
            ) : last.status === "approved" && last.kind === "metric" ? (
              <>
                Done. <Link to={`/metrics?metric=${encodeURIComponent(String(last.result?.metric))}`}>See its values</Link>
              </>
            ) : last.status === "approved" ? (
              "Done."
            ) : last.status === "rejected" ? (
              "Rejected. The app is told when it checks."
            ) : (
              `Failed: ${String(last.result?.error ?? last.status)}`
            )}
          </div>
        )}
        {list.map((r) => (
          <div key={r.id} className="stack" data-testid={`app-request-${r.id}`}>
            <div>
              <strong>{describeRequest(r)}</strong>
              <div className="muted small">
                {r.client} · {fmtRelative(r.created_at)} · “{r.reason}”
              </div>
              <Details r={r} />
              {r.kind === "pipeline_run" && (
                <label className="muted small row-wrap">
                  <input
                    type="checkbox"
                    checked={Boolean(always[r.id])}
                    onChange={(e) => setAlways((a) => ({ ...a, [r.id]: e.target.checked }))}
                    data-testid={`app-request-always-${r.id}`}
                  />
                  Always allow {r.client} to start this run with these parameters (up to 6 an hour; remove in Settings, Connected apps)
                </label>
              )}
            </div>
            <div className="row-wrap">
              <button
                type="button"
                className="btn btn-sm btn-primary"
                disabled={!canApprove || decide.isPending}
                title={canApprove ? undefined : "Approving changes needs the engineer role"}
                onClick={() => decide.mutate({ id: r.id, approve: true })}
                data-testid={`app-request-approve-${r.id}`}
              >
                Approve
              </button>
              <button
                type="button"
                className="btn btn-sm"
                disabled={decide.isPending}
                onClick={() => decide.mutate({ id: r.id, approve: false })}
                data-testid={`app-request-reject-${r.id}`}
              >
                Reject
              </button>
            </div>
          </div>
        ))}
      </div>
    </Card>
  );
}

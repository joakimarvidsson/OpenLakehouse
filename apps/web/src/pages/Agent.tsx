import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";
import { api } from "../api/endpoints";
import type { AgentMessage, AgentProposal, AgentStep, AgentTurn, ChartSpec, Conversation } from "../api/types";
import { BuildNow } from "../components/BuildNow";
import AddFiles from "../components/AddFiles";
import { AppRequests, describeTest } from "../components/AppRequests";
import { CheckedAnswer } from "../components/CheckedAnswer";
import { describeAlert, describeUsual } from "../components/MetricAlerts";
import { MetricChange } from "../components/MetricChange";
import { ModelChange, SqlDiff } from "../components/ModelChange";
import { browserTimezone, ScheduledQuestions, when } from "../components/ScheduledQuestions";
import { EmptyState, ErrorState, PageHeader, QueryView, Spinner } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";

interface Entry {
  message: AgentMessage;
  turn?: AgentTurn;
}

function MemoryProposal({ note }: { note: string }) {
  const qc = useQueryClient();
  const save = useMutation({
    mutationFn: () => api.saveAgentMemory(note),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["agent-memories"] }),
  });
  return (
    <div className="card agent-proposal" data-testid="agent-proposal">
      <strong>Remember this?</strong>
      <p className="small">{note}</p>
      {save.isSuccess ? (
        <span className="small" data-testid="agent-memory-saved">
          Saved. The assistant will use it in later conversations.
        </span>
      ) : (
        <button className="btn btn-sm" disabled={save.isPending} onClick={() => save.mutate()} data-testid="agent-save-memory">
          Remember
        </button>
      )}
      {save.isError && <ErrorState error={save.error} title="Could not save the note" />}
    </div>
  );
}

/** A SQL model the assistant drafted (ADR-0058): created only when an engineer confirms it. */
function ModelProposal({ p, canCreate }: { p: Extract<AgentProposal, { kind: "model" }>; canCreate: boolean }) {
  const qc = useQueryClient();
  const create = useMutation({
    mutationFn: () => api.createSqlModel(p.project, { name: p.name, sql: p.sql, description: p.description }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["sql-models", p.project] }),
  });
  return (
    <div className="card agent-proposal" data-testid="agent-proposal">
      <strong>
        New SQL model {p.name} in {p.project}
      </strong>
      {p.description && <p className="small">{p.description}</p>}
      <pre className="code small">{p.sql}</pre>
      {create.isSuccess ? (
        <span className="small" data-testid="agent-model-created">
          Created: <Link to="/transforms">open Transforms</Link>. <BuildNow project={p.project} models={[p.name]} />
        </span>
      ) : (
        <button
          className="btn btn-sm btn-primary"
          disabled={!canCreate || create.isPending}
          onClick={() => create.mutate()}
          data-testid="agent-create-model"
        >
          {create.isPending ? "Creating" : "Create model"}
        </button>
      )}
      {create.isError && <ErrorState error={create.error} title="Could not create the model" />}
    </div>
  );
}

/** New SQL for an existing model (ADR-0061), shown as a diff. Refused by the server if the model changed meanwhile. */
function ModelEditProposal({ p, canEdit }: { p: Extract<AgentProposal, { kind: "model_edit" }>; canEdit: boolean }) {
  const qc = useQueryClient();
  const apply = useMutation({
    mutationFn: () => api.updateSqlModel(p.project, p.name, { sql: p.sql, expected_sql: p.base_sql }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["sql-models", p.project] });
      void qc.invalidateQueries({ queryKey: ["sql-model-graph", p.project] });
    },
  });
  return (
    <div className="card agent-proposal" data-testid="agent-proposal">
      <strong>
        Change SQL model {p.name} in {p.project}
      </strong>
      {p.summary && <p className="small">{p.summary}</p>}
      <ModelChange p={p} />
      {apply.isSuccess ? (
        <span className="small" data-testid="agent-model-applied">
          Applied: <Link to="/transforms">open Transforms</Link>. <BuildNow project={p.project} models={[p.name]} />
        </span>
      ) : (
        <button
          className="btn btn-sm btn-primary"
          disabled={!canEdit || apply.isPending}
          onClick={() => apply.mutate()}
          data-testid="agent-apply-model"
        >
          {apply.isPending ? "Applying" : "Apply change"}
        </button>
      )}
      {apply.isError && <ErrorState error={apply.error} title="Could not change the model" />}
    </div>
  );
}

/** Chart settings in words, e.g. "bar of total by customer". */
function chartText(c: ChartSpec): string {
  return `${c.type}${c.y.length ? ` of ${c.y.join(", ")}` : ""}${c.x ? ` by ${c.x}` : ""}`;
}

/** One widget to add to a dashboard or change on it (ADR-0062). Refused if the widget changed meanwhile. */
function WidgetProposal({ p, canEdit }: { p: Extract<AgentProposal, { kind: "widget" }>; canEdit: boolean }) {
  const qc = useQueryClient();
  const apply = useMutation({
    mutationFn: () => {
      const body = { title: p.title, sql: p.sql, chart: p.chart };
      return p.widget_id && p.base
        ? api.updateWidget(p.dashboard_id, p.widget_id, { ...body, expected_updated_at: p.base.updated_at })
        : api.addWidget(p.dashboard_id, { ...body, position: p.position ?? undefined });
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["dashboard", p.dashboard_id] });
      void qc.invalidateQueries({ queryKey: ["dashboards"] });
    },
  });
  const [was, now] = [p.base ? `${p.base.title}: ${chartText(p.base.chart)}` : null, `${p.title}: ${chartText(p.chart)}`];
  return (
    <div className="card agent-proposal" data-testid="agent-proposal">
      <strong>
        {p.base ? `Change widget “${p.base.title}” on ${p.dashboard}` : `Add a widget to ${p.dashboard}`}
      </strong>
      <p className="small" data-testid="agent-widget-chart">
        {was !== null && was !== now ? `${was} → ${now}` : now}
      </p>
      {p.base && p.base.sql !== p.sql ? (
        <SqlDiff before={p.base.sql} after={p.sql} testId="agent-widget-diff" />
      ) : (
        !p.base && <pre className="code small">{p.sql}</pre>
      )}
      {apply.isSuccess ? (
        <Link to={`/dashboards/${p.dashboard_id}`} data-testid="agent-widget-link">
          Dashboard updated: open it
        </Link>
      ) : (
        <button
          className="btn btn-sm btn-primary"
          disabled={!canEdit || apply.isPending}
          onClick={() => apply.mutate()}
          data-testid="agent-apply-widget"
        >
          {apply.isPending ? "Applying" : p.base ? "Apply change" : "Add widget"}
        </button>
      )}
      {apply.isError && <ErrorState error={apply.error} title="Could not change the dashboard" />}
    </div>
  );
}

/** A dashboard the assistant drafted (ADR-0059): created only when the user confirms it. */
function DashboardProposal({ p, canCreate }: { p: Extract<AgentProposal, { kind: "dashboard" }>; canCreate: boolean }) {
  const qc = useQueryClient();
  const create = useMutation({
    mutationFn: () => api.createDashboard({ name: p.name, description: p.description, widgets: p.widgets }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["dashboards"] }),
  });
  return (
    <div className="card agent-proposal" data-testid="agent-proposal">
      <strong>New dashboard: {p.name}</strong>
      {p.description && <p className="small">{p.description}</p>}
      <ul className="small">
        {p.widgets.map((w, i) => (
          <li key={i}>
            <details>
              <summary>
                {w.title} ({w.chart.type})
              </summary>
              <pre className="code small">{w.sql}</pre>
            </details>
          </li>
        ))}
      </ul>
      {create.data ? (
        <Link to={`/dashboards/${create.data.id}`} data-testid="agent-dashboard-link">
          Dashboard created: open it
        </Link>
      ) : (
        <button
          className="btn btn-sm btn-primary"
          disabled={!canCreate || create.isPending}
          onClick={() => create.mutate()}
          data-testid="agent-create-dashboard"
        >
          {create.isPending ? "Creating" : "Create dashboard"}
        </button>
      )}
      {create.isError && <ErrorState error={create.error} title="Could not create the dashboard" />}
    </div>
  );
}

/** A proposal card with one button that carries it out as the user (ADR-0065). */
function ConfirmProposal({
  title,
  children,
  action,
  busy,
  done,
  failed,
  allowed,
  apply,
  refresh,
}: {
  title: string;
  children: ReactNode;
  action: string;
  busy: string;
  done: ReactNode;
  failed: string;
  allowed: boolean;
  apply: () => Promise<unknown>;
  refresh: string[];
}) {
  const qc = useQueryClient();
  const m = useMutation({ mutationFn: apply, onSuccess: () => qc.invalidateQueries({ queryKey: refresh }) });
  return (
    <div className="card agent-proposal" data-testid="agent-proposal">
      <strong>{title}</strong>
      {children}
      {m.isSuccess ? (
        <span className="small" data-testid="agent-confirmed">
          {done}
        </span>
      ) : (
        <button
          className="btn btn-sm btn-primary"
          disabled={!allowed || m.isPending}
          onClick={() => m.mutate()}
          data-testid="agent-confirm"
        >
          {m.isPending ? busy : action}
        </button>
      )}
      {m.isError && <ErrorState error={m.error} title={failed} />}
    </div>
  );
}

function NotebookProposal({ p, allowed }: { p: Extract<AgentProposal, { kind: "notebook" }>; allowed: boolean }) {
  return (
    <ConfirmProposal
      title={`New notebook ${p.name} in ${p.project}`}
      action="Create notebook"
      busy="Creating"
      done={
        <>
          Notebook created: <Link to="/notebooks">open Notebooks</Link>.
        </>
      }
      failed="Could not create the notebook"
      allowed={allowed}
      apply={() => api.createNotebook(p.project, { name: p.name, source: p.source })}
      refresh={["notebooks"]}
    >
      <ol className="small">
        {p.steps.map((s, i) => (
          <li key={i}>
            <details>
              <summary>
                {s.title} ({s.chart.type})
              </summary>
              {s.text && <p>{s.text}</p>}
              <pre className="code small">{s.sql}</pre>
            </details>
          </li>
        ))}
      </ol>
    </ConfirmProposal>
  );
}

function ScheduleProposal({ p, allowed }: { p: Extract<AgentProposal, { kind: "schedule" }>; allowed: boolean }) {
  const { name, pipeline, cron, timezone, params, watch_path } = p;
  return (
    <ConfirmProposal
      title={watch_path ? "Load each new file" : `Schedule pipeline ${pipeline}`}
      action="Create schedule"
      busy="Creating"
      done={
        <>
          Schedule created: <Link to="/schedules">open Schedules</Link>.
        </>
      }
      failed="Could not create the schedule"
      allowed={allowed}
      apply={() => api.createSchedule(watch_path ? { name, pipeline, watch_path, params } : { name, pipeline, cron, timezone, params })}
      refresh={["schedules"]}
    >
      <p className="small">
        “{name}”:{" "}
        {watch_path ? (
          <>
            runs {pipeline} for each file that is uploaded later as <code>{watch_path}</code>. Files that are there now do not count.
          </>
        ) : (
          <>
            <code>{cron}</code> ({timezone}).{p.next_run_at && ` First run: ${new Date(p.next_run_at).toLocaleString()}.`}
          </>
        )}
      </p>
      {Object.keys(params).length > 0 && <pre className="code small">{JSON.stringify(params, null, 2)}</pre>}
    </ConfirmProposal>
  );
}

function QuestionScheduleProposal({ p }: { p: Extract<AgentProposal, { kind: "question_schedule" }> }) {
  const timezone = p.timezone ?? browserTimezone();
  return (
    <ConfirmProposal
      title="Ask this on a schedule"
      action="Schedule question"
      busy="Saving"
      done="Scheduled. The answers will be under Scheduled questions, and on the home page."
      failed="Could not schedule the question"
      allowed
      apply={() => api.createAgentTask({ question: p.question, cron: p.cron, timezone })}
      refresh={["agent-tasks"]}
    >
      <p className="small">
        “{p.question}”, {when({ cron: p.cron, timezone })}
      </p>
    </ConfirmProposal>
  );
}

function MetricAlertProposal({ p, allowed }: { p: Extract<AgentProposal, { kind: "metric_alert" }>; allowed: boolean }) {
  const timezone = p.alert.timezone ?? browserTimezone();
  const now = p.alert.measure === "change_pct" ? p.compared : p.value;
  const said = now === null ? "" : `${now.toLocaleString(undefined, { maximumFractionDigits: 2 })}${p.alert.measure === "change_pct" ? "%" : ""}${describeUsual(p.usual)}`;
  return (
    <ConfirmProposal
      title="Set an alert"
      action="Set alert"
      busy="Setting"
      done={
        <>
          Set. It will show on the home page and in the menu: <Link to={`/metrics?metric=${encodeURIComponent(p.alert.metric)}`}>see your alerts</Link>.
        </>
      }
      failed="Could not set the alert"
      allowed={allowed}
      apply={() => api.createMetricAlert({ ...p.alert, timezone })}
      refresh={["metric-alerts"]}
    >
      <p className="small">
        When {describeAlert({ ...p.alert, unit: "" })}. Checked {when({ cron: p.alert.cron, timezone })}.
      </p>
      <p className="muted small">{said ? `Now it is ${said}${p.reached ? ", so it shows at once" : ""}.` : "There is nothing to compare yet."}</p>
    </ConfirmProposal>
  );
}

function ModelTestsProposal({ p, allowed }: { p: Extract<AgentProposal, { kind: "model_tests" }>; allowed: boolean }) {
  return (
    <ConfirmProposal
      title={`Add data tests to SQL model ${p.model} in ${p.project}`}
      action={p.tests.length === 1 ? "Add test" : `Add ${p.tests.length} tests`}
      busy="Adding"
      done={
        <>
          Added. The project's next build runs them: <Link to="/transforms">open Transforms</Link>.
        </>
      }
      failed="Could not add the tests"
      allowed={allowed}
      apply={() => api.updateSqlModel(p.project, p.model, { add_tests: p.tests })}
      refresh={["sql-models", p.project]}
    >
      <ul className="small">
        {p.tests.map((t, i) => (
          <li key={i}>
            <code>{describeTest({ ...t })}</code>
          </li>
        ))}
      </ul>
    </ConfirmProposal>
  );
}

function TableDocsProposal({ p, allowed }: { p: Extract<AgentProposal, { kind: "table_docs" }>; allowed: boolean }) {
  const rows: [string, string, string][] = Object.entries(p.columns).map(([c, text]) => [c, p.base[c] ?? "", text]);
  if (p.comment !== null) rows.unshift(["Table", p.base[""] ?? "", p.comment]);
  return (
    <ConfirmProposal
      title={`Describe ${p.namespace}.${p.table}`}
      action="Save descriptions"
      busy="Saving"
      done="Descriptions saved."
      failed="Could not save the descriptions"
      allowed={allowed}
      apply={() =>
        api.setTableDocs(p.namespace, p.table, { comment: p.comment ?? undefined, columns: p.columns, expected: p.base })
      }
      refresh={["table", p.namespace, p.table]}
    >
      <ul className="small">
        {rows.map(([what, was, now], i) => (
          <li key={i}>
            <code>{what}</code>: {now}
            {was && <div className="muted">Replaces: {was}</div>}
          </li>
        ))}
      </ul>
    </ConfirmProposal>
  );
}

function MetricProposal({ p, allowed }: { p: Extract<AgentProposal, { kind: "metric" }>; allowed: boolean }) {
  return (
    <ConfirmProposal
      title={p.before ? `Change the metric ${p.metric.name}` : `Define the metric ${p.metric.name}`}
      action={p.before ? "Change metric" : "Create metric"}
      busy="Saving"
      done="Metric saved."
      failed="Could not save the metric"
      allowed={allowed}
      apply={() => (p.before ? api.updateMetric(p.metric) : api.createMetric(p.metric))}
      refresh={["metrics"]}
    >
      <MetricChange p={p} />
    </ConfirmProposal>
  );
}

/** Notes the assistant keeps about you (ADR-0057): you saved each one, and you can forget any of them. */
export function AgentMemories() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["agent-memories"], queryFn: api.agentMemories, retry: false });
  const forget = useMutation({
    mutationFn: api.forgetAgentMemory,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["agent-memories"] }),
  });
  const list = Array.isArray(q.data) ? q.data : [];
  if (list.length === 0) return null;
  return (
    <details className="small" data-testid="agent-memories">
      <summary>
        The assistant remembers {list.length} note{list.length === 1 ? "" : "s"} about you
      </summary>
      <ul>
        {list.map((m) => (
          <li key={m.id} data-testid={`agent-memory-${m.id}`}>
            {m.note}{" "}
            <button
              type="button"
              className="btn btn-sm"
              disabled={forget.isPending}
              onClick={() => forget.mutate(m.id)}
              data-testid={`agent-forget-${m.id}`}
            >
              Forget
            </button>
          </li>
        ))}
      </ul>
    </details>
  );
}

function Proposal({ p, canRun, canDraft }: { p: AgentProposal; canRun: boolean; canDraft: boolean }) {
  const start = useMutation({
    mutationFn: () => (p.kind === "pipeline_run" ? api.startRun(p.pipeline, p.params) : Promise.reject()),
  });
  if (p.kind === "memory") return <MemoryProposal note={p.note} />;
  if (p.kind === "model") return <ModelProposal p={p} canCreate={canRun} />;
  if (p.kind === "model_edit") return <ModelEditProposal p={p} canEdit={canRun} />;
  if (p.kind === "widget") return <WidgetProposal p={p} canEdit={canDraft} />;
  if (p.kind === "dashboard") return <DashboardProposal p={p} canCreate={canDraft} />;
  if (p.kind === "notebook") return <NotebookProposal p={p} allowed={canRun} />;
  if (p.kind === "schedule") return <ScheduleProposal p={p} allowed={canRun} />;
  if (p.kind === "question_schedule") return <QuestionScheduleProposal p={p} />;
  if (p.kind === "metric_alert") return <MetricAlertProposal p={p} allowed={canDraft} />;
  if (p.kind === "model_tests") return <ModelTestsProposal p={p} allowed={canRun} />;
  if (p.kind === "metric") return <MetricProposal p={p} allowed={canRun} />;
  if (p.kind === "table_docs") return <TableDocsProposal p={p} allowed={canRun} />;
  if (p.kind === "query")
    return (
      <div className="card agent-proposal" data-testid="agent-proposal">
        <strong>{p.title}</strong>
        <pre className="code small">{p.sql}</pre>
        <Link className="btn btn-sm" to={`/sql?sql=${encodeURIComponent(p.sql)}`} data-testid="agent-open-sql">
          Open in SQL editor
        </Link>
      </div>
    );
  return (
    <div className="card agent-proposal" data-testid="agent-proposal">
      <strong>Run pipeline {p.pipeline}</strong>
      <p className="small">{p.reason}</p>
      {Object.keys(p.params).length > 0 && <pre className="code small">{JSON.stringify(p.params, null, 2)}</pre>}
      {start.data ? (
        <Link to={`/pipelines/runs/${start.data.id}`} data-testid="agent-run-link">
          Run started: view it
        </Link>
      ) : (
        <button
          className="btn btn-sm btn-primary"
          disabled={!canRun || start.isPending}
          onClick={() => start.mutate()}
          data-testid="agent-approve-run"
        >
          {start.isPending ? "Starting" : "Approve and start"}
        </button>
      )}
      {start.isError && <ErrorState error={start.error} title="Could not start the run" />}
    </div>
  );
}

function Steps({ turn }: { turn: AgentTurn }) {
  if (turn.steps.length === 0) return null;
  return (
    <details className="small muted" data-testid="agent-steps">
      <summary>
        Used {turn.steps.length} tool{turn.steps.length === 1 ? "" : "s"}
      </summary>
      <ul>
        {turn.steps.map((s, i) => (
          <li key={i}>
            {s.ok ? "✓" : "✗"} <code>{s.tool}</code> {JSON.stringify(s.arguments)}
          </li>
        ))}
      </ul>
    </details>
  );
}

function toEntries(c: Conversation): Entry[] {
  return c.messages.map((m) =>
    m.role === "assistant"
      ? {
          message: { role: "assistant", content: m.content },
          turn: {
            answer: m.content,
            steps: m.steps ?? [],
            proposals: m.proposals ?? [],
            model: m.model ?? null,
            provider: m.provider ?? null,
            unverified: m.unverified ?? [],
            checked: m.checked ?? [],
            executes: false,
          },
        }
      : { message: { role: m.role, content: m.content } },
  );
}

function History({
  active,
  onOpen,
  onDeleted,
  disabled,
}: {
  active: string | null;
  onOpen: (id: string) => void;
  onDeleted: (id: string) => void;
  disabled: boolean;
}) {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["agent-conversations"], queryFn: api.conversations });
  const remove = useMutation({
    mutationFn: (id: string) => api.deleteConversation(id),
    onSuccess: (_, id) => {
      onDeleted(id);
      void qc.invalidateQueries({ queryKey: ["agent-conversations"] });
    },
  });
  return (
    <nav className="agent-history stack" aria-label="Saved conversations" data-testid="agent-history">
      <strong className="small">Conversations</strong>
      <QueryView q={list} lines={3}>
        {(items) =>
          items.length === 0 ? (
            <p className="muted small">Your conversations are saved here, visible only to you.</p>
          ) : (
            <ul className="plain">
              {items.map((c) => (
                <li key={c.id} className="row">
                  <button
                    type="button"
                    className={`btn btn-ghost btn-sm${c.id === active ? " active" : ""}`}
                    aria-current={c.id === active ? "true" : undefined}
                    onClick={() => onOpen(c.id)}
                    disabled={disabled}
                    title={c.title}
                    data-testid="agent-conversation"
                  >
                    {c.title.length > 40 ? `${c.title.slice(0, 40)}…` : c.title}
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    aria-label={`Delete conversation ${c.title}`}
                    onClick={() => remove.mutate(c.id)}
                    disabled={disabled || remove.isPending}
                    data-testid="agent-conversation-delete"
                  >
                    ×
                  </button>
                </li>
              ))}
            </ul>
          )
        }
      </QueryView>
    </nav>
  );
}

/** Questions that the loaded real data answers, for a conversation that has not begun (ADR-0128). */
function Ideas({ onAsk }: { onAsk: (q: string) => void }) {
  const q = useQuery({ queryKey: ["data-sources"], queryFn: api.dataSources, retry: false, staleTime: 60_000 });
  const ideas = (q.data ?? []).filter((s) => s.state === "loaded" && s.example).slice(0, 6);
  if (ideas.length === 0) return null;
  return (
    <div className="stack" data-testid="agent-ideas">
      <p className="muted small">Questions that your data answers:</p>
      <div className="row-wrap">
        {ideas.map((s) => (
          <button key={s.pipeline} type="button" className="btn btn-sm" onClick={() => onAsk(s.example!)}>
            {s.example}
          </button>
        ))}
      </div>
    </div>
  );
}

/**
 * Workspace agent (ADR-0045): a chat that looks things up with the platform's read-only tools as the signed-in
 * user. It never changes anything; queries and pipeline runs come back as proposals the user carries out.
 * Turns stream their tool steps as they happen and are saved to the user's conversations (ADR-0047).
 */
export default function AgentPage() {
  const user = useUser();
  const qc = useQueryClient();
  const status = useQuery({ queryKey: ["assistant-status"], queryFn: api.assistantStatus, staleTime: 60_000 });
  // A local model starts reading its instructions while you type (ADR-0063). Best effort: errors show when you ask.
  const local = Boolean(status.data?.configured && status.data.providers?.some((x) => x.local));
  useEffect(() => {
    if (local) api.warmAgent().catch(() => undefined);
  }, [local]);
  const [entries, setEntries] = useState<Entry[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [live, setLive] = useState<AgentStep[]>([]);
  const [params] = useSearchParams();
  const [text, setText] = useState(() => params.get("q")?.slice(0, 2000) ?? ""); // prefilled from links elsewhere
  const ask = useMutation({
    mutationFn: (history: AgentMessage[]) =>
      new Promise<AgentTurn>((resolve, reject) => {
        let settled = false;
        api
          .agentStream({ messages: history, conversation_id: conversationId }, (e) => {
            if (e.event === "step") setLive((s) => [...s, e.data as AgentStep]);
            else if (e.event === "turn") {
              settled = true;
              resolve(e.data as AgentTurn);
            } else if (e.event === "error") {
              settled = true;
              reject(new Error((e.data as { detail?: string })?.detail ?? "The agent failed"));
            }
          })
          .then(() => settled || reject(new Error("The answer was cut off; try again")), reject);
      }),
    onMutate: () => setLive([]),
    onSuccess: (turn) => {
      setEntries((e) => [...e, { message: { role: "assistant", content: turn.answer }, turn }]);
      if (turn.conversation_id) setConversationId(turn.conversation_id);
      void qc.invalidateQueries({ queryKey: ["agent-conversations"] });
    },
  });
  const open = useMutation({
    mutationFn: (id: string) => api.conversation(id),
    onSuccess: (c) => {
      setEntries(toEntries(c));
      setConversationId(c.id);
      ask.reset();
    },
  });
  const linked = params.get("conversation"); // from the home page
  const { mutate: openLinked } = open;
  useEffect(() => {
    if (linked) openLinked(linked);
  }, [linked, openLinked]);
  const reset = () => {
    setEntries([]);
    setConversationId(null);
    ask.reset();
  };

  const send = (q: string) => {
    const next = [...entries, { message: { role: "user" as const, content: q } }];
    setEntries(next);
    ask.mutate(next.map((x) => x.message).slice(-40));
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const q = text.trim();
    if (!q || ask.isPending) return;
    setText("");
    send(q);
  };
  // A question typed on the home page is sent at once. It comes with the navigation inside the app and not in the
  // address, so that no link from elsewhere can ask something in the user's name.
  const { state, pathname } = useLocation();
  const navigate = useNavigate();
  const typed = (state as { ask?: string } | null)?.ask;
  const sent = useRef(false);
  const configured = status.data?.configured;
  useEffect(() => {
    if (!typed || !configured || sent.current) return;
    sent.current = true;
    void navigate(pathname, { replace: true, state: null }); // a reload does not ask again
    send(typed);
  });

  return (
    <>
      <PageHeader
        title="Assistant"
        subtitle="Ask about your tables, pipelines and runs. It looks things up as you and never changes anything."
      />
      <AppRequests />
      <AgentMemories />
      <QueryView q={status} lines={3}>
        {(st) =>
          !st.configured ? (
            <EmptyState title="Assistant not configured">
              An admin can turn it on with a local open model: <code>./olh assistant enable</code>.
            </EmptyState>
          ) : (
            <>
              <ScheduledQuestions onOpen={(id) => open.mutate(id)} disabled={ask.isPending} />
              <div className="agent-layout">
                <History
                  active={conversationId}
                  onOpen={(id) => open.mutate(id)}
                  onDeleted={(id) => id === conversationId && reset()}
                  disabled={ask.isPending}
                />
                <div className="agent stack" data-testid="agent">
                  {open.isError && <ErrorState error={open.error} title="Could not open the conversation" />}
                  <div className="agent-log stack" aria-live="polite">
                    {entries.map((x, i) => (
                      <div key={i} className={`agent-msg agent-${x.message.role}`} data-testid={`agent-${x.message.role}`}>
                        <p style={{ whiteSpace: "pre-wrap" }}>{x.message.content}</p>
                        {(x.turn?.unverified?.length ?? 0) > 0 && (
                          <div className="banner banner-warn small" role="note" data-testid="agent-unverified">
                            Check before you use: {x.turn?.unverified?.join(", ")}. This was not in anything the assistant looked up, so
                            it may be calculated or wrong.
                          </div>
                        )}
                        {x.turn && (
                          <CheckedAnswer turn={x.turn} question={entries[i - 1]?.message.content ?? ""} canCheck={hasRole(user, "engineer")} />
                        )}
                        {x.turn && <Steps turn={x.turn} />}
                        {x.turn?.proposals.map((p, j) => (
                          <Proposal key={j} p={p} canRun={hasRole(user, "engineer")} canDraft={hasRole(user, "analyst")} />
                        ))}
                        {x.turn?.model && (
                          <p className="muted small">
                            {x.turn.model}
                            {x.turn.provider && x.turn.provider !== "local" ? ` via ${x.turn.provider}` : ""}
                          </p>
                        )}
                      </div>
                    ))}
                    {entries.length === 0 && !ask.isPending && <Ideas onAsk={send} />}
                    {ask.isPending && (
                      <div className="agent-live small muted" data-testid="agent-live">
                        <Spinner label={live.length ? `Working (${live.length} step${live.length === 1 ? "" : "s"})` : "Thinking"} />
                        <ul>
                          {live.map((s, i) => (
                            <li key={i} data-testid="agent-live-step">
                              {s.ok ? "✓" : "✗"} <code>{s.tool}</code>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {ask.isError && <ErrorState error={ask.error} title="No answer" />}
                  </div>
                  <form onSubmit={submit} className="stack">
                    <label className="field">
                      <span>Message</span>
                      <textarea
                        rows={3}
                        maxLength={20000}
                        value={text}
                        onChange={(e) => setText(e.target.value)}
                        placeholder="e.g. Which gold tables changed today, and did their quality checks pass?"
                        data-testid="agent-input"
                      />
                    </label>
                    <div className="row">
                      <button className="btn btn-primary" type="submit" disabled={ask.isPending || !text.trim()} data-testid="agent-send">
                        Send
                      </button>
                      {hasRole(user, "engineer") && (
                        <AddFiles onAdded={(m) => setText((t) => (t.trim() ? `${t.trim()}\n${m}` : m))} disabled={ask.isPending} />
                      )}
                      {entries.length > 0 && (
                        <button className="btn btn-ghost" type="button" onClick={reset} disabled={ask.isPending} data-testid="agent-new">
                          New conversation
                        </button>
                      )}
                    </div>
                    <p className="muted small" data-testid="agent-sends">
                      Sends {st.agent_sends ?? st.sends}, to {st.model} ({st.endpoint_host}).
                    </p>
                  </form>
                </div>
              </div>
            </>
          )
        }
      </QueryView>
    </>
  );
}

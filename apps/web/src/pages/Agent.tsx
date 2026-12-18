import { useMutation, useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { api } from "../api/endpoints";
import type { AgentMessage, AgentProposal, AgentTurn } from "../api/types";
import { EmptyState, ErrorState, PageHeader, QueryView, Spinner } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";

interface Entry {
  message: AgentMessage;
  turn?: AgentTurn;
}

function Proposal({ p, canRun }: { p: AgentProposal; canRun: boolean }) {
  const start = useMutation({
    mutationFn: () => (p.kind === "pipeline_run" ? api.startRun(p.pipeline, p.params) : Promise.reject()),
  });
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

/**
 * Workspace agent (ADR-0045): a chat that looks things up with the platform's read-only tools as the signed-in
 * user. It never changes anything; queries and pipeline runs come back as proposals the user carries out.
 */
export default function AgentPage() {
  const user = useUser();
  const status = useQuery({ queryKey: ["assistant-status"], queryFn: api.assistantStatus, staleTime: 60_000 });
  const [entries, setEntries] = useState<Entry[]>([]);
  const [text, setText] = useState("");
  const ask = useMutation({
    mutationFn: (history: AgentMessage[]) => api.agentTurn(history),
    onSuccess: (turn) =>
      setEntries((e) => [...e, { message: { role: "assistant", content: turn.answer }, turn }]),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const q = text.trim();
    if (!q || ask.isPending) return;
    const next = [...entries, { message: { role: "user" as const, content: q } }];
    setEntries(next);
    setText("");
    ask.mutate(next.map((x) => x.message).slice(-40));
  };

  return (
    <>
      <PageHeader
        title="Assistant"
        subtitle="Ask about your tables, pipelines and runs. It looks things up as you and never changes anything."
      />
      <QueryView q={status} lines={3}>
        {(st) =>
          !st.configured ? (
            <EmptyState title="Assistant not configured">
              An admin can turn it on with a local open model: <code>./olh assistant enable</code>.
            </EmptyState>
          ) : (
            <div className="agent stack" data-testid="agent">
              <div className="agent-log stack" aria-live="polite">
                {entries.map((x, i) => (
                  <div key={i} className={`agent-msg agent-${x.message.role}`} data-testid={`agent-${x.message.role}`}>
                    <p style={{ whiteSpace: "pre-wrap" }}>{x.message.content}</p>
                    {x.turn && <Steps turn={x.turn} />}
                    {x.turn?.proposals.map((p, j) => (
                      <Proposal key={j} p={p} canRun={hasRole(user, "engineer")} />
                    ))}
                    {x.turn?.model && (
                      <p className="muted small">
                        {x.turn.model}
                        {x.turn.provider && x.turn.provider !== "local" ? ` via ${x.turn.provider}` : ""}
                      </p>
                    )}
                  </div>
                ))}
                {ask.isPending && <Spinner label="Thinking" />}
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
                  {entries.length > 0 && (
                    <button className="btn btn-ghost" type="button" onClick={() => setEntries([])} disabled={ask.isPending}>
                      New conversation
                    </button>
                  )}
                </div>
                <p className="muted small">Sends {st.sends}.</p>
              </form>
            </div>
          )
        }
      </QueryView>
    </>
  );
}

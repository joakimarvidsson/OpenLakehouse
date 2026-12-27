import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api } from "../api/endpoints";
import type { AgentTask } from "../api/types";
import { fmtDate, fmtRelative } from "../lib/format";
import { ErrorState } from "./ui";

const EVERY = { day: ["Every day", "*"], weekdays: ["Monday to Friday", "1-5"], week: ["Every Monday", "1"] } as const;
type Every = keyof typeof EVERY;

/** The cron expression for a time like "07:30". */
export function toCron(time: string, every: Every): string {
  const [h, m] = time.split(":").map(Number);
  return `${m} ${h} * * ${EVERY[every][1]}`;
}

export const browserTimezone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

/** "Monday to Friday at 07:30 (Europe/Stockholm)", or the cron expression when it is not that simple. */
export function when(t: { cron: string; timezone: string }): string {
  const [m, h, dom, month, dow] = t.cron.split(" ");
  const every = Object.values(EVERY).find((e) => e[1] === dow);
  const simple = every && dom === "*" && month === "*" && /^\d+$/.test(`${m}${h}`);
  return simple ? `${every[0]} at ${h!.padStart(2, "0")}:${m!.padStart(2, "0")} (${t.timezone})` : `${t.cron} (${t.timezone})`;
}

/** Questions the assistant answers on a schedule (ADR-0069), as you, into one conversation each. */
export function ScheduledQuestions({ onOpen, disabled }: { onOpen: (conversationId: string) => void; disabled: boolean }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["agent-tasks"], queryFn: api.agentTasks, retry: false, refetchInterval: 60_000 });
  const refresh = () => qc.invalidateQueries({ queryKey: ["agent-tasks"] });
  const [question, setQuestion] = useState("");
  const [time, setTime] = useState("07:00");
  const [every, setEvery] = useState<Every>("day");
  const timezone = browserTimezone();
  const create = useMutation({
    mutationFn: () => api.createAgentTask({ question: question.trim(), cron: toCron(time, every), timezone }),
    onSuccess: () => {
      setQuestion("");
      void refresh();
    },
  });
  const toggle = useMutation({ mutationFn: (t: AgentTask) => api.setAgentTask(t.id, !t.enabled), onSuccess: refresh });
  const remove = useMutation({ mutationFn: api.deleteAgentTask, onSuccess: refresh });
  const outside = useQuery({ queryKey: ["notify-answer-targets"], queryFn: api.notifyAnswerTargets, retry: false });
  const places = Array.isArray(outside.data) ? outside.data : [];
  const tell = useMutation({ mutationFn: (t: AgentTask) => api.tellAgentTask(t.id, !t.tell), onSuccess: refresh });
  const failed = toggle.error ?? tell.error ?? remove.error;
  const list = Array.isArray(q.data) ? q.data : [];
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (question.trim().length >= 3 && time && !create.isPending) create.mutate();
  };
  return (
    <details className="small" data-testid="agent-tasks" style={{ marginBottom: "var(--sp-4)" }}>
      <summary>{list.length === 0 ? "Ask on a schedule" : `Scheduled questions (${list.length})`}</summary>
      <div className="card stack" style={{ marginTop: "var(--sp-2)", padding: "var(--sp-3)" }}>
        {q.isError && <ErrorState error={q.error} title="Could not load your scheduled questions" />}
        <ul className="query-list">
          {list.map((t) => (
            <li key={t.id} data-testid="agent-task">
              <span>{t.question}</span>
              <span className="query-meta">
                <span className="muted">
                  {when(t)}
                  {t.next_run_at ? `, next ${fmtDate(t.next_run_at)}` : ", paused"}
                  {t.last_run_at && `, last asked ${fmtRelative(t.last_run_at)}`}
                </span>
                {t.conversation_id && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={disabled}
                    onClick={() => onOpen(t.conversation_id!)}
                    data-testid="agent-task-open"
                  >
                    Read the answers
                  </button>
                )}
                {(places.length > 0 || t.tell) && (
                  <label className="row-wrap small" title="The message links to the answer, without the question or the answer">
                    <input type="checkbox" checked={!!t.tell} disabled={tell.isPending} onChange={() => tell.mutate(t)} />
                    {places.length > 0 ? `Also tell ${places.join(", ")}` : "Also tell outside (no destination is set up)"}
                  </label>
                )}
                <button type="button" className="btn btn-sm" disabled={toggle.isPending} onClick={() => toggle.mutate(t)}>
                  {t.enabled ? "Pause" : "Resume"}
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={remove.isPending}
                  onClick={() => remove.mutate(t.id)}
                  aria-label={`Delete scheduled question ${t.question}`}
                >
                  Delete
                </button>
              </span>
              {t.last_error && (
                <div className="banner banner-warn" role="note">
                  The last time failed: {t.last_error}
                </div>
              )}
            </li>
          ))}
        </ul>
        {failed && <ErrorState error={failed} title="Could not change the scheduled question" />}
        <form onSubmit={submit} className="row-wrap" style={{ alignItems: "flex-end" }}>
          <label className="field field-grow">
            <span>Question</span>
            <input
              value={question}
              maxLength={2000}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="e.g. Are any data checks failing?"
              data-testid="agent-task-question"
            />
          </label>
          <label className="field">
            <span>When</span>
            <select value={every} onChange={(e) => setEvery(e.target.value as Every)} data-testid="agent-task-every">
              {Object.entries(EVERY).map(([k, [label]]) => (
                <option key={k} value={k}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Time ({timezone})</span>
            <input type="time" value={time} onChange={(e) => setTime(e.target.value)} data-testid="agent-task-time" />
          </label>
          <button
            type="submit"
            className="btn"
            disabled={question.trim().length < 3 || !time || create.isPending}
            data-testid="agent-task-create"
          >
            {create.isPending ? "Saving" : "Schedule"}
          </button>
        </form>
        {create.isError && <ErrorState error={create.error} title="Could not schedule the question" />}
        <p className="muted">
          The assistant answers as you, and only looks things up. The answers wait in one conversation, along with anything it
          suggests changing.
        </p>
      </div>
    </details>
  );
}

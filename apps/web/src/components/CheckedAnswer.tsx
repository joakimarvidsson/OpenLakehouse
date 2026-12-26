import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { AgentTurn, SavedQuery } from "../api/types";

/** Which question a query answers. Used by the saved queries and under an answer of the assistant (ADR-0113). */
function QuestionForm({
  start,
  pending,
  error,
  onSave,
  onCancel,
}: {
  start: string;
  pending: boolean;
  error: unknown;
  onSave: (question: string) => void;
  onCancel: () => void;
}) {
  const [question, setQuestion] = useState(start);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (question.trim() && !pending) onSave(question.trim());
  };
  return (
    <form className="stack" onSubmit={submit}>
      <label className="field">
        <span>The question that this query answers</span>
        <input value={question} maxLength={300} onChange={(e) => setQuestion(e.target.value)} data-testid="checked-question" />
      </label>
      <p className="muted small">
        The assistant will use the query for everybody who asks this. It runs with the rights of the person who asks.
      </p>
      {error != null && (
        <div className="banner banner-err small" role="alert">
          {errorMessage(error)}
        </div>
      )}
      <div className="row">
        <button type="submit" className="btn btn-xs btn-primary" disabled={!question.trim() || pending} data-testid="checked-save">
          {pending ? "Checking…" : "Confirm"}
        </button>
        <button type="button" className="btn btn-xs" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

export function SavedQuestion({ s, canCheck, problem }: { s: SavedQuery; canCheck: boolean; problem?: string }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const done = () => {
    setOpen(false);
    void qc.invalidateQueries({ queryKey: ["sql-saved"] });
  };
  const set = useMutation({ mutationFn: (q: string) => api.checkSaved(s.id, q), onSuccess: done });
  const stop = useMutation({ mutationFn: () => api.uncheckSaved(s.id), onSuccess: done });
  if (!s.question && !canCheck) return null;
  return (
    <div className="saved-question small stack" data-testid="saved-question">
      {s.question && (
        <p>
          ✓ Answers “{s.question}” <span className="muted">· checked by {s.checked_by}</span>
        </p>
      )}
      {s.question && problem && (
        <p className="err" data-testid="saved-problem">
          This query does not work any more, so the assistant cannot use it: {problem}
        </p>
      )}
      {stop.isError && <p className="err">{errorMessage(stop.error)}</p>}
      {open ? (
        <QuestionForm start={s.question ?? ""} pending={set.isPending} error={set.error} onSave={set.mutate} onCancel={() => setOpen(false)} />
      ) : (
        canCheck && (
          <div className="row">
            <button type="button" className="btn btn-ghost btn-xs" onClick={() => setOpen(true)} data-testid="saved-check">
              {s.question ? "Change question" : "Use for questions"}
            </button>
            {s.question && (
              <button type="button" className="btn btn-ghost btn-xs" disabled={stop.isPending} onClick={() => stop.mutate()} data-testid="saved-uncheck">
                Stop using
              </button>
            )}
          </div>
        )
      )}
    </div>
  );
}

/** Under an answer: that it came from a checked query or, for an engineer, a way to make its query a checked one. */
export function CheckedAnswer({ turn, question, canCheck }: { turn: AgentTurn; question: string; canCheck: boolean }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const sql = turn.steps.filter((x) => x.ok && x.tool === "run_sql").at(-1)?.arguments.sql;
  const keep = useMutation({
    mutationFn: async (q: string) => {
      const s = await api.saveQuery({ name: q.slice(0, 128), sql: String(sql) });
      try {
        return await api.checkSaved(s.id, q);
      } catch (e) {
        await api.deleteSaved(s.id).catch(() => undefined); // nothing half done stays behind
        throw e;
      }
    },
    onSuccess: () => {
      setOpen(false);
      void qc.invalidateQueries({ queryKey: ["sql-saved"] });
    },
  });
  if (turn.checked?.length)
    return (
      <p className="small" data-testid="agent-checked">
        ✓ Answered with a query that {turn.checked[0]!.checked_by} checked for “{turn.checked[0]!.question}”.
      </p>
    );
  if (!sql || !canCheck) return null;
  if (keep.isSuccess)
    return (
      <p className="small" role="status" data-testid="agent-kept">
        ✓ Kept. The assistant now uses this query for “{keep.data.question}”. You find it under Saved in the SQL editor.
      </p>
    );
  return open ? (
    <div className="stack">
      <pre className="code small">{String(sql)}</pre>
      <QuestionForm start={question.slice(0, 300)} pending={keep.isPending} error={keep.error} onSave={keep.mutate} onCancel={() => setOpen(false)} />
    </div>
  ) : (
    <div className="row">
      <button type="button" className="btn btn-ghost btn-xs" onClick={() => setOpen(true)} data-testid="agent-keep">
        This is right, use it from now on
      </button>
    </div>
  );
}

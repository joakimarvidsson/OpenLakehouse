import { useMutation, useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api } from "../api/endpoints";
import type { AssistantSql } from "../api/types";
import { EmptyState, ErrorState, QueryView, Spinner } from "./ui";

/**
 * "Ask" panel of the SQL editor (ADR-0030). The assistant only suggests: SQL goes into the editor, and the user
 * runs it with their own role like any other query.
 */
export function AssistantPanel({
  engine,
  canUse,
  getSql,
  onUse,
}: {
  engine: string;
  canUse: boolean;
  getSql: () => string;
  onUse: (sql: string) => void;
}) {
  const status = useQuery({ queryKey: ["assistant-status"], queryFn: api.assistantStatus, staleTime: 60_000 });
  const [question, setQuestion] = useState("");
  const [suggestion, setSuggestion] = useState<AssistantSql | null>(null);
  const suggest = useMutation({
    mutationFn: (q: string) => api.assistantSql({ question: q, engine }),
    onSuccess: setSuggestion,
  });
  const explain = useMutation({ mutationFn: (sql: string) => api.assistantExplain({ sql, engine }) });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const q = question.trim();
    if (q.length >= 3) suggest.mutate(q);
  };

  return (
    <QueryView q={status} lines={3}>
      {(st) => {
        if (!st.configured)
          return (
            <EmptyState title="Assistant not configured">
              An admin can turn it on with a local model: <code>./olh assistant enable</code>.
            </EmptyState>
          );
        if (!canUse) return <EmptyState title="Assistant">The analyst role or higher is required.</EmptyState>;
        return (
          <div className="assistant" data-testid="assistant">
            <form onSubmit={submit} className="stack">
              <label className="field">
                <span>Ask about your data</span>
                <textarea
                  rows={3}
                  maxLength={2000}
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  placeholder="e.g. average close per symbol last month"
                  data-testid="assistant-question"
                />
              </label>
              <div className="row-wrap">
                <button type="submit" className="btn btn-primary btn-sm" disabled={suggest.isPending || question.trim().length < 3} data-testid="assistant-suggest">
                  {suggest.isPending ? <Spinner label="Thinking" /> : null} Suggest SQL
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={explain.isPending}
                  onClick={() => {
                    const sql = getSql().trim();
                    if (sql) explain.mutate(sql);
                  }}
                  data-testid="assistant-explain"
                >
                  {explain.isPending ? <Spinner label="Explaining" /> : null} Explain editor query
                </button>
              </div>
            </form>
            {suggest.isError && <ErrorState error={suggest.error} title="No suggestion" />}
            {suggestion && (
              <div className="assistant-result" data-testid="assistant-result">
                {suggestion.sql ? (
                  <>
                    <div className="row-wrap">
                      <span className={`chip ${suggestion.valid ? "chip-ok" : "chip-warn"}`} data-testid="assistant-valid">
                        {suggestion.valid ? "checked" : "needs review"}
                      </span>
                      <button type="button" className="btn btn-sm" onClick={() => onUse(suggestion.sql)} data-testid="assistant-use">
                        Use in editor
                      </button>
                    </div>
                    <pre className="mono small assistant-sql" data-testid="assistant-sql">{suggestion.sql}</pre>
                  </>
                ) : null}
                {suggestion.error && (
                  <div className="banner banner-warn small" role="status">
                    {suggestion.error}
                  </div>
                )}
                {suggestion.explanation && <p className="small">{suggestion.explanation}</p>}
                <p className="muted small">
                  Suggested by {suggestion.model}
                  {suggestion.provider && suggestion.provider !== "local" ? ` via ${suggestion.provider}` : ""}. Review it before running; it runs with your own permissions.
                </p>
              </div>
            )}
            {explain.isError && <ErrorState error={explain.error} title="No explanation" />}
            {explain.data && (
              <div className="assistant-result" data-testid="assistant-explanation">
                <p className="small">{explain.data.explanation}</p>
              </div>
            )}
            <p className="muted small">Sends {st.sends} to {st.model} ({st.endpoint_host}).</p>
          </div>
        );
      }}
    </QueryView>
  );
}

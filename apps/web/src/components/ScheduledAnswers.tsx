import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api } from "../api/endpoints";
import { fmtRelative } from "../lib/format";
import { Card } from "./ui";

/** The newest answer to each question you have the assistant answer on a schedule (ADR-0070). Hidden without any. */
export function ScheduledAnswers() {
  const q = useQuery({ queryKey: ["agent-tasks"], queryFn: api.agentTasks, retry: false, refetchInterval: 60_000 });
  const tasks = (Array.isArray(q.data) ? q.data : []).filter((t) => t.last_run_at);
  if (tasks.length === 0) return null;
  tasks.sort((a, b) => b.last_run_at!.localeCompare(a.last_run_at!));
  return (
    <Card title="Your scheduled questions" className="span-2" testId="home-answers" actions={<Link to="/assistant">Assistant</Link>}>
      <ul className="query-list">
        {tasks.slice(0, 5).map((t) => (
          <li key={t.id} data-testid="home-answer">
            <strong>{t.question}</strong>
            {t.last_error ? (
              <p className="small">The last time failed: {t.last_error}</p>
            ) : (
              t.last_answer && (
                <p className="small" style={{ whiteSpace: "pre-wrap" }}>
                  {t.last_answer.length > 300 ? `${t.last_answer.slice(0, 300)}…` : t.last_answer}
                </p>
              )
            )}
            <span className="query-meta">
              <span className="muted">asked {fmtRelative(t.last_run_at)}</span>
              {t.conversation_id && (
                <Link to={`/assistant?conversation=${encodeURIComponent(t.conversation_id)}`}>Read the answers</Link>
              )}
            </span>
          </li>
        ))}
      </ul>
    </Card>
  );
}

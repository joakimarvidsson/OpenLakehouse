// The start of a day: ask the assistant, and see how the goals are doing (ADR-0112).
import { useQueries, useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router";
import { api } from "../api/endpoints";
import { hasRole, useUser } from "../lib/auth";
import { useNews } from "./News";
import { GoalProgress } from "./MetricGoal";
import { Card } from "./ui";

const SHOWN = 4; // goals; each one is a query

function useMetrics() {
  const q = useQuery({ queryKey: ["metrics"], queryFn: api.metrics, retry: false, staleTime: 60_000 });
  return Array.isArray(q.data) ? q.data : [];
}

export function HomeAsk() {
  const user = useUser();
  const navigate = useNavigate();
  const status = useQuery({ queryKey: ["assistant-status"], queryFn: api.assistantStatus, staleTime: 60_000, retry: false });
  const metrics = useMetrics();
  const news = useNews();
  const [text, setText] = useState("");
  if (!status.data?.configured) return null;
  const ask = (q: string) => void navigate("/assistant", { state: { ask: q } });
  const timed = hasRole(user, "analyst") ? metrics.filter((m) => m.time_column) : [];
  const ideas = [
    ...(news.length ? ["What is new in the data?"] : []),
    ...(timed.length ? ["Is anything unusual this week?"] : []),
    ...(timed.some((m) => m.goal) ? ["Are we on track to reach our goals?"] : []),
    ...(timed[0] ? [`What will ${timed[0].name} be next month?`] : []),
    "Which pipelines failed lately, and why?",
    "What data do we have?",
  ].slice(0, 4);
  return (
    <Card title="Ask about your data" className="span-all" testId="home-ask">
      <form
        className="row-wrap"
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          if (text.trim()) ask(text.trim());
        }}
      >
        <input
          style={{ flex: 1, minWidth: 220 }}
          value={text}
          maxLength={2000}
          onChange={(e) => setText(e.target.value)}
          placeholder="Ask in your own words"
          aria-label="Ask the assistant"
          data-testid="home-ask-input"
        />
        <button type="submit" className="btn btn-primary" disabled={!text.trim()} data-testid="home-ask-send">
          Ask
        </button>
      </form>
      <div className="row-wrap home-ideas">
        {ideas.map((q) => (
          <button key={q} type="button" className="btn btn-sm" onClick={() => ask(q)}>
            {q}
          </button>
        ))}
      </div>
    </Card>
  );
}

export function HomeGoals() {
  const analyst = hasRole(useUser(), "analyst");
  const withGoal = useMetrics().filter((m) => analyst && m.goal);
  const found = useQueries({
    queries: withGoal.slice(0, SHOWN).map((m) => ({
      queryKey: ["metric-goal", m.name, m.updated_at],
      queryFn: () => api.metricGoal(m.name),
      retry: false,
      staleTime: 5 * 60_000,
    })),
  });
  const goals = found.flatMap((q) => (q.data ? [q.data] : []));
  if (goals.length === 0) return null;
  return (
    <Card title="Goals" testId="home-goals">
      {goals.map((g) => (
        <GoalProgress key={g.metric} g={g} named />
      ))}
      {withGoal.length > SHOWN && <p className="muted small">and {withGoal.length - SHOWN} more on the Metrics page</p>}
    </Card>
  );
}

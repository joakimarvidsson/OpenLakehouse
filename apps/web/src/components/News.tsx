// What is new in the data: the newest numbers that people follow, and what stands out about them (ADR-0160).
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api } from "../api/endpoints";
import type { NewsItem } from "../api/types";
import { hasRole, useUser } from "../lib/auth";
import { browserTimezone, toCron, when } from "./ScheduledQuestions";
import { Card, ErrorState } from "./ui";

const SHOWN = 8;

/** Empty until data with such numbers is loaded, and for people who may not read rows. */
export function useNews(): NewsItem[] {
  const allowed = hasRole(useUser(), "analyst");
  const q = useQuery({ queryKey: ["news"], queryFn: api.news, enabled: allowed, retry: false, staleTime: 5 * 60_000 });
  return Array.isArray(q.data) ? q.data : [];
}

function Spark({ values }: { values: number[] }) {
  const low = Math.min(...values);
  const span = Math.max(...values) - low || 1;
  const at = (v: number, i: number) => `${((i / Math.max(values.length - 1, 1)) * 76 + 2).toFixed(1)},${(22 - ((v - low) / span) * 20).toFixed(1)}`;
  const last = at(values.at(-1) ?? 0, values.length - 1).split(",");
  return (
    <svg className="spark" width={80} height={24} viewBox="0 0 80 24" aria-hidden="true">
      <polyline points={values.map(at).join(" ")} fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinejoin="round" />
      <circle cx={last[0]} cy={last[1]} r={2} fill="currentColor" />
    </svg>
  );
}

function upper(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** 3,821 of "3,821 USD per ounce": the unit is written smaller. A percentage stays whole. */
function bare(n: NewsItem): string {
  return n.unit && n.shown.endsWith(` ${n.unit}`) ? n.shown.slice(0, -n.unit.length - 1) : n.shown;
}

export const MORNING = "What is new in the data?";

/** Has the assistant say what is new every weekday morning, in one conversation (ADR-0069, ADR-0160). */
function EveryMorning() {
  const qc = useQueryClient();
  const status = useQuery({ queryKey: ["assistant-status"], queryFn: api.assistantStatus, staleTime: 60_000, retry: false });
  const configured = Boolean(status.data?.configured);
  const tasks = useQuery({ queryKey: ["agent-tasks"], queryFn: api.agentTasks, enabled: configured, retry: false });
  const create = useMutation({
    mutationFn: () => api.createAgentTask({ question: MORNING, cron: toCron("07:00", "weekdays"), timezone: browserTimezone() }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["agent-tasks"] }),
  });
  if (!configured || !Array.isArray(tasks.data)) return null;
  const task = tasks.data.find((t) => t.question === MORNING);
  if (task) {
    return (
      <span className="muted small" data-testid="news-scheduled">
        The assistant sums this up: {task.enabled ? when(task) : "paused"}. <Link to="/assistant">Read or change</Link>
      </span>
    );
  }
  return (
    <>
      <button type="button" className="btn btn-sm" disabled={create.isPending} onClick={() => create.mutate()} data-testid="news-morning">
        {create.isPending ? "Saving" : "Sum this up every weekday at 07:00"}
      </button>
      {create.isError && <ErrorState error={create.error} title="Could not schedule the question" />}
    </>
  );
}

export function News() {
  const news = useNews();
  const [all, setAll] = useState(false);
  if (news.length === 0) return null;
  return (
    <Card title="What is new in the data" className="span-all" testId="home-news">
      <ul className="news">
        {(all ? news : news.slice(0, SHOWN)).map((n) => (
          <li key={`${n.table}.${n.title}`} data-testid="news-item">
            <span className="muted small">{n.title}</span>
            <span className="news-value">
              <span>
                <strong>{bare(n)}</strong>
                {bare(n) !== n.shown && <span className="muted small"> {n.unit}</span>}
              </span>
              <Spark values={n.recent} />
            </span>
            <span className="small">
              {upper(n.when)}: {n.change === 0 ? "no change" : n.change_shown}
              {n.year_before_shown && `, ${n.year_before_shown} a year before`}
            </span>
            {n.notes.map((note) => (
              <span key={note} className="small news-note">
                {upper(note)}
              </span>
            ))}
            <span className="small">
              <Link to={`/data/${n.table.split(".").map(encodeURIComponent).join("/")}`} aria-label={`Table of ${n.title}`}>
                Table
              </Link>
              {" · "}
              <Link to={`/assistant?q=${encodeURIComponent(`Tell me more about this: ${n.title}, ${n.shown} (${n.when}). How did it develop?`)}`} aria-label={`Ask about ${n.title}`}>
                Ask
              </Link>
            </span>
          </li>
        ))}
      </ul>
      <div className="row-wrap">
        {news.length > SHOWN && (
          <button type="button" className="btn btn-sm" onClick={() => setAll(!all)} data-testid="news-all">
            {all ? "Show less" : `Show all ${news.length}`}
          </button>
        )}
        <EveryMorning />
      </div>
    </Card>
  );
}

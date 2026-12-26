import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router";
import { api } from "../api/endpoints";
import type { DataSource } from "../api/types";
import { hasRole, useUser } from "../lib/auth";
import { errorMessage } from "../api/client";
import { fmtRelative } from "../lib/format";
import { Card, QueryView } from "./ui";

const STATE: Record<DataSource["state"], [string, string]> = {
  loaded: ["ok", "loaded"],
  loading: ["info", "loading"],
  failed: ["err", "failed"],
  not_loaded: ["muted", "not loaded"],
};

const canLoad = (s: DataSource) => (s.state === "not_loaded" || s.state === "failed") && !s.blocked;

const canKeep = (s: DataSource) => s.state === "loaded" && !s.blocked && !!s.refresh && !s.schedule;

/** The real data that this installation can load, each with one click, and the dashboard that shows it (ADR-0128).
 *  With ``untilLoaded`` the card goes away once there is nothing left to load. */
export function RealData({ untilLoaded = false }: { untilLoaded?: boolean }) {
  const user = useUser();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const q = useQuery({
    queryKey: ["data-sources"],
    queryFn: api.dataSources,
    refetchInterval: (x) => (x.state.data?.some((s) => s.state === "loading") ? 3_000 : 60_000),
  });
  const load = useMutation({
    mutationFn: async (names: string[]) => {
      for (const name of names) await api.startRun(name, {}); // they queue, and run a few at a time
    },
    onSettled: () => {
      for (const key of ["data-sources", "pipelines", "runs", "overview"]) void qc.invalidateQueries({ queryKey: [key] });
    },
  });
  const keep = useMutation({
    mutationFn: async (list: DataSource[]) => {
      for (const s of list) await api.createSchedule({ pipeline: s.pipeline, ...s.refresh! });
    },
    onSettled: () => {
      for (const key of ["data-sources", "schedules"]) void qc.invalidateQueries({ queryKey: [key] });
    },
  });
  const show = useMutation({
    mutationFn: async (s: DataSource) => {
      const [all, templates] = await Promise.all([api.dashboards(), api.dashboardTemplates()]);
      const title = templates.find((t) => t.name === s.dashboard_template)?.title;
      return all.find((d) => d.name === title) ?? (await api.createDashboardFromTemplate(s.dashboard_template!));
    },
    onSuccess: (d) => {
      void qc.invalidateQueries({ queryKey: ["dashboards"] });
      navigate(`/dashboards/${d.id}`);
    },
  });
  const sources = q.data ?? [];
  // Who loads data with terms agrees to them, so that is a click of its own.
  const missing = sources.filter((s) => canLoad(s) && !s.terms);
  const stale = sources.filter(canKeep);
  const loaded = sources.filter((s) => s.state === "loaded").length;
  if (untilLoaded && q.data && loaded === sources.length) return null;
  const engineer = hasRole(user, "engineer");
  const error = load.error ?? keep.error ?? show.error;
  return (
    <Card
      title="Real data"
      className="span-2"
      testId="real-data"
      actions={
        <span className="row-wrap">
          {q.data && (
            <span className="muted small" data-testid="real-data-count">
              {loaded} of {sources.length} loaded
            </span>
          )}
          {engineer && missing.length > 1 && (
            <button className="btn btn-sm" disabled={load.isPending} onClick={() => load.mutate(missing.map((s) => s.pipeline))} data-testid="load-all">
              Load all {missing.length}
            </button>
          )}
          {engineer && stale.length > 1 && (
            <button className="btn btn-sm" disabled={keep.isPending} onClick={() => keep.mutate(stale)} data-testid="keep-all">
              Keep all {stale.length} up to date
            </button>
          )}
        </span>
      }
    >
      {error && (
        <div className="err small" role="alert">
          {errorMessage(error)}
        </div>
      )}
      <QueryView q={q} lines={4}>
        {(list) => (
          <ul className="query-list">
            {list.map((s) => (
              <li key={s.pipeline} data-testid={`source-${s.pipeline}`}>
                <span className="row-wrap">
                  <strong>{s.title}</strong>
                  <span className={`chip chip-${STATE[s.state][0]}`}>{STATE[s.state][1]}</span>
                  {s.loaded_at && <span className="muted small">{fmtRelative(s.loaded_at)}</span>}
                  {s.schedule && (
                    <Link className="small" to="/schedules">
                      {s.schedule.enabled ? (s.schedule.next_run_at ? `next update ${fmtRelative(s.schedule.next_run_at)}` : "has a schedule") : "schedule is off"}
                    </Link>
                  )}
                  {s.run_id && s.state !== "loaded" && (
                    <Link className="small" to={`/pipelines/runs/${encodeURIComponent(s.run_id)}`}>
                      See the run
                    </Link>
                  )}
                  {s.terms && (
                    <a className="small" href={s.terms} target="_blank" rel="noreferrer">
                      Terms
                    </a>
                  )}
                  {engineer && canLoad(s) && (
                    <button className="btn btn-sm" disabled={load.isPending} onClick={() => load.mutate([s.pipeline])} aria-label={`Load ${s.title}`}>
                      {s.state === "failed" ? "Try again" : "Load"}
                    </button>
                  )}
                  {engineer && canKeep(s) && (
                    <button className="btn btn-sm" disabled={keep.isPending} onClick={() => keep.mutate([s])} aria-label={`Keep ${s.title} up to date`}>
                      Keep up to date
                    </button>
                  )}
                  {s.state === "loaded" && s.dashboard_template && hasRole(user, "analyst") && (
                    <button className="btn btn-sm" disabled={show.isPending} onClick={() => show.mutate(s)} aria-label={`Open the dashboard of ${s.title}`}>
                      Open dashboard
                    </button>
                  )}
                </span>
                {s.blocked && s.state !== "loaded" ? (
                  <span className="muted small">{s.blocked}</span>
                ) : (
                  <span className="muted small clamp-1" style={{ maxWidth: "none" }} title={s.description}>
                    {s.description}
                  </span>
                )}
              </li>
            ))}
          </ul>
        )}
      </QueryView>
    </Card>
  );
}

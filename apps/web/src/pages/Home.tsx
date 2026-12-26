import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api } from "../api/endpoints";
import { HomeAsk, HomeGoals } from "../components/HomeAsk";
import { HomeAlerts } from "../components/MetricAlerts";
import { FailingPipelines } from "../components/FailingPipelines";
import type { Overview } from "../api/types";
import { ServiceList } from "../components/Health";
import { Icon } from "../components/Icon";
import { News } from "../components/News";
import { QualityIssues } from "../components/QualityIssues";
import { ScheduledAnswers } from "../components/ScheduledAnswers";
import { RealData } from "../components/RealData";
import { ResourceMeters } from "../components/Resources";
import { isActiveRun, RunsTable } from "../components/Runs";
import { Card, EmptyState, LayerBadge, PageHeader, QueryView, StatusChip } from "../components/ui";
import { useUser } from "../lib/auth";
import { fmtDuration, fmtNumber, fmtRelative } from "../lib/format";

const SHORTCUTS = [
  { to: "/sql", label: "New SQL query", icon: "code", desc: "Query lakehouse tables with DuckDB" },
  { to: "/data", label: "Browse data", icon: "database", desc: "Namespaces, tables, snapshots" },
  { to: "/pipelines", label: "Run a pipeline", icon: "flow", desc: "Ingest and transform data" },
  { to: "/workspace", label: "Projects", icon: "folder", desc: "Create and manage projects" },
];

/** Failed runs have their own card (ADR-0072). */
const otherAlerts = (alerts: Overview["alerts"]) => alerts.filter((a) => !a.link?.startsWith("/pipelines/runs/"));

export default function HomePage() {
  const user = useUser();
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, refetchInterval: 30_000 });
  const overview = useQuery({
    queryKey: ["overview"],
    queryFn: api.overview,
    refetchInterval: (q) => (q.state.data?.recent_runs.some(isActiveRun) ? 3_000 : 15_000),
  });

  return (
    <div className="page">
      <PageHeader title={`Welcome, ${user.display_name || user.username}`} subtitle="Platform overview" />
      <div className="grid-home">
        <HomeAsk />
        <News />
        <RealData untilLoaded />
        <Card
          title="Platform health"
          testId="home-health"
          actions={health.data && <StatusChip status={health.data.status} testId="platform-status" />}
        >
          <QueryView q={health}>{(h) => <ServiceList services={h.services} />}</QueryView>
        </Card>

        <Card title="Alerts" testId="home-alerts">
          <QueryView q={overview} lines={2}>
            {(o) =>
              otherAlerts(o.alerts).length === 0 ? (
                <EmptyState title="No active alerts" />
              ) : (
                <ul className="alerts">
                  {otherAlerts(o.alerts).map((a, i) => (
                    <li key={i} className={`alert alert-${a.level}`}>
                      <span className={`chip chip-${a.level === "error" ? "err" : a.level === "warning" ? "warn" : "info"}`}>{a.level}</span>
                      <span className="alert-msg">{a.link ? <Link to={a.link}>{a.message}</Link> : a.message}</span>
                      <span className="muted" title={a.at}>
                        {fmtRelative(a.at)}
                      </span>
                    </li>
                  ))}
                </ul>
              )
            }
          </QueryView>
        </Card>

        <HomeAlerts />

        <HomeGoals />

        <FailingPipelines />

        <QualityIssues />

        <ScheduledAnswers />

        <Card title="Resource usage" testId="home-resources" actions={<Link to="/compute">Details</Link>}>
          <QueryView q={overview} lines={3}>
            {(o) => <ResourceMeters c={o.resources} />}
          </QueryView>
        </Card>

        <Card title="Shortcuts" testId="home-shortcuts">
          <div className="shortcuts">
            {SHORTCUTS.map((s) => (
              <Link key={s.to} to={s.to} className="shortcut">
                <Icon name={s.icon} size={18} />
                <span>
                  <strong>{s.label}</strong>
                  <span className="muted">{s.desc}</span>
                </span>
              </Link>
            ))}
          </div>
        </Card>

        <Card title="Recent pipeline runs" className="span-2" testId="home-runs" actions={<Link to="/pipelines">All pipelines</Link>}>
          <QueryView q={overview}>{(o) => <RunsTable runs={o.recent_runs.slice(0, 8)} compact />}</QueryView>
        </Card>

        <Card title="Dataset freshness" className="span-2" testId="home-freshness" actions={<Link to="/data">Data Explorer</Link>}>
          <QueryView q={overview}>
            {(o) =>
              o.tables.length === 0 ? (
                <EmptyState title="No tables yet">Run a pipeline to create lakehouse tables.</EmptyState>
              ) : (
                <div className="table-scroll">
                  <table className="list" data-testid="freshness-table">
                    <thead>
                      <tr>
                        <th scope="col">Table</th>
                        <th scope="col">Layer</th>
                        <th scope="col">Last updated</th>
                        <th scope="col" className="num">
                          Records
                        </th>
                        <th scope="col">Snapshot</th>
                      </tr>
                    </thead>
                    <tbody>
                      {o.tables.map((t) => (
                        <tr key={`${t.namespace}.${t.table}`}>
                          <td>
                            <Link to={`/data/${encodeURIComponent(t.namespace)}/${encodeURIComponent(t.table)}`}>
                              {t.namespace}.{t.table}
                            </Link>
                          </td>
                          <td>
                            <LayerBadge layer={t.layer} />
                          </td>
                          <td title={t.last_updated ?? undefined}>{fmtRelative(t.last_updated)}</td>
                          <td className="num tabular">{fmtNumber(t.total_records)}</td>
                          <td className="mono muted">{t.current_snapshot_id ?? "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )
            }
          </QueryView>
        </Card>

        <Card title="Recent queries" testId="home-queries" actions={<Link to="/sql">SQL Editor</Link>}>
          <QueryView q={overview}>
            {(o) =>
              o.recent_queries.length === 0 ? (
                <EmptyState title="No queries yet" />
              ) : (
                <ul className="query-list">
                  {o.recent_queries.slice(0, 8).map((q) => (
                    <li key={q.id}>
                      <Link to={`/sql?history=${encodeURIComponent(q.id)}`} className="mono query-sql" title={q.sql}>
                        {q.sql}
                      </Link>
                      <span className="query-meta">
                        <StatusChip status={q.status} />
                        <span className="muted">
                          {q.username} · {fmtDuration(q.elapsed_ms)} · {fmtRelative(q.started_at)}
                        </span>
                      </span>
                    </li>
                  ))}
                </ul>
              )
            }
          </QueryView>
        </Card>
      </div>
    </div>
  );
}

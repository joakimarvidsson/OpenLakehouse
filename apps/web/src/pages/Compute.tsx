import { useQuery } from "@tanstack/react-query";
import { api } from "../api/endpoints";
import { ResourceMeters } from "../components/Resources";
import { Card, EmptyState, KeyValues, Meter, PageHeader, QueryView, StatusChip } from "../components/ui";
import { fmtBytes, fmtNumber, pct } from "../lib/format";

export default function ComputePage() {
  const q = useQuery({ queryKey: ["compute"], queryFn: api.compute, refetchInterval: 5000 });
  return (
    <div className="page">
      <PageHeader
        title="Compute"
        subtitle="Host resources, workers and execution queue"
        actions={q.dataUpdatedAt > 0 && <span className="muted small">Updated {new Date(q.dataUpdatedAt).toLocaleTimeString()} · refreshes every 5s</span>}
      />
      <QueryView q={q} lines={8}>
        {(c) => (
          <div className="grid-2">
            <Card title="Host" testId="compute-host">
              <ResourceMeters c={c} />
              <KeyValues
                items={[
                  ["CPU cores", fmtNumber(c.cpu_count)],
                  ["Load average (1/5/15 min)", c.load_avg?.map((l) => l.toFixed(2)).join(" / ") || "—"],
                  ["Memory", `${fmtBytes(c.mem_used)} used of ${fmtBytes(c.mem_total)}`],
                  ["Disk", `${fmtBytes(c.disk_used)} used of ${fmtBytes(c.disk_total)}`],
                ]}
              />
            </Card>
            <Card title="GPUs" testId="compute-gpus">
              {c.gpus.length === 0 ? (
                <EmptyState title="No GPUs detected">{c.gpu_note}</EmptyState>
              ) : (
                <div className="stack">
                  {c.gpus.map((g) => (
                    <div key={g.index} className="gpu">
                      <strong>
                        GPU {g.index}: {g.name}
                      </strong>
                      <Meter label="Utilization" value={g.utilization} />
                      <Meter label="Memory" value={pct(g.memory_used, g.memory_total)} detail={`${fmtBytes(g.memory_used)} of ${fmtBytes(g.memory_total)}`} />
                    </div>
                  ))}
                  {c.gpu_note && <p className="muted small">{c.gpu_note}</p>}
                </div>
              )}
            </Card>
            <Card title="Workers" testId="compute-workers">
              {c.workers.length === 0 ? (
                <EmptyState title="No workers registered" />
              ) : (
                <table className="list">
                  <thead>
                    <tr>
                      <th scope="col">Name</th>
                      <th scope="col">Kind</th>
                      <th scope="col">Status</th>
                      <th scope="col" className="num">
                        Running
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {c.workers.map((w) => (
                      <tr key={w.name}>
                        <td className="mono">{w.name}</td>
                        <td>{w.kind}</td>
                        <td>
                          <StatusChip status={w.status} />
                        </td>
                        <td className="num tabular">{typeof w.running === "boolean" ? (w.running ? "yes" : "no") : fmtNumber(w.running)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </Card>
            <Card title="Queue & limits" testId="compute-queue">
              <div className="stat-tiles">
                <div className="tile">
                  <span className="tile-value tabular">{fmtNumber(c.queue.running)}</span>
                  <span className="muted">running</span>
                </div>
                <div className="tile">
                  <span className="tile-value tabular">{fmtNumber(c.queue.queued)}</span>
                  <span className="muted">queued</span>
                </div>
              </div>
              <KeyValues
                items={[
                  ["Max concurrent runs", fmtNumber(c.limits.max_concurrent_runs)],
                  ["Query timeout", `${fmtNumber(c.limits.query_timeout_s)} s`],
                  ["Max result rows", fmtNumber(c.limits.max_result_rows)],
                ]}
              />
            </Card>
          </div>
        )}
      </QueryView>
    </div>
  );
}

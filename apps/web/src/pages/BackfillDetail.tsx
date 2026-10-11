import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import { Icon } from "../components/Icon";
import { BackfillProgress } from "../components/Runs";
import { Card, EmptyState, ErrorState, KeyValues, PageHeader, Skeleton, StatusChip } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { durationBetween, fmtDate, fmtDuration } from "../lib/format";
import { attemptLabel, backfillRange, backfillWindows } from "../lib/orchestration";

export default function BackfillDetailPage() {
  const { backfillId = "" } = useParams();
  const user = useUser();
  const canMutate = hasRole(user, "engineer");
  const qc = useQueryClient();
  const bf = useQuery({
    queryKey: ["backfill", backfillId],
    queryFn: () => api.backfill(backfillId),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 3000 : false),
  });
  const cancel = useMutation({
    mutationFn: () => api.cancelBackfill(backfillId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["backfill", backfillId] });
      void qc.invalidateQueries({ queryKey: ["backfills"] });
      void qc.invalidateQueries({ queryKey: ["runs"] });
    },
  });

  if (bf.isPending) return <Skeleton lines={8} />;
  if (bf.isError) return <ErrorState error={bf.error} onRetry={() => void bf.refetch()} title={`Cannot load backfill ${backfillId}`} />;
  const b = bf.data;
  const rows = backfillWindows(b);

  return (
    <div className="page">
      <div className="crumbs">
        <Link to="/schedules?tab=backfills">Backfills</Link> / <span>{b.pipeline}</span> / <span className="mono">{b.id.slice(0, 8)}</span>
      </div>
      <PageHeader
        title={
          <span className="title-row">
            Backfill of {b.pipeline} <StatusChip status={b.status} testId="backfill-status" />
          </span>
        }
        subtitle={<span className="mono">{b.id}</span>}
        actions={
          canMutate &&
          b.status === "running" && (
            <button
              type="button"
              className="btn btn-sm btn-danger"
              disabled={cancel.isPending}
              onClick={() => window.confirm("Cancel this backfill? Queued windows are cancelled; a running window finishes.") && cancel.mutate()}
              data-testid="backfill-cancel"
            >
              <Icon name="stop" /> {cancel.isPending ? "Cancelling…" : "Cancel backfill"}
            </button>
          )
        }
      />
      {cancel.isError && (
        <div className="banner banner-err" role="alert">
          {errorMessage(cancel.error)}
        </div>
      )}
      {b.error && (
        <div className="banner banner-err mono-wrap" role="alert" data-testid="backfill-error">
          {b.error}
        </div>
      )}
      <div className="grid-2">
        <Card title="Details">
          <KeyValues
            items={[
              ["Pipeline", <Link to="/pipelines">{b.pipeline}</Link>],
              ["Range", <span className="mono">{backfillRange(b)}</span>],
              ["Window parameters", <span className="mono">{`${b.start_param}, ${b.end_param}`}</span>],
              [
                "Other parameters",
                Object.keys(b.params ?? {}).length ? <code className="mono wrap">{JSON.stringify(b.params)}</code> : <span className="muted">none</span>,
              ],
              ["Retries per window", String(b.max_retries)],
              ["Created by", b.created_by],
              ["Created", fmtDate(b.created_at)],
              ["Finished", fmtDate(b.finished_at)],
            ]}
          />
        </Card>
        <Card title="Progress">
          <BackfillProgress completed={b.completed} total={b.total} />
          <p className="muted small">Windows run one after another; a failed window (after its retries) stops the backfill.</p>
        </Card>
      </div>
      <Card title="Windows">
        {rows.length === 0 ? (
          <EmptyState title="No windows" />
        ) : (
          <div className="table-scroll">
            <table className="list" data-testid="backfill-windows">
              <thead>
                <tr>
                  <th scope="col" className="num">
                    #
                  </th>
                  <th scope="col">Window</th>
                  <th scope="col">Status</th>
                  <th scope="col">Run</th>
                  <th scope="col">Attempt</th>
                  <th scope="col" className="num">
                    Duration
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((w) => (
                  <tr key={w.index} data-testid="backfill-window">
                    <td className="num tabular">{w.index + 1}</td>
                    <td className="mono small">
                      {w.start} → {w.end}
                    </td>
                    <td>
                      <StatusChip status={w.run?.status ?? "pending"} testId="backfill-window-status" />
                    </td>
                    <td>
                      {w.run ? (
                        <Link to={`/pipelines/runs/${encodeURIComponent(w.run.id)}`} className="mono" data-testid="backfill-window-run">
                          {w.run.id.slice(0, 8)}
                        </Link>
                      ) : (
                        <span className="muted">not started</span>
                      )}
                    </td>
                    <td className="small">{w.run ? attemptLabel(w.run, true) : "—"}</td>
                    <td className="num tabular">
                      {w.run?.started_at ? fmtDuration(durationBetween(w.run.started_at, w.run.finished_at)) : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}

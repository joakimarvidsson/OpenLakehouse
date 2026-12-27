import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { NotifyEvent, NotifyKind, NotifyTarget } from "../api/types";
import { fmtRelative } from "../lib/format";
import { Card, EmptyState, QueryView } from "./ui";

const KINDS: Record<NotifyKind, { label: string; placeholder: string; extra?: string }> = {
  slack: { label: "Slack or Mattermost", placeholder: "https://hooks.slack.com/services/…" },
  ntfy: { label: "ntfy (phone and desktop)", placeholder: "https://ntfy.example.org/my-topic", extra: "Access token (optional)" },
  email: { label: "E-mail", placeholder: "", extra: "Password" },
  webhook: { label: "Webhook", placeholder: "https://example.org/hook", extra: "Signing secret (optional)" },
};

const EVENTS: Record<NotifyEvent, string> = { run_failed: "Failed runs", alert: "Alerts on metrics", answer: "Answers to scheduled questions" };

const EMPTY = { name: "", url: "", extra: "", host: "", port: "587", username: "", sender: "", to: "" };

/** Where people are told about failed runs and alerts outside the platform (ADR-0202). Admins only. */
export function NotifyTargets() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["notify-targets"], queryFn: api.notifyTargets });
  const refresh = () => qc.invalidateQueries({ queryKey: ["notify-targets"] });
  const [kind, setKind] = useState<NotifyKind>("slack");
  const [f, setF] = useState(EMPTY);
  const [events, setEvents] = useState<NotifyEvent[]>(["run_failed", "alert"]);
  const set = (key: keyof typeof EMPTY) => (e: { target: { value: string } }) => setF({ ...f, [key]: e.target.value });
  const test = useMutation({ mutationFn: (t: NotifyTarget) => api.testNotifyTarget(t.id), onSettled: refresh });
  const create = useMutation({
    mutationFn: () => {
      const secret = KINDS[kind].extra && f.extra ? { secret: f.extra } : {};
      const port = Number(f.port);
      const email = {
        host: f.host.trim(),
        port,
        security: port === 465 ? ("tls" as const) : ("starttls" as const),
        username: f.username.trim() || null,
        sender: f.sender.trim(),
        to: f.to.split(/[\s,;]+/).filter(Boolean),
      };
      return api.createNotifyTarget({ name: f.name.trim(), kind, events, ...secret, ...(kind === "email" ? { email } : { url: f.url.trim() }) });
    },
    onSuccess: (t) => {
      setF(EMPTY);
      test.mutate(t);
    },
    onSettled: refresh,
  });
  const toggle = useMutation({ mutationFn: (t: NotifyTarget) => api.setNotifyTarget(t.id, !t.enabled), onSuccess: refresh });
  const remove = useMutation({ mutationFn: (t: NotifyTarget) => api.deleteNotifyTarget(t.id), onSuccess: refresh });
  const busy = test.isPending || toggle.isPending || remove.isPending;
  const failed = create.error ?? test.error ?? toggle.error ?? remove.error;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    create.mutate();
  };
  return (
    <Card title="Tell people outside the platform" testId="notify-targets">
      <div className="stack">
        <p className="muted small">
          When a scheduled run fails for good, or an alert reaches its limit, a message goes to these places. It says what happened and links to
          the page here. It never holds data, error texts or names of people. An alert is told only when the person who set it allows that.
        </p>
        <QueryView q={q}>
          {(rows) =>
            rows.length === 0 ? (
              <EmptyState title="Nobody is told yet">Failed runs and alerts are only shown here, to those who look.</EmptyState>
            ) : (
              <ul className="query-list">
                {rows.map((t) => (
                  <li key={t.id} data-testid="notify-target">
                    <span>
                      <strong>{t.name}</strong> {KINDS[t.kind].label}, <span className="mono">{t.shown}</span>
                    </span>
                    {t.last_error && (
                      <span className="err small" role="alert">
                        The last message did not arrive: {t.last_error}.
                      </span>
                    )}
                    <span className="query-meta">
                      <span className="muted">
                        {t.events.map((e) => EVENTS[e]).join(", ")}. {t.enabled ? "" : "Paused. "}
                        {t.last_sent_at ? `Last message ${fmtRelative(t.last_sent_at)}.` : "No message yet."}
                      </span>
                      <button type="button" className="btn btn-sm" disabled={busy} onClick={() => test.mutate(t)}>
                        Send a test
                      </button>
                      <button type="button" className="btn btn-sm" disabled={busy} onClick={() => toggle.mutate(t)}>
                        {t.enabled ? "Pause" : "Resume"}
                      </button>
                      <button type="button" className="btn btn-sm" disabled={busy} onClick={() => remove.mutate(t)} aria-label={`Delete ${t.name}`}>
                        Delete
                      </button>
                    </span>
                  </li>
                ))}
              </ul>
            )
          }
        </QueryView>
        <form className="form" onSubmit={submit} data-testid="notify-form">
          <label className="field">
            <span>Send to</span>
            <select value={kind} onChange={(e) => setKind(e.target.value as NotifyKind)} data-testid="notify-kind">
              {Object.entries(KINDS).map(([k, v]) => (
                <option key={k} value={k}>
                  {v.label}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Name</span>
            <input value={f.name} onChange={set("name")} maxLength={64} placeholder="Data team" required data-testid="notify-name" />
          </label>
          {kind === "email" ? (
            <>
              <label className="field">
                <span>Mail server</span>
                <input value={f.host} onChange={set("host")} placeholder="smtp.example.org" required data-testid="notify-host" />
              </label>
              <label className="field">
                <span>Port (587, or 465 for TLS from the start)</span>
                <input type="number" min={1} max={65535} value={f.port} onChange={set("port")} required data-testid="notify-port" />
              </label>
              <label className="field">
                <span>User name</span>
                <input value={f.username} onChange={set("username")} autoComplete="off" data-testid="notify-username" />
              </label>
              <label className="field">
                <span>From</span>
                <input value={f.sender} onChange={set("sender")} placeholder="lakehouse@example.org" required data-testid="notify-sender" />
              </label>
              <label className="field">
                <span>To (several with commas)</span>
                <input value={f.to} onChange={set("to")} required data-testid="notify-to" />
              </label>
            </>
          ) : (
            <label className="field">
              <span>URL</span>
              <input
                type="url"
                value={f.url}
                onChange={set("url")}
                placeholder={KINDS[kind].placeholder}
                autoComplete="off"
                required
                data-testid="notify-url"
              />
            </label>
          )}
          {KINDS[kind].extra && (
            <label className="field">
              <span>{KINDS[kind].extra}</span>
              <input type="password" value={f.extra} onChange={set("extra")} autoComplete="new-password" data-testid="notify-secret" />
            </label>
          )}
          <fieldset className="row-wrap" style={{ border: 0, padding: 0, margin: 0 }}>
            {(Object.keys(EVENTS) as NotifyEvent[]).map((e) => (
              <label key={e} className="row-wrap small">
                <input
                  type="checkbox"
                  checked={events.includes(e)}
                  onChange={(x) => setEvents(x.target.checked ? [...events, e] : events.filter((y) => y !== e))}
                />
                {EVENTS[e]}
              </label>
            ))}
          </fieldset>
          <button type="submit" className="btn btn-primary" disabled={create.isPending || events.length === 0} data-testid="notify-create">
            {create.isPending ? "Adding" : "Add and send a test"}
          </button>
        </form>
        {failed && (
          <div className="err small" role="alert">
            {errorMessage(failed)}
          </div>
        )}
      </div>
    </Card>
  );
}

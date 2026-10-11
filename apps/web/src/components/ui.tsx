import { useEffect, useId, useRef, type ReactNode } from "react";
import { errorMessage } from "../api/client";

export function Skeleton({ lines = 3, height }: { lines?: number; height?: number }) {
  return (
    <div className="skeleton-group" aria-busy="true" aria-live="polite" data-testid="loading">
      <span className="sr-only">Loading…</span>
      {Array.from({ length: lines }, (_, i) => (
        <div key={i} className="skeleton" style={{ height: height ?? 12, width: `${92 - ((i * 17) % 40)}%` }} />
      ))}
    </div>
  );
}

export function ErrorState({ error, onRetry, title = "Something went wrong" }: { error: unknown; onRetry?: () => void; title?: string }) {
  return (
    <div className="state state-error" role="alert" data-testid="error-state">
      <strong>{title}</strong>
      <p className="mono-wrap">{errorMessage(error)}</p>
      {onRetry && (
        <button type="button" className="btn btn-sm" onClick={onRetry}>
          Retry
        </button>
      )}
    </div>
  );
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="state state-empty" data-testid="empty-state">
      <strong>{title}</strong>
      {children && <div className="muted">{children}</div>}
    </div>
  );
}

const STATUS_TONE: Record<string, string> = {
  succeeded: "ok",
  passed: "ok",
  up: "ok",
  ok: "ok",
  implemented: "ok",
  allowed: "ok",
  active: "ok",
  disabled: "muted",
  running: "info",
  queued: "muted",
  partial: "warn",
  warning: "warn",
  degraded: "warn",
  planned: "muted",
  cancelled: "muted",
  skipped: "muted",
  pending: "muted",
  failed: "err",
  error: "err",
  down: "err",
  denied: "err",
  unsupported: "err",
};

export function StatusChip({ status, testId }: { status: string | null | undefined; testId?: string }) {
  const s = (status ?? "unknown").toLowerCase();
  const tone = STATUS_TONE[s] ?? "muted";
  return (
    <span className={`chip chip-${tone}`} data-testid={testId ?? "status-chip"} data-status={s}>
      {s === "running" && <span className="pulse" aria-hidden="true" />}
      {s}
    </span>
  );
}

export function LayerBadge({ layer }: { layer: string | null | undefined }) {
  const l = (layer ?? "other").toLowerCase();
  return <span className={`layer layer-${l}`}>{l}</span>;
}

export function Card({
  title,
  actions,
  children,
  className,
  testId,
}: {
  title?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  testId?: string;
}) {
  return (
    <section className={`card ${className ?? ""}`} data-testid={testId}>
      {(title || actions) && (
        <header className="card-head">
          {title && <h2 className="card-title">{title}</h2>}
          {actions && <div className="card-actions">{actions}</div>}
        </header>
      )}
      <div className="card-body">{children}</div>
    </section>
  );
}

export function PageHeader({ title, subtitle, actions }: { title: ReactNode; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {subtitle && <p className="muted">{subtitle}</p>}
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </div>
  );
}

export function Meter({ label, value, detail }: { label: string; value: number | null; detail?: string }) {
  const v = value ?? 0;
  const tone = v >= 90 ? "err" : v >= 75 ? "warn" : "ok";
  return (
    <div className="meter">
      <div className="meter-row">
        <span>{label}</span>
        <span className="muted tabular">
          {value === null ? "—" : `${v.toFixed(0)}%`}
          {detail ? ` · ${detail}` : ""}
        </span>
      </div>
      <div
        className="meter-track"
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={value === null ? undefined : Math.round(v)}
      >
        <div className={`meter-fill meter-${tone}`} style={{ width: `${v}%` }} />
      </div>
    </div>
  );
}

export interface TabDef {
  id: string;
  label: ReactNode;
}

export function Tabs({
  tabs,
  active,
  onChange,
  testIdPrefix = "tab",
}: {
  tabs: TabDef[];
  active: string;
  onChange: (id: string) => void;
  testIdPrefix?: string;
}) {
  const onKey = (e: React.KeyboardEvent, idx: number) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    e.preventDefault();
    const next = tabs[(idx + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
    if (next) {
      onChange(next.id);
      document.getElementById(`${testIdPrefix}-${next.id}`)?.focus();
    }
  };
  return (
    <div className="tabs" role="tablist">
      {tabs.map((t, i) => (
        <button
          key={t.id}
          id={`${testIdPrefix}-${t.id}`}
          type="button"
          role="tab"
          aria-selected={active === t.id}
          tabIndex={active === t.id ? 0 : -1}
          className={`tab${active === t.id ? " tab-active" : ""}`}
          data-testid={`${testIdPrefix}-${t.id}`}
          onClick={() => onChange(t.id)}
          onKeyDown={(e) => onKey(e, i)}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}

export function Dialog({
  title,
  open,
  onClose,
  children,
  footer,
  testId,
}: {
  title: string;
  open: boolean;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  testId?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  useEffect(() => {
    if (!open) return;
    const prev = document.activeElement as HTMLElement | null;
    const first = ref.current?.querySelector<HTMLElement>("input, select, textarea, button:not(.dialog-close)");
    first?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      prev?.focus?.();
    };
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="dialog-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="dialog" role="dialog" aria-modal="true" aria-labelledby={titleId} ref={ref} data-testid={testId}>
        <header className="dialog-head">
          <h2 id={titleId}>{title}</h2>
          <button type="button" className="btn btn-ghost btn-sm dialog-close" aria-label="Close" onClick={onClose}>
            ✕
          </button>
        </header>
        <div className="dialog-body">{children}</div>
        {footer && <footer className="dialog-foot">{footer}</footer>}
      </div>
    </div>
  );
}

export function KeyValues({ items }: { items: [ReactNode, ReactNode][] }) {
  return (
    <dl className="kv">
      {items.map(([k, v], i) => (
        <div key={i} className="kv-row">
          <dt>{k}</dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Spinner({ label = "Working" }: { label?: string }) {
  return <span className="spinner" role="status" aria-label={label} />;
}

/** Renders loading / error states for a react-query result, then children with data. */
export function QueryView<T>({
  q,
  children,
  lines = 4,
}: {
  q: { isPending: boolean; isError: boolean; error: unknown; data: T | undefined; refetch: () => unknown };
  children: (data: T) => ReactNode;
  lines?: number;
}) {
  if (q.isPending) return <Skeleton lines={lines} />;
  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />;
  return <>{children(q.data as T)}</>;
}

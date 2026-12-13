import type { ServiceHealth } from "../api/types";
import { EmptyState, StatusChip } from "./ui";

export function ServiceList({ services }: { services: ServiceHealth[] }) {
  if (services.length === 0) return <EmptyState title="No services reported" />;
  return (
    <ul className="services" data-testid="service-list">
      {services.map((s) => (
        <li key={s.name} className="service">
          <span className={`dot dot-${s.status === "up" ? "ok" : "err"}`} aria-hidden="true" />
          <span className="service-name">{s.name}</span>
          <span className="muted service-detail" title={s.detail ?? undefined}>
            {s.detail ?? ""}
          </span>
          <span className="muted tabular">{s.latency_ms != null ? `${Math.round(s.latency_ms)} ms` : ""}</span>
          <StatusChip status={s.status} testId="service-status" />
        </li>
      ))}
    </ul>
  );
}

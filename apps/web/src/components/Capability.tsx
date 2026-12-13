import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { Capability } from "../api/types";
import { Skeleton } from "./ui";

export function useCapabilities() {
  return useQuery({ queryKey: ["capabilities"], queryFn: api.capabilities, staleTime: 60_000 });
}

const norm = (s: string | null | undefined) => (s ?? "").toLowerCase().replace(/[^a-z0-9]/g, "");

/**
 * Finds the capability entry for a feature. `keys` are tried in order. A key is one of:
 *  - `area:keyword`  the entry in `area` whose (descriptive) feature text contains `keyword`
 *                    — the live API describes features in prose, e.g. "Notebooks (Marimo / JupyterLab)";
 *  - `area.feature`  exact area + feature;
 *  - `name`          an exact feature name, or a whole area.
 * Matching ignores case and punctuation, so "machine_learning" and "Machine Learning" are equivalent.
 */
export function findCapability(caps: Capability[] | undefined, keys: string[]): Capability | undefined {
  if (!caps) return undefined;
  for (const key of keys) {
    const colon = key.indexOf(":");
    if (colon > 0) {
      const area = norm(key.slice(0, colon));
      const kw = norm(key.slice(colon + 1));
      const hit = caps.find((c) => norm(c.area) === area && norm(c.feature).includes(kw));
      if (hit) return hit;
      continue;
    }
    const k = norm(key);
    const qualified = key.includes(".") ? caps.find((c) => norm(`${c.area}${c.feature}`) === k) : undefined;
    if (qualified) return qualified;
    const byFeature = caps.find((c) => norm(c.feature) === k);
    if (byFeature) return byFeature;
    const byArea = caps.filter((c) => norm(c.area) === k);
    if (byArea.length) {
      // An area is available if any of its features is; report the "best" entry.
      return byArea.find((c) => isAvailable(c)) ?? byArea[0];
    }
  }
  return undefined;
}

export function isAvailable(cap: Capability | undefined): boolean {
  return cap?.status === "implemented" || cap?.status === "partial";
}

export type Fallback = "available" | "unavailable";

export interface CapabilityState {
  loading: boolean;
  available: boolean;
  cap: Capability | undefined;
  error: string | null;
}

/**
 * `fallback` decides what happens when the backend lists no entry for the feature:
 * core M1 sections default to "available" (their own endpoints report errors), while
 * features from later milestones default to "unavailable".
 */
export function useCapability(keys: string[], fallback: Fallback = "unavailable"): CapabilityState {
  const q = useCapabilities();
  const cap = findCapability(q.data, keys);
  if (q.isPending) return { loading: true, available: false, cap: undefined, error: null };
  if (q.isError) return { loading: false, available: fallback === "available", cap: undefined, error: errorMessage(q.error) };
  return { loading: false, available: cap ? isAvailable(cap) : fallback === "available", cap, error: null };
}

export function milestoneLabel(cap: Capability | undefined): string {
  const m = cap?.milestone?.trim();
  return m && m !== "-" ? `milestone ${m}` : "milestone not yet scheduled";
}

export function NotAvailable({
  title,
  cap,
  error,
  compact,
  children,
}: {
  title: string;
  cap: Capability | undefined;
  error?: string | null;
  compact?: boolean;
  children?: ReactNode;
}) {
  return (
    <div className={`na${compact ? " na-compact" : ""}`} data-testid="capability-unavailable" role="note">
      <div className="na-head">
        <span className="badge badge-muted">{cap?.status ?? "not available"}</span>
        <strong>
          {cap?.status === "unsupported" ? `${title}: Not supported (no milestone planned)` : `${title}: Not available yet (${milestoneLabel(cap)})`}
        </strong>
      </div>
      {cap?.note && <p className="muted">{cap.note}</p>}
      {error && <p className="muted">Capability matrix could not be loaded: {error}</p>}
      {children && <div className="na-body">{children}</div>}
    </div>
  );
}

export function CapabilityGate({
  keys,
  title,
  fallback = "unavailable",
  preview,
  children,
  compact,
}: {
  keys: string[];
  title: string;
  fallback?: Fallback;
  /** Description of what will come, shown (disabled) while unavailable. */
  preview?: ReactNode;
  compact?: boolean;
  children: ReactNode;
}) {
  const st = useCapability(keys, fallback);
  if (st.loading) return <Skeleton lines={3} />;
  if (!st.available) {
    return (
      <NotAvailable title={title} cap={st.cap} error={st.error} compact={compact}>
        {preview}
      </NotAvailable>
    );
  }
  return (
    <>
      {st.cap?.status === "partial" && (
        <div className="banner banner-info" role="status">
          <span className="badge badge-warn">partial</span> {title} is partially implemented
          {st.cap.note ? `: ${st.cap.note}` : "."}
        </div>
      )}
      {children}
    </>
  );
}

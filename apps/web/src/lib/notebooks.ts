import type { NotebookSession } from "../api/types";

/** Notebook names: a path segment the API accepts (no dots, slashes or spaces). */
export const NOTEBOOK_NAME = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;

/**
 * Where to open a notebook session. The editor lives on the notebook origin (same host, its own port,
 * ADR-0019) unless the API reports an explicit public URL (e.g. behind a TLS proxy).
 */
export function notebookUrl(s: Pick<NotebookSession, "url" | "path" | "port">, loc: Pick<Location, "protocol" | "hostname">): string {
  if (s.url) return s.url;
  const host = loc.hostname.includes(":") ? `[${loc.hostname}]` : loc.hostname;
  return `${loc.protocol}//${host}:${s.port}${s.path}`;
}

export function fmtBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/** Scalar values first (numbers, strings), then frame summaries; skips nulls. */
export function runValues(values: Record<string, unknown>): [string, string][] {
  const out: [string, string][] = [];
  for (const [k, v] of Object.entries(values)) {
    if (v === null || v === undefined) continue;
    if (typeof v === "object") {
      const f = v as { kind?: string; rows?: number; columns?: string[] };
      if (f.kind === "dataframe") out.push([k, `DataFrame ${f.rows ?? "?"} rows × ${f.columns?.length ?? "?"} columns`]);
      continue;
    }
    out.push([k, String(v)]);
  }
  return out.sort((a, b) => Number(a[1].startsWith("DataFrame")) - Number(b[1].startsWith("DataFrame")) || a[0].localeCompare(b[0]));
}

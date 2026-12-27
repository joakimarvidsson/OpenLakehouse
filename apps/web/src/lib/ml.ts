import type { MlModel, MlModelVersion, MlUiSession } from "../api/types";

type Metric = { key: string; label: string; higherIsBetter: boolean; hint?: string };

/** Metrics shown in the models table, in order (all metrics are in the compare view and MLflow). */
export const KEY_METRICS: Metric[] = [
  { key: "test_ic_mean", label: "IC (test)", higherIsBetter: true },
  { key: "test_ic_ir", label: "IC IR", higherIsBetter: true },
  { key: "test_hit_rate", label: "Hit rate", higherIsBetter: true },
  { key: "test_rmse", label: "RMSE", higherIsBetter: false },
];

/** The same for models that answer yes or no (ADR-0173). */
export const YES_NO_METRICS: Metric[] = [
  { key: "test_auc", label: "AUC", higherIsBetter: true, hint: "How well it puts yes before no: 0.5 is guessing, 1 is perfect" },
  {
    key: "test_top10_capture",
    label: "Yes in top 10%",
    higherIsBetter: true,
    hint: "Share of all yes among the tenth of the rows with the highest probability: 0.1 is guessing",
  },
];

/** The same for models that choose one of several labels (ADR-0183). */
export const LABEL_METRICS: Metric[] = [
  { key: "test_accuracy", label: "Right", higherIsBetter: true, hint: "Share of the later rows for which the most likely label was the right one" },
  { key: "test_most_common", label: "If always the most common", higherIsBetter: false, hint: "What always naming the most common label gets right" },
];

/** The columns worth showing: those of the kinds of models that are there. */
export function shownMetrics(models: Pick<MlModel, "versions">[]): Metric[] {
  const has = (list: Metric[]) => models.some((m) => m.versions.some((v) => list.some((x) => v.metrics[x.key] != null)));
  const kinds = [YES_NO_METRICS, LABEL_METRICS, KEY_METRICS].filter(has);
  return kinds.length ? kinds.flat() : KEY_METRICS;
}

/** What a model's result rests on, largest share first: "interest_rate_pct 41%, industry_code 26%". */
export function mainColumns(tag: string | undefined): string {
  if (!tag) return "";
  try {
    return Object.entries(JSON.parse(tag) as Record<string, number>)
      .map(([k, v]) => `${k} ${Math.round(v * 100)}%`)
      .join(", ");
  } catch {
    return "";
  }
}

/** What the last check on new rows said (ADR-0179). */
export function lastCheck(tag: string | undefined): { status: string; advice: string; good: boolean } | null {
  if (!tag) return null;
  try {
    const c = JSON.parse(tag) as { status: string; advice: string };
    return { ...c, good: c.status === "fine" || c.status === "no new rows" || c.status === "no answers yet" };
  } catch {
    return null;
  }
}

/** The families that were compared (ADR-0178), best first: "lightgbm 0.231, xgboost 0.234, average 0.252". */
export function comparedFamilies(tag: string | undefined): { count: number; text: string } | null {
  if (!tag) return null;
  try {
    const c = JSON.parse(tag) as { measure: string; scores: Record<string, number> };
    const list = Object.entries(c.scores);
    const text = list.map(([k, v]) => `${k} ${Number(v.toPrecision(3))}`).join(", ");
    return {
      count: list.filter(([k]) => k !== "average").length,
      text: `${text} (${c.measure === "rmse" ? "RMSE" : "log loss"}, lower is better)`,
    };
  } catch {
    return null;
  }
}

/**
 * Where to open the MLflow UI. It lives on the ML origin (same host, its own port, ADR-0022) unless the API
 * reports an explicit public URL (e.g. behind a TLS proxy). `sub` is a path below the UI root (e.g. a run).
 */
export function mlflowUrl(s: Pick<MlUiSession, "url" | "path" | "port">, loc: Pick<Location, "protocol" | "hostname">, sub = ""): string {
  const base = s.url ?? `${loc.protocol}//${loc.hostname.includes(":") ? `[${loc.hostname}]` : loc.hostname}:${s.port}${s.path}`;
  return `${base}${sub}`;
}

export function runLink(runId: string, experimentId?: string | null): string {
  return experimentId ? `#/experiments/${experimentId}/runs/${runId}` : `#/runs/${runId}`;
}

export function fmtMetric(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const a = Math.abs(v);
  if (a !== 0 && (a < 1e-3 || a >= 1e5)) return v.toExponential(2);
  return v.toFixed(4);
}

/** Version that holds `alias`, if any. */
export function aliasVersion(m: Pick<MlModel, "aliases">, alias: string): number | null {
  const v = m.aliases[alias];
  return v === undefined ? null : Number(v);
}

/** The best value of a metric across rows (for highlighting in the compare view). */
export function bestIndex(values: (number | null | undefined)[], higherIsBetter: boolean): number | null {
  let best: number | null = null;
  values.forEach((v, i) => {
    if (v === null || v === undefined || Number.isNaN(v)) return;
    if (best === null || (higherIsBetter ? v > values[best]! : v < values[best]!)) best = i;
  });
  return best;
}

export function higherIsBetter(metric: string): boolean {
  const known = [...KEY_METRICS, ...YES_NO_METRICS, ...LABEL_METRICS].find((m) => m.key === metric);
  if (known) return known.higherIsBetter;
  return !/(rmse|mae|loss|error|brier)/i.test(metric);
}

/** Versions that can be promoted: ready and not already holding the alias. */
export function canPromote(v: Pick<MlModelVersion, "status" | "aliases">, alias = "champion"): boolean {
  return v.status === "READY" && !v.aliases.includes(alias);
}

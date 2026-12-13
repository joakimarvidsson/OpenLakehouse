import type { SqlModelTest } from "../api/types";

/** Model names as the API accepts them (ADR-0026). */
export const MODEL_NAME = /^[a-z][a-z0-9_]{0,62}$/;
const REF = /\{\{\s*ref\(\s*(?:'([^']*)'|"([^"]*)")\s*\)\s*\}\}/g;

/** Model names referenced with {{ ref('name') }}, in order of first use. */
export function modelRefs(sql: string): string[] {
  const out: string[] = [];
  for (const m of sql.matchAll(REF)) {
    const name = m[1] ?? m[2] ?? "";
    if (!out.includes(name)) out.push(name);
  }
  return out;
}

/** Parse the tests editor (a JSON array). Returns the tests or an error message. */
export function parseTests(text: string): { tests: SqlModelTest[] } | { error: string } {
  const trimmed = text.trim();
  if (!trimmed) return { tests: [] };
  let v: unknown;
  try {
    v = JSON.parse(trimmed);
  } catch (e) {
    return { error: `Tests must be a JSON array: ${(e as Error).message}` };
  }
  if (!Array.isArray(v)) return { error: "Tests must be a JSON array of objects" };
  if (v.some((t) => typeof t !== "object" || t === null || Array.isArray(t) || typeof (t as { type?: unknown }).type !== "string"))
    return { error: 'Each test is an object with a "type", e.g. {"type": "not_null", "column": "id"}' };
  return { tests: v as SqlModelTest[] };
}

export function testLabel(t: SqlModelTest): string {
  const base =
    t.type === "min_rows"
      ? `min_rows ≥ ${t.min_rows}`
      : t.type === "expression"
        ? `expect ${t.expression}`
        : `${t.type}(${t.column ?? ""})`;
  return t.warn_only ? `${base} (warn)` : base;
}

/** Split the unique-key input ("a, b") into column names. */
export function parseKeys(text: string): string[] {
  return text
    .split(",")
    .map((k) => k.trim())
    .filter(Boolean);
}

export const INCREMENTAL_HINT =
  "{% if is_incremental() %} WHERE trade_date > (SELECT max(trade_date) FROM {{ this }}) {% endif %}";

export const MODEL_TEMPLATE = `-- One SELECT. Reference other models with {{ ref('model_name') }}.
SELECT symbol, count(*) AS days, avg(ret_1d) AS mean_ret_1d
FROM lakehouse.gld_markets.fct_daily_features
GROUP BY symbol`;

export const TESTS_TEMPLATE = `[
  {"type": "unique", "column": "symbol"},
  {"type": "min_rows", "min_rows": 1}
]`;

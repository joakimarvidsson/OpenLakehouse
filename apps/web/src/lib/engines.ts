import type { Engine } from "../api/types";

/** Option label for the engine selector: name, version when known, and why it cannot be picked. */
export function engineLabel(e: Engine): string {
  const name = e.version ? `${e.name} ${e.version}` : e.name;
  if (e.available) return name;
  return e.configured ? `${name} (unreachable)` : `${name} (not in this deployment)`;
}

/** One-line hint shown under the toolbar: dialect, catalogs and whether this user may write. */
export function engineNote(e: Engine | undefined, canWrite: boolean): string {
  if (!e) return "";
  const time = e.name === "trino" ? "FOR VERSION AS OF <snapshot_id>" : "AT (VERSION => <snapshot_id>)";
  const access = canWrite
    ? "Writes: CREATE TABLE / INSERT INTO lakehouse.<namespace>.<table>"
    : "Read-only: writes require the engineer role";
  return `${e.name === "trino" ? "Trino" : "DuckDB"} SQL on lakehouse.<namespace>.<table> · time travel: ${time} · ${access}`;
}

/** Export (CSV/Parquet) runs on DuckDB; other engines' dialects are not re-run there. */
export function canExport(engine: string): boolean {
  return engine === "duckdb";
}

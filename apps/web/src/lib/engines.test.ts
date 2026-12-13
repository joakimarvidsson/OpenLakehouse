import { describe, expect, it } from "vitest";
import type { Engine } from "../api/types";
import { canExport, engineLabel, engineNote } from "./engines";

const duck: Engine = { name: "duckdb", available: true, description: null };
const trino: Engine = { name: "trino", available: true, configured: true, version: "483", description: null };

describe("engine selector helpers", () => {
  it("labels engines with version and availability", () => {
    expect(engineLabel(duck)).toBe("duckdb");
    expect(engineLabel(trino)).toBe("trino 483");
    expect(engineLabel({ ...trino, available: false, version: null })).toBe("trino (unreachable)");
    expect(engineLabel({ ...trino, available: false, configured: false, version: null })).toBe(
      "trino (not in this deployment)",
    );
  });

  it("describes dialect and write access", () => {
    expect(engineNote(trino, false)).toContain("FOR VERSION AS OF");
    expect(engineNote(trino, false)).toContain("Read-only");
    expect(engineNote(duck, true)).toContain("AT (VERSION =>");
    expect(engineNote(duck, true)).toContain("INSERT INTO lakehouse.");
    expect(engineNote(undefined, true)).toBe("");
  });

  it("exports only through DuckDB", () => {
    expect(canExport("duckdb")).toBe(true);
    expect(canExport("trino")).toBe(false);
  });
});

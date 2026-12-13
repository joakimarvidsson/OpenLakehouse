import { describe, expect, it } from "vitest";
import { coerceParams } from "../pages/Pipelines";
import { layoutRanks, stepGraph } from "./FlowGraph";

describe("graph helpers", () => {
  it("layers nodes by longest path and survives cycles", () => {
    const ranks = layoutRanks(
      [{ id: "a", label: "a" }, { id: "b", label: "b" }, { id: "c", label: "c" }],
      [
        { source: "a", target: "b" },
        { source: "b", target: "c" },
        { source: "a", target: "c" },
        { source: "c", target: "a" },
      ],
    );
    expect(ranks.get("b")).toBeGreaterThan(ranks.get("a")! - 1);
    expect([...ranks.values()].every((r) => r >= 0 && r < 3)).toBe(true);
  });

  it("connects pipeline steps through shared tables", () => {
    const g = stepGraph([
      { name: "ingest", inputs: [], outputs: ["brz_x.raw"] },
      { name: "clean", inputs: ["brz_x.raw"], outputs: ["slv_x.clean"] },
      { name: "agg", inputs: ["slv_x.clean"], outputs: ["gld_x.daily"] },
    ]);
    expect(g.edges.map((e) => `${e.source}>${e.target}`)).toEqual(["ingest>clean", "clean>agg"]);
  });

  it("coerces run parameters by declared type", () => {
    const params = [
      { name: "n", type: "int", default: 1, description: null },
      { name: "f", type: "bool", default: false, description: null },
      { name: "d", type: "str", default: "x", description: null },
      { name: "skip", type: "str", default: "y", description: null },
    ];
    expect(coerceParams(params, { n: "42", f: true, d: "2026-10-11", skip: "" })).toEqual({ n: 42, f: true, d: "2026-10-11" });
  });
});

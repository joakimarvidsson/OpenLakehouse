import { describe, expect, it } from "vitest";
import { foldDiff, lineDiff } from "./linediff";

const show = (a: string, b: string) => lineDiff(a, b).map((l) => ({ same: " ", add: "+", del: "-" })[l.kind] + l.text);

describe("lineDiff", () => {
  it("keeps unchanged lines and marks removed and added ones", () => {
    expect(show("SELECT a\nFROM t\nLIMIT 5", "SELECT a, b\nFROM t\nWHERE a > 1\nLIMIT 5")).toEqual([
      "-SELECT a",
      "+SELECT a, b",
      " FROM t",
      "+WHERE a > 1",
      " LIMIT 5",
    ]);
  });

  it("shows additions and removals at the end, and no change for equal texts", () => {
    expect(show("a", "a\nb")).toEqual([" a", "+b"]);
    expect(show("a\nb", "a")).toEqual([" a", "-b"]);
    expect(show("a\nb", "a\nb")).toEqual([" a", " b"]);
  });

  it("leaves out the lines far from a change", () => {
    const a = Array.from({ length: 20 }, (_, i) => `l${i}`);
    const b = a.map((l) => (l === "l10" ? "new" : l));
    const folded = foldDiff(lineDiff(a.join("\n"), b.join("\n")));
    expect(folded.map((l) => (typeof l === "number" ? l : l.text))).toEqual([7, "l7", "l8", "l9", "l10", "new", "l11", "l12", "l13", 6]);
  });

  it("replaces all of what is too long to compare", () => {
    const text = (p: string) => ["first", ...Array.from({ length: 3000 }, (_, i) => p + i), "last"].join("\n");
    const kinds = lineDiff(text("a"), text("b")).map((l) => l.kind);
    expect([kinds[0], kinds[1], kinds[3001], kinds[6001], kinds.length]).toEqual(["same", "del", "add", "same", 6002]);
  });
});

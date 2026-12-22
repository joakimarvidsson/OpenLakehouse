import { describe, expect, it } from "vitest";
import { lineDiff } from "./linediff";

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
});

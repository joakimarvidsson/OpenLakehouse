import { describe, expect, it } from "vitest";
import { MODEL_NAME, modelRefs, parseKeys, parseTests, testLabel } from "./transforms";

describe("transforms helpers", () => {
  it("finds refs in order of first use", () => {
    expect(modelRefs("SELECT * FROM {{ ref('a') }} JOIN {{ref(\"b\")}} USING (x) JOIN {{ ref('a') }}")).toEqual(["a", "b"]);
    expect(modelRefs("SELECT 1")).toEqual([]);
  });

  it("validates model names like the API", () => {
    expect(MODEL_NAME.test("daily_returns")).toBe(true);
    expect(MODEL_NAME.test("Daily")).toBe(false);
    expect(MODEL_NAME.test("1x")).toBe(false);
    expect(MODEL_NAME.test("a-b")).toBe(false);
  });

  it("parses the tests editor", () => {
    expect(parseTests("")).toEqual({ tests: [] });
    expect(parseTests('[{"type":"unique","column":"id"}]')).toEqual({ tests: [{ type: "unique", column: "id" }] });
    expect(parseTests("{")).toHaveProperty("error");
    expect(parseTests('{"type":"unique"}')).toHaveProperty("error");
    expect(parseTests('[{"column":"id"}]')).toHaveProperty("error");
  });

  it("splits unique keys", () => {
    expect(parseKeys(" a, b ,, c ")).toEqual(["a", "b", "c"]);
    expect(parseKeys("")).toEqual([]);
  });

  it("labels tests", () => {
    expect(testLabel({ type: "min_rows", min_rows: 3 })).toBe("min_rows ≥ 3");
    expect(testLabel({ type: "not_null", column: "id", warn_only: true })).toBe("not_null(id) (warn)");
  });
});

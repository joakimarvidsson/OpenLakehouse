import { describe, expect, it } from "vitest";
import { fmtBytes, NOTEBOOK_NAME, notebookUrl, runValues } from "./notebooks";

describe("notebooks helpers", () => {
  it("builds the notebook-origin URL from the session", () => {
    const s = { url: null, path: "/notebooks/?file=research/gold.py", port: 8081 };
    expect(notebookUrl(s, { protocol: "http:", hostname: "127.0.0.1" })).toBe("http://127.0.0.1:8081/notebooks/?file=research/gold.py");
    expect(notebookUrl(s, { protocol: "https:", hostname: "::1" })).toBe("https://[::1]:8081/notebooks/?file=research/gold.py");
    expect(notebookUrl({ ...s, url: "https://nb.example.com/notebooks/?file=a/b.py" }, { protocol: "http:", hostname: "x" })).toBe(
      "https://nb.example.com/notebooks/?file=a/b.py",
    );
  });

  it("validates names like the API", () => {
    for (const ok of ["gold", "Gold_2", "a-b", "9x"]) expect(NOTEBOOK_NAME.test(ok)).toBe(true);
    for (const bad of ["", "../x", "a/b", ".x", "x.py", "a b", "-x", "a".repeat(65)]) expect(NOTEBOOK_NAME.test(bad)).toBe(false);
  });

  it("formats run values and sizes", () => {
    expect(runValues({ row_count: 1041, user: "ana", features: { kind: "dataframe", rows: 3, columns: ["a"] }, none: null })).toEqual([
      ["row_count", "1041"],
      ["user", "ana"],
      ["features", "DataFrame 3 rows × 1 columns"],
    ]);
    expect(fmtBytes(512)).toBe("512 B");
    expect(fmtBytes(2048)).toBe("2.0 KB");
  });
});

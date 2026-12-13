import { describe, expect, it } from "vitest";
import { aliasVersion, bestIndex, canPromote, fmtMetric, higherIsBetter, mlflowUrl, runLink } from "./ml";

describe("ml helpers", () => {
  it("builds the ML-origin URL from the port unless a public URL is set", () => {
    const loc = { protocol: "http:", hostname: "127.0.0.1" };
    expect(mlflowUrl({ url: null, path: "/mlflow/", port: 8083 }, loc)).toBe("http://127.0.0.1:8083/mlflow/");
    expect(mlflowUrl({ url: null, path: "/mlflow/", port: 8083 }, { protocol: "http:", hostname: "::1" }, "#/models")).toBe(
      "http://[::1]:8083/mlflow/#/models",
    );
    expect(mlflowUrl({ url: "https://ml.example.org/mlflow/", path: "/mlflow/", port: 8083 }, loc)).toBe("https://ml.example.org/mlflow/");
    expect(runLink("abc", "3")).toBe("#/experiments/3/runs/abc");
  });

  it("formats metrics", () => {
    expect(fmtMetric(0.123456)).toBe("0.1235");
    expect(fmtMetric(null)).toBe("—");
    expect(fmtMetric(0.00001234)).toBe("1.23e-5");
    expect(fmtMetric(0)).toBe("0.0000");
  });

  it("finds aliases, best values and promotable versions", () => {
    expect(aliasVersion({ aliases: { champion: "3" } }, "champion")).toBe(3);
    expect(aliasVersion({ aliases: {} }, "champion")).toBeNull();
    expect(bestIndex([0.1, null, 0.3, 0.2], true)).toBe(2);
    expect(bestIndex([0.1, null, 0.3, 0.05], false)).toBe(3);
    expect(bestIndex([null, undefined], true)).toBeNull();
    expect(higherIsBetter("test_rmse")).toBe(false);
    expect(higherIsBetter("test_ic_mean")).toBe(true);
    expect(higherIsBetter("val_loss")).toBe(false);
    expect(canPromote({ status: "READY", aliases: ["challenger"] })).toBe(true);
    expect(canPromote({ status: "READY", aliases: ["champion"] })).toBe(false);
    expect(canPromote({ status: "PENDING_REGISTRATION", aliases: [] })).toBe(false);
  });
});

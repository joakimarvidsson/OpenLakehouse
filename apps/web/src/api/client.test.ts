import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ApiError,
  filenameFromDisposition,
  getToken,
  request,
  setToken,
  setUnauthorizedHandler,
  TOKEN_KEY,
} from "./client";
import { api } from "./endpoints";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

describe("api client", () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    setUnauthorizedHandler(null);
  });

  it("sends the bearer token from sessionStorage", async () => {
    setToken("tok-123");
    expect(sessionStorage.getItem(TOKEN_KEY)).toBe("tok-123");
    fetchMock.mockResolvedValueOnce(jsonResponse(200, { status: "ok", services: [] }));

    await api.health();

    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/health");
    expect((init!.headers as Record<string, string>).Authorization).toBe("Bearer tok-123");
  });

  it("omits Authorization when there is no token and encodes query params", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(200, []));
    await api.runs("daily sales", 10);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/pipelines/runs?pipeline=daily+sales&limit=10");
    expect((init!.headers as Record<string, string>).Authorization).toBeUndefined();
  });

  it("on 401 clears the token, notifies the app and throws ApiError with detail", async () => {
    setToken("expired");
    const onUnauthorized = vi.fn();
    setUnauthorizedHandler(onUnauthorized);
    fetchMock.mockResolvedValueOnce(jsonResponse(401, { detail: "Token expired" }));

    const err = await request("/auth/me").catch((e: unknown) => e);

    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(401);
    expect((err as ApiError).detail).toBe("Token expired");
    expect(getToken()).toBeNull();
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it("does not trigger logout when the login call itself returns 401", async () => {
    const onUnauthorized = vi.fn();
    setUnauthorizedHandler(onUnauthorized);
    fetchMock.mockResolvedValueOnce(jsonResponse(401, { detail: "Invalid username or password" }));

    await expect(api.login("admin", "wrong")).rejects.toMatchObject({ status: 401, detail: "Invalid username or password" });
    expect(onUnauthorized).not.toHaveBeenCalled();
    const [, init] = fetchMock.mock.calls[0]!;
    expect(JSON.parse(String(init!.body))).toEqual({ username: "admin", password: "wrong" });
  });

  it("formats FastAPI 422 validation details", async () => {
    setToken("t");
    fetchMock.mockResolvedValueOnce(
      jsonResponse(422, { detail: [{ loc: ["body", "name"], msg: "Field required", type: "missing" }] }),
    );
    await expect(api.createNamespace({ name: "" })).rejects.toMatchObject({ status: 422, detail: "name: Field required" });
  });

  it("reports network failures as ApiError status 0", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(api.capabilities()).rejects.toMatchObject({ status: 0 });
  });

  it("parses Content-Disposition filenames", () => {
    expect(filenameFromDisposition('attachment; filename="result.csv"')).toBe("result.csv");
    expect(filenameFromDisposition("attachment; filename*=UTF-8''q%20result.parquet")).toBe("q result.parquet");
    expect(filenameFromDisposition(null)).toBeNull();
  });
});

describe("streamRequest", () => {
  it("parses server-sent events split across chunks", async () => {
    const { streamRequest } = await import("./client");
    const enc = new TextEncoder();
    const chunks = ['event: step\ndata: {"tool":', '"a"}\n\nevent: tu', 'rn\ndata: {"answer":"ok"}\n\n'];
    const body = new ReadableStream({
      start(c) {
        for (const x of chunks) c.enqueue(enc.encode(x));
        c.close();
      },
    });
    vi.stubGlobal("fetch", vi.fn(async () => new Response(body, { status: 200 })));
    const seen: unknown[] = [];
    await streamRequest("/x", {}, (e) => seen.push(e));
    expect(seen).toEqual([
      { event: "step", data: { tool: "a" } },
      { event: "turn", data: { answer: "ok" } },
    ]);
    vi.unstubAllGlobals();
  });
});

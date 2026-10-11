import { describe, expect, it } from "vitest";
import type { Connection } from "../api/types";
import { buildCreatePayload, buildPatchPayload, connectionSummary, emptyConnectionForm, formFromConnection, parseHeaders } from "./connections";

const SECRET = "s3cr3t-value-do-not-echo";

const conn = (over: Partial<Connection>): Connection => ({
  id: "c1",
  name: "crm",
  kind: "postgres",
  description: "",
  config: {},
  has_secret: true,
  created_by: "admin",
  created_at: "2026-10-11T10:00:00Z",
  updated_at: "2026-10-11T10:00:00Z",
  ...over,
});

describe("buildCreatePayload", () => {
  it("puts database settings in config and the password only in secret", () => {
    const f = { ...emptyConnectionForm("postgres"), name: "crm", host: "db", port: "5433", database: "app", username: "ro", sslmode: "require", secret: SECRET };
    const body = buildCreatePayload(f);
    expect(body).toEqual({
      name: "crm",
      kind: "postgres",
      description: "",
      config: { host: "db", port: 5433, database: "app", username: "ro", sslmode: "require" },
      secret: SECRET,
    });
    expect(JSON.stringify(body.config)).not.toContain(SECRET);
  });

  it("builds http config with non-secret headers and api_key auth", () => {
    const f = {
      ...emptyConnectionForm("http"),
      name: "api",
      baseUrl: "https://api.example.com",
      headers: "Accept: application/json\n\nX-Tenant: acme",
      authType: "api_key" as const,
      authName: "X-Api-Key",
      secret: SECRET,
    };
    expect(buildCreatePayload(f)).toEqual({
      name: "api",
      kind: "http",
      description: "",
      config: {
        base_url: "https://api.example.com",
        headers: { Accept: "application/json", "X-Tenant": "acme" },
        auth: { type: "api_key", name: "X-Api-Key", location: "header" },
      },
      secret: SECRET,
    });
  });

  it("omits the secret for an http connection without auth", () => {
    const f = { ...emptyConnectionForm("http"), name: "pub", baseUrl: "https://x.org", secret: "leftover" };
    expect(buildCreatePayload(f)).not.toHaveProperty("secret");
  });

  it("builds s3 config", () => {
    const f = { ...emptyConnectionForm("s3"), name: "lake", bucket: "raw", accessKeyId: "AKIA", endpointUrl: "http://minio:9000", pathStyle: false, secret: SECRET };
    expect(buildCreatePayload(f).config).toEqual({ bucket: "raw", access_key_id: "AKIA", region: "us-east-1", path_style: false, endpoint_url: "http://minio:9000" });
  });

  it("rejects a bad port and malformed header lines", () => {
    expect(() => buildCreatePayload({ ...emptyConnectionForm("mysql"), port: "70000" })).toThrow(/Port/);
    expect(() => parseHeaders("no colon here")).toThrow(/Name: value/);
  });
});

describe("edit: write-only secret", () => {
  it("never prefills the secret from a connection", () => {
    const c = conn({ config: { host: "db", database: "app", username: "ro" }, has_secret: true });
    const f = formFromConnection(c);
    expect(f.secret).toBe("");
    expect(f).toMatchObject({ name: "crm", host: "db", database: "app", username: "ro", port: "" });
  });

  it("round-trips http config into the form", () => {
    const c = conn({
      kind: "http",
      config: { base_url: "https://x.org", headers: { Accept: "text/csv" }, auth: { type: "basic", username: "bob", location: "header" }, test_path: "/ping" },
    });
    expect(formFromConnection(c)).toMatchObject({ baseUrl: "https://x.org", headers: "Accept: text/csv", authType: "basic", authUsername: "bob", testPath: "/ping", secret: "" });
  });

  it("a blank secret on PATCH keeps the stored one (no secret key sent)", () => {
    const f = formFromConnection(conn({ config: { host: "db", database: "app", username: "ro" } }));
    const patch = buildPatchPayload(f);
    expect(patch).toEqual({ description: "", config: { host: "db", database: "app", username: "ro" } });
    expect(patch).not.toHaveProperty("secret");
    expect(patch).not.toHaveProperty("clear_secret");
  });

  it("a typed secret replaces it; clear_secret wins over a typed secret", () => {
    const f = { ...formFromConnection(conn({ config: { host: "db", database: "app", username: "ro" } })), secret: SECRET };
    expect(buildPatchPayload(f).secret).toBe(SECRET);
    expect(buildPatchPayload({ ...f, clearSecret: true })).toMatchObject({ clear_secret: true });
    expect(buildPatchPayload({ ...f, clearSecret: true })).not.toHaveProperty("secret");
  });
});

describe("connectionSummary", () => {
  it("shows key non-secret settings per kind", () => {
    expect(connectionSummary(conn({ config: { host: "db", port: 5432, database: "app", username: "ro" } }))).toBe("ro@db:5432/app");
    expect(connectionSummary(conn({ kind: "http", config: { base_url: "https://x.org", auth: { type: "bearer" } } }))).toBe("https://x.org (auth: bearer)");
    expect(connectionSummary(conn({ kind: "s3", config: { bucket: "raw" } }))).toBe("s3://raw");
  });
});

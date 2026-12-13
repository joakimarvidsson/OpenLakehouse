// Pure helpers for the Connections screen: form state ↔ API payloads. Kept free of React for unit tests.
//
// The connection secret (database password, API token, S3 secret key) is write-only: it is never read
// back from the API, never prefilled, and only sent when the user typed a new one.
import type { Connection, ConnectionIn, ConnectionKind, ConnectionPatch } from "../api/types";

export const CONNECTION_KINDS: ConnectionKind[] = ["postgres", "mysql", "http", "s3"];
export const HTTP_AUTH_TYPES = ["none", "bearer", "api_key", "basic"] as const;
export type HttpAuthType = (typeof HTTP_AUTH_TYPES)[number];
export const SSL_MODES = ["", "disable", "allow", "prefer", "require", "verify-ca", "verify-full"] as const;
export const NAME_PATTERN = /^[a-z][a-z0-9_-]{0,63}$/;

export interface ConnectionForm {
  name: string;
  kind: ConnectionKind;
  description: string;
  // postgres / mysql
  host: string;
  port: string;
  database: string;
  username: string;
  sslmode: string;
  // http
  baseUrl: string;
  /** Non-secret headers, one `Name: value` per line. */
  headers: string;
  authType: HttpAuthType;
  authName: string;
  authLocation: "header" | "query";
  authUsername: string;
  testPath: string;
  // s3
  bucket: string;
  accessKeyId: string;
  endpointUrl: string;
  region: string;
  pathStyle: boolean;
  /** Write-only. Empty on edit means "keep the stored secret". */
  secret: string;
  clearSecret: boolean;
}

export function emptyConnectionForm(kind: ConnectionKind = "postgres"): ConnectionForm {
  return {
    name: "",
    kind,
    description: "",
    host: "",
    port: "",
    database: "",
    username: "",
    sslmode: "",
    baseUrl: "",
    headers: "",
    authType: "none",
    authName: "",
    authLocation: "header",
    authUsername: "",
    testPath: "",
    bucket: "",
    accessKeyId: "",
    endpointUrl: "",
    region: "us-east-1",
    pathStyle: true,
    secret: "",
    clearSecret: false,
  };
}

const str = (v: unknown): string => (v === null || v === undefined ? "" : String(v));

/** Form state for editing an existing connection. The secret is never prefilled. */
export function formFromConnection(c: Connection): ConnectionForm {
  const cfg = c.config ?? {};
  const f = emptyConnectionForm(c.kind);
  f.name = c.name;
  f.description = c.description ?? "";
  if (c.kind === "postgres" || c.kind === "mysql") {
    f.host = str(cfg.host);
    f.port = str(cfg.port);
    f.database = str(cfg.database);
    f.username = str(cfg.username);
    f.sslmode = str(cfg.sslmode);
  } else if (c.kind === "http") {
    f.baseUrl = str(cfg.base_url);
    const headers = (cfg.headers ?? {}) as Record<string, unknown>;
    f.headers = Object.entries(headers)
      .map(([k, v]) => `${k}: ${str(v)}`)
      .join("\n");
    const auth = (cfg.auth ?? {}) as Record<string, unknown>;
    const t = str(auth.type) as HttpAuthType;
    f.authType = HTTP_AUTH_TYPES.includes(t) ? t : "none";
    f.authName = str(auth.name);
    f.authLocation = auth.location === "query" ? "query" : "header";
    f.authUsername = str(auth.username);
    f.testPath = str(cfg.test_path);
  } else if (c.kind === "s3") {
    f.bucket = str(cfg.bucket);
    f.accessKeyId = str(cfg.access_key_id);
    f.endpointUrl = str(cfg.endpoint_url);
    f.region = str(cfg.region) || "us-east-1";
    f.pathStyle = cfg.path_style === undefined ? true : Boolean(cfg.path_style);
  }
  return f;
}

/** Parses `Name: value` lines into a header map. Throws on a malformed line. */
export function parseHeaders(text: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    const idx = line.indexOf(":");
    if (idx <= 0) throw new Error(`Header line must be "Name: value", got "${line}"`);
    out[line.slice(0, idx).trim()] = line.slice(idx + 1).trim();
  }
  return out;
}

/** True when this kind/auth needs a secret to be usable. */
export function secretApplies(f: Pick<ConnectionForm, "kind" | "authType">): boolean {
  return f.kind !== "http" || f.authType !== "none";
}

/** Label for the secret field per kind. */
export function secretLabel(f: Pick<ConnectionForm, "kind" | "authType">): string {
  if (f.kind === "postgres" || f.kind === "mysql") return "Password";
  if (f.kind === "s3") return "Secret access key";
  if (f.authType === "bearer") return "Bearer token";
  if (f.authType === "api_key") return "API key";
  if (f.authType === "basic") return "Password";
  return "Secret";
}

/** Builds the non-secret `config` object for a kind. Throws Error with a user-facing message. */
export function buildConfig(f: ConnectionForm): Record<string, unknown> {
  if (f.kind === "postgres" || f.kind === "mysql") {
    const cfg: Record<string, unknown> = { host: f.host.trim(), database: f.database.trim(), username: f.username.trim() };
    if (f.port.trim()) {
      const port = Number(f.port);
      if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error("Port must be a whole number between 1 and 65535");
      cfg.port = port;
    }
    if (f.kind === "postgres" && f.sslmode) cfg.sslmode = f.sslmode;
    return cfg;
  }
  if (f.kind === "http") {
    const auth: Record<string, unknown> = { type: f.authType };
    if (f.authType === "api_key") {
      auth.name = f.authName.trim();
      auth.location = f.authLocation;
    }
    if (f.authType === "basic") auth.username = f.authUsername.trim();
    const cfg: Record<string, unknown> = { base_url: f.baseUrl.trim(), headers: parseHeaders(f.headers), auth };
    if (f.testPath.trim()) cfg.test_path = f.testPath.trim();
    return cfg;
  }
  const cfg: Record<string, unknown> = {
    bucket: f.bucket.trim(),
    access_key_id: f.accessKeyId.trim(),
    region: f.region.trim() || "us-east-1",
    path_style: f.pathStyle,
  };
  if (f.endpointUrl.trim()) cfg.endpoint_url = f.endpointUrl.trim();
  return cfg;
}

/** POST /connections body. The secret is included only when typed and only as `secret`. */
export function buildCreatePayload(f: ConnectionForm): ConnectionIn {
  const body: ConnectionIn = { name: f.name.trim(), kind: f.kind, description: f.description.trim(), config: buildConfig(f) };
  if (f.secret && secretApplies(f)) body.secret = f.secret;
  return body;
}

/** PATCH /connections/{id} body. A blank secret keeps the stored one (the API only replaces it when sent). */
export function buildPatchPayload(f: ConnectionForm): ConnectionPatch {
  const body: ConnectionPatch = { description: f.description.trim(), config: buildConfig(f) };
  if (f.clearSecret) body.clear_secret = true;
  else if (f.secret && secretApplies(f)) body.secret = f.secret;
  return body;
}

/** One-line summary of the key non-secret settings, for the connections table. */
export function connectionSummary(c: Pick<Connection, "kind" | "config">): string {
  const cfg = c.config ?? {};
  if (c.kind === "postgres" || c.kind === "mysql") {
    const port = cfg.port ? `:${str(cfg.port)}` : "";
    return `${str(cfg.username)}@${str(cfg.host)}${port}/${str(cfg.database)}`;
  }
  if (c.kind === "http") {
    const auth = (cfg.auth ?? {}) as Record<string, unknown>;
    const t = str(auth.type) || "none";
    return `${str(cfg.base_url)}${t !== "none" ? ` (auth: ${t})` : ""}`;
  }
  if (c.kind === "s3") {
    return `s3://${str(cfg.bucket)}${cfg.endpoint_url ? ` @ ${str(cfg.endpoint_url)}` : ""}`;
  }
  return "";
}

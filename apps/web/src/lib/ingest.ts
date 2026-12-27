// Pure helpers for the "Ingest data" flow: friendly form state → connector pipeline params
// (ingest_sql / ingest_rest / ingest_file, see docs/api-contract.md). Kept free of React for unit tests.
//
// Pipeline params are flat scalars, so structured options (query_params, paginator_options) are sent
// as JSON *strings*. The API re-validates everything and answers 422 with a safe message.

export type IngestSource = "sql" | "rest" | "file";
export type IngestMode = "append" | "replace" | "merge";

export const INGEST_PIPELINE: Record<IngestSource, string> = {
  sql: "ingest_sql",
  rest: "ingest_rest",
  file: "ingest_file",
};
export const INGEST_MODES: IngestMode[] = ["append", "replace", "merge"];
export const FILE_FORMATS = ["auto", "csv", "json", "jsonl", "parquet", "document"] as const;
export const DATA_EXT = [".csv", ".json", ".jsonl", ".ndjson", ".parquet"];
/** Files that become one row per passage (ADR-0100). */
export const DOCUMENT_EXT = [".pdf", ".docx", ".pptx", ".html", ".htm", ".md", ".txt", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"];
export const BRONZE_PREFIX = "brz_";
const IDENT = /^[a-z][a-z0-9_]{0,62}$/;

export type PaginatorStyle = "auto" | "none" | "page_number" | "offset" | "cursor" | "link_header" | "json_link";
export interface PaginatorOption {
  name: string;
  kind: "string" | "int" | "bool";
  required?: boolean;
  placeholder?: string;
}

/** Options each paginator accepts (mirrors the connector's PAGINATORS table); blank = server default. */
export const PAGINATOR_OPTIONS: Record<PaginatorStyle, PaginatorOption[]> = {
  auto: [],
  none: [],
  page_number: [
    { name: "page_param", kind: "string", placeholder: "page" },
    { name: "base_page", kind: "int", placeholder: "1" },
    { name: "total_path", kind: "string", placeholder: "e.g. total_pages" },
    { name: "maximum_page", kind: "int" },
    { name: "stop_after_empty_page", kind: "bool" },
  ],
  offset: [
    { name: "limit", kind: "int", required: true, placeholder: "100" },
    { name: "offset_param", kind: "string", placeholder: "offset" },
    { name: "limit_param", kind: "string", placeholder: "limit" },
    { name: "total_path", kind: "string", placeholder: "e.g. total" },
    { name: "maximum_offset", kind: "int" },
    { name: "stop_after_empty_page", kind: "bool" },
  ],
  cursor: [
    { name: "cursor_path", kind: "string", required: true, placeholder: "e.g. next_cursor" },
    { name: "cursor_param", kind: "string", placeholder: "cursor" },
  ],
  link_header: [{ name: "links_next_key", kind: "string", placeholder: "next" }],
  json_link: [{ name: "next_url_path", kind: "string", placeholder: "next" }],
};
export const PAGINATORS = Object.keys(PAGINATOR_OPTIONS) as PaginatorStyle[];

export interface IngestForm {
  source: IngestSource;
  // target (all sources)
  namespace: string;
  table: string;
  mode: IngestMode;
  mergeKeys: string;
  // sql
  sqlConnection: string;
  sqlFrom: "table" | "query";
  sqlTable: string;
  sqlQuery: string;
  /** Bring in changes and deletions from the database's log (PostgreSQL, ADR-0200). */
  sqlFollow: boolean;
  publication: string;
  incrementalColumn: string;
  chunkSize: string;
  // rest
  restVia: "connection" | "url";
  restConnection: string;
  baseUrl: string;
  path: string;
  queryParams: string;
  records: string;
  paginator: PaginatorStyle;
  paginatorOptions: Record<string, string>;
  maxPages: string;
  // file
  fileSource: string;
  fileConnection: string;
  format: (typeof FILE_FORMATS)[number];
  csvDelimiter: string;
  searchable: boolean;
}

export function emptyIngestForm(source: IngestSource = "file"): IngestForm {
  return {
    source,
    namespace: "",
    table: "",
    mode: "append",
    mergeKeys: "",
    sqlConnection: "",
    sqlFrom: "table",
    sqlTable: "",
    sqlQuery: "",
    sqlFollow: false,
    publication: "",
    incrementalColumn: "",
    chunkSize: "",
    restVia: "connection",
    restConnection: "",
    baseUrl: "",
    path: "",
    queryParams: "",
    records: "",
    paginator: "auto",
    paginatorOptions: {},
    maxPages: "",
    fileSource: "",
    fileConnection: "",
    format: "auto",
    csvDelimiter: "",
    searchable: true,
  };
}

export class IngestFormError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "IngestFormError";
  }
}

/** Following a table has its own pipeline: the table stays equal to the source, so there is no write mode to choose. */
export function followsChanges(form: Pick<IngestForm, "source" | "sqlFrom" | "sqlFollow">): boolean {
  return form.source === "sql" && form.sqlFrom === "table" && form.sqlFollow;
}

export function isDocument(form: Pick<IngestForm, "source" | "fileSource" | "format">): boolean {
  if (form.source !== "file") return false;
  if (form.format !== "auto") return form.format === "document";
  const path = form.fileSource.trim().toLowerCase().split(/[?#]/)[0]!;
  return DOCUMENT_EXT.some((e) => path.endsWith(e));
}

/** Normalises a target namespace to Bronze: lower-cases and adds the `brz_` prefix when missing. */
export function bronzeNamespace(value: string): string {
  const v = value.trim().toLowerCase();
  if (!v) return "";
  return v.startsWith(BRONZE_PREFIX) ? v : `${BRONZE_PREFIX}${v}`;
}

function int(value: string, what: string, min: number, max: number): number | undefined {
  const v = value.trim();
  if (!v) return undefined;
  const n = Number(v);
  if (!Number.isInteger(n) || n < min || n > max) throw new IngestFormError(`${what} must be a whole number between ${min} and ${max}`);
  return n;
}

function jsonObjectString(value: string, what: string): string | undefined {
  const v = value.trim();
  if (!v) return undefined;
  let parsed: unknown;
  try {
    parsed = JSON.parse(v);
  } catch {
    throw new IngestFormError(`${what} must be a JSON object, e.g. {"per_page": 100}`);
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new IngestFormError(`${what} must be a JSON object`);
  return JSON.stringify(parsed);
}

/** Paginator options as the JSON string the connector expects; undefined when nothing was set. */
export function paginatorOptionsJson(style: PaginatorStyle, values: Record<string, string>): string | undefined {
  const out: Record<string, unknown> = {};
  for (const opt of PAGINATOR_OPTIONS[style]) {
    const raw = (values[opt.name] ?? "").trim();
    if (!raw) {
      if (opt.required) throw new IngestFormError(`Paginator ${style} needs ${opt.name}`);
      continue;
    }
    if (opt.kind === "int") {
      const n = Number(raw);
      if (!Number.isInteger(n) || n < 0) throw new IngestFormError(`Paginator option ${opt.name} must be a non-negative whole number`);
      out[opt.name] = n;
    } else if (opt.kind === "bool") {
      out[opt.name] = raw === "true";
    } else {
      out[opt.name] = raw;
    }
  }
  return Object.keys(out).length ? JSON.stringify(out) : undefined;
}

/** Converts the form into `{pipeline, params}` for POST /pipelines/{name}/runs or POST /schedules. */
export function buildIngestParams(f: IngestForm): { pipeline: string; params: Record<string, unknown> } {
  const ns = bronzeNamespace(f.namespace);
  const table = f.table.trim();
  if (!ns || !table) throw new IngestFormError("Target namespace and table are required");
  if (!IDENT.test(ns) || ns.length <= BRONZE_PREFIX.length) {
    throw new IngestFormError(`Target namespace must be brz_<name> using lowercase letters, digits and _ (got ${ns})`);
  }
  if (!IDENT.test(table)) throw new IngestFormError("Target table must start with a lowercase letter and use lowercase letters, digits and _");

  if (followsChanges(f)) {
    if (!f.sqlConnection.trim()) throw new IngestFormError("Pick a postgres connection");
    if (!f.sqlTable.trim()) throw new IngestFormError("Source table is required");
    const follow: Record<string, unknown> = { target_namespace: ns, target_table: table, connection: f.sqlConnection.trim(), table: f.sqlTable.trim() };
    if (f.publication.trim()) follow.publication = f.publication.trim();
    return { pipeline: "ingest_changes", params: follow };
  }

  const params: Record<string, unknown> = { target_namespace: ns, target_table: table, mode: f.mode };
  const keys = f.mergeKeys
    .split(",")
    .map((k) => k.trim())
    .filter(Boolean);
  if (f.mode === "merge") {
    if (!keys.length) throw new IngestFormError("Merge mode needs at least one merge key column");
    params.merge_keys = keys.join(",");
  }
  const set = (k: string, v: string | number | undefined) => {
    if (v === undefined) return;
    if (typeof v === "string" && !v.trim()) return;
    params[k] = typeof v === "string" ? v.trim() : v;
  };

  if (f.source === "sql") {
    if (!f.sqlConnection.trim()) throw new IngestFormError("Pick a postgres or mysql connection");
    set("connection", f.sqlConnection);
    if (f.sqlFrom === "table") {
      if (!f.sqlTable.trim()) throw new IngestFormError("Source table is required");
      set("table", f.sqlTable);
    } else {
      if (!f.sqlQuery.trim()) throw new IngestFormError("Query is required");
      set("query", f.sqlQuery);
    }
    if (f.incrementalColumn.trim() && f.mode === "replace") {
      throw new IngestFormError("An incremental column cannot be combined with replace mode");
    }
    set("incremental_column", f.incrementalColumn);
    set("chunk_size", int(f.chunkSize, "Chunk size", 1, 1_000_000));
  } else if (f.source === "rest") {
    if (f.restVia === "connection") {
      if (!f.restConnection.trim()) throw new IngestFormError("Pick an http connection or use a public base URL");
      set("connection", f.restConnection);
    } else {
      if (!/^https?:\/\/[^/]/i.test(f.baseUrl.trim())) throw new IngestFormError("Base URL must be an http(s) URL");
      set("base_url", f.baseUrl);
    }
    set("path", f.path);
    set("query_params", jsonObjectString(f.queryParams, "Query parameters"));
    set("records", f.records);
    params.paginator = f.paginator;
    set("paginator_options", paginatorOptionsJson(f.paginator, f.paginatorOptions));
    set("max_pages", int(f.maxPages, "Max pages", 1, 100_000));
  } else {
    if (!f.fileSource.trim()) throw new IngestFormError("Pick an uploaded landing file or enter a source path/URL");
    set("source", f.fileSource);
    // landing/ paths are read with platform credentials; a connection is only for s3:// and http(s):// sources.
    if (!f.fileSource.trim().startsWith("landing/")) set("connection", f.fileConnection);
    params.format = f.format;
    if (isDocument(f) && f.searchable) params.searchable = true;
    if (f.csvDelimiter) {
      if (f.csvDelimiter.length !== 1) throw new IngestFormError("CSV delimiter must be a single character");
      params.csv_delimiter = f.csvDelimiter;
    }
  }
  return { pipeline: INGEST_PIPELINE[f.source], params };
}

/** A schedule name suggestion from the target table: `ingest-<ns>-<table>` (schedule names allow - and _). */
export function suggestScheduleName(f: Pick<IngestForm, "namespace" | "table">): string {
  const ns = bronzeNamespace(f.namespace);
  const t = f.table.trim();
  return ns && t ? `ingest-${ns}-${t}`.slice(0, 128) : "";
}

/** A landing folder for files added in the chat, such as uploads/20261226-051233-407. */
export function uploadFolder(now: Date): string {
  const t = now.toISOString().replace(/[-:]/g, "");
  return `uploads/${t.slice(0, 8)}-${t.slice(9, 15)}-${t.slice(16, 19)}`;
}

/** What to ask the assistant about files that were just uploaded to one folder. */
export function loadMessage(paths: string[]): string {
  const [first = ""] = paths;
  if (paths.length === 1) return `Load the file ${first} into a table.`;
  const names = paths.map((p) => p.slice(p.lastIndexOf("/") + 1)).join(", ");
  return `Load the files in ${first.slice(0, first.lastIndexOf("/"))} into a table: ${names}`;
}

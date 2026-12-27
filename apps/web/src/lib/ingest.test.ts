import { describe, expect, it } from "vitest";
import { bronzeNamespace, buildIngestParams, emptyIngestForm, IngestFormError, isDocument, loadMessage, paginatorOptionsJson, suggestScheduleName, uploadFolder, type IngestForm } from "./ingest";

const form = (over: Partial<IngestForm>): IngestForm => ({ ...emptyIngestForm(), namespace: "brz_sales", table: "orders", ...over });

describe("bronzeNamespace", () => {
  it("adds the brz_ prefix and lower-cases", () => {
    expect(bronzeNamespace("Sales")).toBe("brz_sales");
    expect(bronzeNamespace(" brz_crm ")).toBe("brz_crm");
    expect(bronzeNamespace("")).toBe("");
  });
});

it("knows a document by its format or its name", () => {
  const doc = (over: Partial<IngestForm>) => isDocument(form({ source: "file", ...over }));
  expect(doc({ fileSource: "landing/a/Terms.PDF" })).toBe(true);
  expect(doc({ fileSource: "https://x.org/a.html?v=1.csv" })).toBe(true);
  expect(doc({ fileSource: "landing/a/*", format: "document" })).toBe(true);
  expect(doc({ fileSource: "landing/a.txt", format: "csv" })).toBe(false);
  expect(doc({ fileSource: "landing/a.csv" })).toBe(false);
  expect(isDocument(form({ source: "sql", fileSource: "a.pdf" }))).toBe(false);
});

describe("buildIngestParams", () => {
  it("makes documents searchable unless told not to, and other files never", () => {
    const build = (over: Partial<IngestForm>) => buildIngestParams(form({ source: "file", ...over })).params.searchable;
    expect(build({ fileSource: "landing/a/terms.pdf" })).toBe(true);
    expect(build({ fileSource: "landing/a/terms.pdf", searchable: false })).toBeUndefined();
    expect(build({ fileSource: "landing/a/x.csv" })).toBeUndefined();
  });

  it("asks for files that were added in the chat", () => {
    expect(uploadFolder(new Date("2026-12-26T05:12:33.407Z"))).toBe("uploads/20261226-051233-407");
    expect(loadMessage(["landing/uploads/x/a.csv"])).toBe("Load the file landing/uploads/x/a.csv into a table.");
    expect(loadMessage(["landing/uploads/x/a.csv", "landing/uploads/x/b.csv"])).toBe(
      "Load the files in landing/uploads/x into a table: a.csv, b.csv",
    );
  });

  it("builds ingest_file params for a landing file without a connection", () => {
    const b = buildIngestParams(form({ source: "file", namespace: "ui_test", fileSource: "landing/a/x.csv", fileConnection: "s3conn" }));
    expect(b).toEqual({
      pipeline: "ingest_file",
      params: { target_namespace: "brz_ui_test", target_table: "orders", mode: "append", source: "landing/a/x.csv", format: "auto" },
    });
  });

  it("keeps the connection for s3 sources and sends the CSV delimiter", () => {
    const b = buildIngestParams(form({ source: "file", fileSource: "s3://b/k/*.csv", fileConnection: "lake", format: "csv", csvDelimiter: ";" }));
    expect(b.params).toMatchObject({ source: "s3://b/k/*.csv", connection: "lake", format: "csv", csv_delimiter: ";" });
  });

  it("builds ingest_sql params from a table with merge keys and an incremental column", () => {
    const b = buildIngestParams(
      form({ source: "sql", sqlConnection: "crm", sqlTable: "public.orders", mode: "merge", mergeKeys: " id , region ", incrementalColumn: "updated_at", chunkSize: "1000" }),
    );
    expect(b).toEqual({
      pipeline: "ingest_sql",
      params: {
        target_namespace: "brz_sales",
        target_table: "orders",
        mode: "merge",
        merge_keys: "id,region",
        connection: "crm",
        table: "public.orders",
        incremental_column: "updated_at",
        chunk_size: 1000,
      },
    });
  });

  it("follows the changes of a table with its own pipeline and no write mode", () => {
    const follow = { source: "sql", sqlConnection: "crm", sqlTable: "public.orders", sqlFollow: true, mode: "merge", incrementalColumn: "x" } as const;
    expect(buildIngestParams(form(follow))).toEqual({
      pipeline: "ingest_changes",
      params: { target_namespace: "brz_sales", target_table: "orders", connection: "crm", table: "public.orders" },
    });
    expect(buildIngestParams(form({ ...follow, publication: "shop" })).params).toMatchObject({ publication: "shop" });
    expect(() => buildIngestParams(form({ ...follow, sqlTable: "" }))).toThrow(/Source table/);
    expect(buildIngestParams(form({ ...follow, sqlFrom: "query", sqlQuery: "SELECT 1", mode: "append" })).pipeline).toBe("ingest_sql");
  });

  it("sends a query instead of a table and drops merge keys outside merge mode", () => {
    const b = buildIngestParams(form({ source: "sql", sqlConnection: "crm", sqlFrom: "query", sqlTable: "ignored", sqlQuery: "SELECT 1", mergeKeys: "id" }));
    expect(b.params).toMatchObject({ query: "SELECT 1", mode: "append" });
    expect(b.params).not.toHaveProperty("table");
    expect(b.params).not.toHaveProperty("merge_keys");
  });

  it("builds ingest_rest params with JSON strings for structured options", () => {
    const b = buildIngestParams(
      form({
        source: "rest",
        restConnection: "gh",
        path: "/issues",
        records: "items",
        queryParams: '{ "per_page": 100 }',
        paginator: "offset",
        paginatorOptions: { limit: "50", offset_param: "skip", stop_after_empty_page: "false", total_path: " " },
        maxPages: "5",
      }),
    );
    expect(b).toEqual({
      pipeline: "ingest_rest",
      params: {
        target_namespace: "brz_sales",
        target_table: "orders",
        mode: "append",
        connection: "gh",
        path: "/issues",
        query_params: '{"per_page":100}',
        records: "items",
        paginator: "offset",
        paginator_options: '{"limit":50,"offset_param":"skip","stop_after_empty_page":false}',
        max_pages: 5,
      },
    });
  });

  it("uses base_url (not a connection) for public APIs", () => {
    const b = buildIngestParams(form({ source: "rest", restVia: "url", restConnection: "gh", baseUrl: "https://api.example.com" }));
    expect(b.params).toMatchObject({ base_url: "https://api.example.com", paginator: "auto" });
    expect(b.params).not.toHaveProperty("connection");
    expect(b.params).not.toHaveProperty("paginator_options");
  });

  it.each<[Partial<IngestForm>, RegExp]>([
    [{ table: "" }, /required/],
    [{ namespace: "brz_" }, /brz_<name>/],
    [{ namespace: "bad-name" }, /brz_<name>/],
    [{ table: "Orders" }, /Target table/],
    [{ mode: "merge", mergeKeys: " , " }, /merge key/],
    [{ source: "file", fileSource: "" }, /landing file/],
    [{ source: "file", fileSource: "landing/x.csv", csvDelimiter: ";;" }, /single character/],
    [{ source: "sql", sqlConnection: "" }, /connection/],
    [{ source: "sql", sqlConnection: "c", sqlTable: "t", mode: "replace", incrementalColumn: "id" }, /replace/],
    [{ source: "sql", sqlConnection: "c", sqlTable: "t", chunkSize: "0" }, /Chunk size/],
    [{ source: "rest", restConnection: "c", queryParams: "[1]" }, /JSON object/],
    [{ source: "rest", restConnection: "c", queryParams: "{oops" }, /JSON object/],
    [{ source: "rest", restVia: "url", baseUrl: "ftp://x" }, /http/],
    [{ source: "rest", restConnection: "c", paginator: "cursor" }, /cursor_path/],
  ])("rejects %j", (over, msg) => {
    expect(() => buildIngestParams(form(over))).toThrow(IngestFormError);
    expect(() => buildIngestParams(form(over))).toThrow(msg);
  });
});

describe("paginatorOptionsJson", () => {
  it("returns undefined when nothing is set and validates integers", () => {
    expect(paginatorOptionsJson("page_number", {})).toBeUndefined();
    expect(paginatorOptionsJson("auto", { page_param: "p" })).toBeUndefined();
    expect(paginatorOptionsJson("page_number", { base_page: "0", page_param: "p" })).toBe('{"page_param":"p","base_page":0}');
    expect(() => paginatorOptionsJson("page_number", { base_page: "-1" })).toThrow(/non-negative/);
  });
});

describe("suggestScheduleName", () => {
  it("derives a name from the target", () => {
    expect(suggestScheduleName({ namespace: "sales", table: "orders" })).toBe("ingest-brz_sales-orders");
    expect(suggestScheduleName({ namespace: "", table: "orders" })).toBe("");
  });
});

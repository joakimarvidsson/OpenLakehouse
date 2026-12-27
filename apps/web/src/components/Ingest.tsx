import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type ChangeEvent } from "react";
import { Link, useNavigate } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { Connection } from "../api/types";
import { fmtBytes } from "../lib/format";
import {
  bronzeNamespace,
  buildIngestParams,
  emptyIngestForm,
  DATA_EXT,
  DOCUMENT_EXT,
  FILE_FORMATS,
  followsChanges,
  INGEST_MODES,
  isDocument,
  PAGINATOR_OPTIONS,
  PAGINATORS,
  suggestScheduleName,
  type IngestForm,
  type IngestMode,
  type IngestSource,
  type PaginatorStyle,
} from "../lib/ingest";
import { Icon } from "./Icon";
import { Card, QueryView } from "./ui";

const SOURCES: { id: IngestSource; label: string }[] = [
  { id: "file", label: "File (CSV, JSON, Parquet, or a document)" },
  { id: "sql", label: "SQL database (PostgreSQL, MySQL)" },
  { id: "rest", label: "REST API" },
];

function ConnectionSelect({
  value,
  onChange,
  connections,
  kinds,
  optional,
  testId,
}: {
  value: string;
  onChange: (v: string) => void;
  connections: Connection[];
  kinds: string[];
  optional?: boolean;
  testId: string;
}) {
  const options = connections.filter((c) => kinds.includes(c.kind));
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)} data-testid={testId}>
      <option value="">{optional ? "none" : options.length ? "Choose…" : `No ${kinds.join("/")} connections yet`}</option>
      {options.map((c) => (
        <option key={c.id} value={c.name}>
          {c.name} ({c.kind})
        </option>
      ))}
    </select>
  );
}

function LandingFiles({ selected, onPick }: { selected: string; onPick: (path: string) => void }) {
  const qc = useQueryClient();
  const [folder, setFolder] = useState("");
  const fileRef = useRef<HTMLInputElement>(null);
  const files = useQuery({ queryKey: ["landing-files"], queryFn: () => api.landingFiles() });
  const upload = useMutation({
    mutationFn: (file: File) => api.uploadLanding(file, folder.trim() || undefined),
    onSuccess: (res) => {
      onPick(res.path);
      void qc.invalidateQueries({ queryKey: ["landing-files"] });
      if (fileRef.current) fileRef.current.value = "";
    },
  });
  const onFile = (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    if (f) upload.mutate(f);
  };
  return (
    <div className="stack" data-testid="landing">
      <div className="row-wrap">
        <label className="field">
          <span>Landing folder (optional)</span>
          <input value={folder} onChange={(e) => setFolder(e.target.value)} placeholder="sales/2026" className="mono" data-testid="landing-folder" />
        </label>
        <label className="field">
          <span>Upload a file</span>
          <input
            ref={fileRef}
            type="file"
            accept={[...DATA_EXT, ...DOCUMENT_EXT].join(",")}
            onChange={onFile}
            disabled={upload.isPending}
            data-testid="landing-upload"
          />
        </label>
      </div>
      <small className="muted">CSV, JSON, JSONL/NDJSON or Parquet, or a document (PDF, Word, PowerPoint, HTML, Markdown, text, or a scan if text recognition is on); stored under landing/ in the platform bucket (same name overwrites).</small>
      {upload.isPending && <div className="muted small">Uploading…</div>}
      {upload.isError && (
        <div className="banner banner-err mono-wrap" role="alert" data-testid="landing-error">
          {errorMessage(upload.error)}
        </div>
      )}
      {upload.isSuccess && (
        <div className="banner banner-ok" role="status" data-testid="landing-uploaded">
          Uploaded <span className="mono">{upload.data.path}</span> ({fmtBytes(upload.data.size)}).
        </div>
      )}
      <QueryView q={files} lines={2}>
        {(list) =>
          list.length === 0 ? (
            <p className="muted small" data-testid="landing-file-list">
              No files in landing/ yet.
            </p>
          ) : (
            <ul className="side-list" data-testid="landing-file-list" style={{ maxHeight: 220, overflow: "auto" }}>
              {list.map((f) => (
                <li key={f.path}>
                  <button
                    type="button"
                    className={`side-item${f.path === selected ? " row-selected" : ""}`}
                    aria-pressed={f.path === selected}
                    onClick={() => onPick(f.path)}
                    data-testid="landing-file"
                    data-path={f.path}
                  >
                    <span className="mono">{f.path}</span> <span className="muted small">{fmtBytes(f.size)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )
        }
      </QueryView>
    </div>
  );
}

/** Guided form for the connector pipelines: build params, then run now or save as a schedule. */
export function IngestPanel({ connections, onClose }: { connections: Connection[]; onClose?: () => void }) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [form, setForm] = useState<IngestForm>(() => emptyIngestForm("file"));
  const [scheduleName, setScheduleName] = useState("");
  const [cron, setCron] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const set = <K extends keyof IngestForm>(k: K, v: IngestForm[K]) => setForm((f) => ({ ...f, [k]: v }));
  const setOpt = (name: string, v: string) => setForm((f) => ({ ...f, paginatorOptions: { ...f.paginatorOptions, [name]: v } }));

  const run = useMutation({
    mutationFn: (b: ReturnType<typeof buildIngestParams>) => api.startRun(b.pipeline, b.params),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: ["runs"] });
      navigate(`/pipelines/runs/${encodeURIComponent(r.id)}`);
    },
  });
  const schedule = useMutation({
    mutationFn: (b: ReturnType<typeof buildIngestParams>) =>
      api.createSchedule({ name: (scheduleName || suggestScheduleName(form)).trim(), pipeline: b.pipeline, cron: cron.trim(), params: b.params }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["schedules"] });
      void qc.invalidateQueries({ queryKey: ["orchestration-status"] });
    },
  });

  const build = () => {
    setFormError(null);
    run.reset();
    schedule.reset();
    try {
      return buildIngestParams(form);
    } catch (err) {
      setFormError(errorMessage(err));
      return null;
    }
  };
  const busy = run.isPending || schedule.isPending;
  const error = formError ?? (run.isError ? errorMessage(run.error) : schedule.isError ? errorMessage(schedule.error) : null);
  const ns = bronzeNamespace(form.namespace);
  const follows = followsChanges(form);

  return (
    <Card
      title="Ingest data into Bronze"
      testId="ingest-panel"
      actions={
        onClose && (
          <button type="button" className="btn btn-ghost btn-sm" onClick={onClose} aria-label="Close ingest">
            ✕
          </button>
        )
      }
    >
      <form className="form" onSubmit={(e) => e.preventDefault()} autoComplete="off" data-testid="ingest-form">
        <label className="field">
          <span>Source</span>
          <select value={form.source} onChange={(e) => set("source", e.target.value as IngestSource)} data-testid="ingest-source">
            {SOURCES.map((s) => (
              <option key={s.id} value={s.id}>
                {s.label}
              </option>
            ))}
          </select>
        </label>

        {form.source === "file" && (
          <>
            <LandingFiles selected={form.fileSource} onPick={(p) => set("fileSource", p)} />
            <label className="field">
              <span>Source path or URL</span>
              <input
                value={form.fileSource}
                onChange={(e) => set("fileSource", e.target.value)}
                placeholder="landing/sales/*.csv, s3://bucket/key or https://…"
                className="mono"
                data-testid="ingest-file-source"
              />
              <small className="muted">* is allowed in the last path segment.</small>
            </label>
            <div className="row-wrap">
              <label className="field">
                <span>Format</span>
                <select value={form.format} onChange={(e) => set("format", e.target.value as IngestForm["format"])} data-testid="ingest-format">
                  {FILE_FORMATS.map((f) => (
                    <option key={f} value={f}>
                      {f}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span>CSV delimiter</span>
                <input value={form.csvDelimiter} onChange={(e) => set("csvDelimiter", e.target.value)} maxLength={1} placeholder="," className="mono" data-testid="ingest-csv-delimiter" />
              </label>
              {!form.fileSource.trim().startsWith("landing/") && (
                <label className="field">
                  <span>Connection (s3:// or authenticated http)</span>
                  <ConnectionSelect
                    value={form.fileConnection}
                    onChange={(v) => set("fileConnection", v)}
                    connections={connections}
                    kinds={["s3", "http"]}
                    optional
                    testId="ingest-file-connection"
                  />
                </label>
              )}
            </div>
          </>
        )}

        {isDocument(form) && (
          <div className="stack" data-testid="ingest-documents">
            <label className="check">
              <input type="checkbox" checked={form.searchable} onChange={(e) => set("searchable", e.target.checked)} data-testid="ingest-searchable" /> Let people and
              the assistant find passages by meaning (needs the local model)
            </label>
            <small className="muted">Each row of the new table is one passage, with its file and page. Loading a document again replaces its passages.</small>
          </div>
        )}

        {form.source === "sql" && (
          <>
            <label className="field">
              <span>Connection</span>
              <ConnectionSelect
                value={form.sqlConnection}
                onChange={(v) => set("sqlConnection", v)}
                connections={connections}
                kinds={follows ? ["postgres"] : ["postgres", "mysql"]}
                testId="ingest-sql-connection"
              />
            </label>
            <div className="row-wrap" role="radiogroup" aria-label="Extract from">
              <label className="field field-check">
                <input type="radio" name="sql-from" checked={form.sqlFrom === "table"} onChange={() => set("sqlFrom", "table")} data-testid="ingest-sql-from-table" />
                <span>Table</span>
              </label>
              <label className="field field-check">
                <input type="radio" name="sql-from" checked={form.sqlFrom === "query"} onChange={() => set("sqlFrom", "query")} data-testid="ingest-sql-from-query" />
                <span>SELECT query</span>
              </label>
            </div>
            {form.sqlFrom === "table" ? (
              <label className="field">
                <span>Source table</span>
                <input value={form.sqlTable} onChange={(e) => set("sqlTable", e.target.value)} placeholder="public.orders" className="mono" data-testid="ingest-sql-table" />
              </label>
            ) : (
              <label className="field">
                <span>Query</span>
                <textarea
                  value={form.sqlQuery}
                  onChange={(e) => set("sqlQuery", e.target.value)}
                  rows={3}
                  placeholder="SELECT id, amount, updated_at FROM orders"
                  className="mono"
                  data-testid="ingest-sql-query"
                />
              </label>
            )}
            {form.sqlFrom === "table" && (
              <label className="check">
                <input type="checkbox" checked={form.sqlFollow} onChange={(e) => set("sqlFollow", e.target.checked)} data-testid="ingest-sql-follow" /> Follow changes
                and deletions (PostgreSQL)
              </label>
            )}
            {follows && (
              <>
                <label className="field">
                  <span>Publication</span>
                  <input
                    value={form.publication}
                    onChange={(e) => set("publication", e.target.value)}
                    placeholder="openlakehouse"
                    className="mono"
                    data-testid="ingest-publication"
                  />
                </label>
                <small className="muted">
                  The first run copies the table. Each later run brings in only what was added, changed or deleted, so give it a schedule. The database needs
                  wal_level=logical, a primary key on the table, and a publication: CREATE PUBLICATION {form.publication.trim() || "openlakehouse"} FOR TABLE {form.sqlTable.trim() || "public.orders"}
                </small>
              </>
            )}
            {!follows && (
              <>
                <div className="row-wrap">
                  <label className="field">
                    <span>Incremental column (optional)</span>
                    <input
                      value={form.incrementalColumn}
                      onChange={(e) => set("incrementalColumn", e.target.value)}
                      placeholder="updated_at"
                      className="mono"
                      data-testid="ingest-incremental-column"
                    />
                  </label>
                  <label className="field">
                    <span>Chunk size</span>
                    <input type="number" min={1} max={1000000} value={form.chunkSize} onChange={(e) => set("chunkSize", e.target.value)} placeholder="50000" data-testid="ingest-chunk-size" />
                  </label>
                </div>
                <small className="muted">
                  With an incremental column each run only loads rows with a greater value than the previous run’s maximum. Deleted rows stay in Bronze.
                </small>
              </>
            )}
          </>
        )}

        {form.source === "rest" && (
          <>
            <div className="row-wrap" role="radiogroup" aria-label="API access">
              <label className="field field-check">
                <input type="radio" name="rest-via" checked={form.restVia === "connection"} onChange={() => set("restVia", "connection")} data-testid="ingest-rest-via-connection" />
                <span>http connection</span>
              </label>
              <label className="field field-check">
                <input type="radio" name="rest-via" checked={form.restVia === "url"} onChange={() => set("restVia", "url")} data-testid="ingest-rest-via-url" />
                <span>Public base URL</span>
              </label>
            </div>
            {form.restVia === "connection" ? (
              <label className="field">
                <span>Connection</span>
                <ConnectionSelect value={form.restConnection} onChange={(v) => set("restConnection", v)} connections={connections} kinds={["http"]} testId="ingest-rest-connection" />
              </label>
            ) : (
              <label className="field">
                <span>Base URL</span>
                <input value={form.baseUrl} onChange={(e) => set("baseUrl", e.target.value)} placeholder="https://api.example.com/v1" className="mono" data-testid="ingest-base-url" />
              </label>
            )}
            <div className="row-wrap">
              <label className="field">
                <span>Path</span>
                <input value={form.path} onChange={(e) => set("path", e.target.value)} placeholder="/orders" className="mono" data-testid="ingest-path" />
              </label>
              <label className="field">
                <span>Records selector (JSONPath, optional)</span>
                <input value={form.records} onChange={(e) => set("records", e.target.value)} placeholder="data.items" className="mono" data-testid="ingest-records" />
              </label>
            </div>
            <label className="field">
              <span>Query parameters (JSON object, optional)</span>
              <input value={form.queryParams} onChange={(e) => set("queryParams", e.target.value)} placeholder='{"per_page": 100}' className="mono" data-testid="ingest-query-params" />
            </label>
            <div className="row-wrap">
              <label className="field">
                <span>Paginator</span>
                <select
                  value={form.paginator}
                  onChange={(e) => setForm((f) => ({ ...f, paginator: e.target.value as PaginatorStyle, paginatorOptions: {} }))}
                  data-testid="ingest-paginator"
                >
                  {PAGINATORS.map((p) => (
                    <option key={p} value={p}>
                      {p}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span>Max pages</span>
                <input type="number" min={1} max={100000} value={form.maxPages} onChange={(e) => set("maxPages", e.target.value)} placeholder="10000" data-testid="ingest-max-pages" />
              </label>
            </div>
            {PAGINATOR_OPTIONS[form.paginator].length > 0 && (
              <div className="row-wrap" data-testid="ingest-paginator-options">
                {PAGINATOR_OPTIONS[form.paginator].map((o) => (
                  <label key={o.name} className="field">
                    <span>
                      <span className="mono">{o.name}</span>
                      {o.required ? "" : <span className="muted"> (optional)</span>}
                    </span>
                    {o.kind === "bool" ? (
                      <select value={form.paginatorOptions[o.name] ?? ""} onChange={(e) => setOpt(o.name, e.target.value)} data-testid={`ingest-paginator-${o.name}`}>
                        <option value="">default</option>
                        <option value="true">true</option>
                        <option value="false">false</option>
                      </select>
                    ) : (
                      <input
                        type={o.kind === "int" ? "number" : "text"}
                        min={o.kind === "int" ? 0 : undefined}
                        value={form.paginatorOptions[o.name] ?? ""}
                        onChange={(e) => setOpt(o.name, e.target.value)}
                        placeholder={o.placeholder}
                        className="mono"
                        data-testid={`ingest-paginator-${o.name}`}
                      />
                    )}
                  </label>
                ))}
              </div>
            )}
          </>
        )}

        <div className="row-wrap">
          <label className="field">
            <span>Target namespace</span>
            <input
              value={form.namespace}
              onChange={(e) => set("namespace", e.target.value)}
              onBlur={() => set("namespace", bronzeNamespace(form.namespace))}
              placeholder="brz_sales"
              className="mono"
              data-testid="ingest-target-namespace"
            />
          </label>
          <label className="field">
            <span>Target table</span>
            <input value={form.table} onChange={(e) => set("table", e.target.value)} placeholder="orders" className="mono" data-testid="ingest-target-table" />
          </label>
          {!follows && (
            <label className="field">
              <span>Mode</span>
              <select value={form.mode} onChange={(e) => set("mode", e.target.value as IngestMode)} data-testid="ingest-mode">
                {INGEST_MODES.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
        {!follows && form.mode === "merge" && (
          <label className="field">
            <span>Merge keys (comma-separated columns)</span>
            <input value={form.mergeKeys} onChange={(e) => set("mergeKeys", e.target.value)} placeholder="id" className="mono" data-testid="ingest-merge-keys" />
          </label>
        )}
        <small className="muted">
          Connectors only write Bronze: the namespace always starts with <span className="mono">brz_</span>
          {ns && form.table.trim() ? (
            <>
              {" "}
              — writes to{" "}
              <span className="mono" data-testid="ingest-target-preview">
                {ns}.{form.table.trim()}
              </span>
            </>
          ) : null}
          .
        </small>

        {error && (
          <div className="banner banner-err mono-wrap" role="alert" data-testid="ingest-error">
            {error}
          </div>
        )}
        {schedule.isSuccess && (
          <div className="banner banner-ok" role="status" data-testid="ingest-scheduled">
            Schedule “{schedule.data.name}” created.{" "}
            <Link to={`/schedules?schedule=${encodeURIComponent(schedule.data.id)}`}>View</Link>
          </div>
        )}

        <div className="form-actions">
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy}
            onClick={() => {
              const b = build();
              if (b) run.mutate(b);
            }}
            data-testid="ingest-run"
          >
            <Icon name="play" /> {run.isPending ? "Starting…" : "Run now"}
          </button>
        </div>
        <div className="row-wrap">
          <label className="field">
            <span>Schedule name</span>
            <input
              value={scheduleName}
              onChange={(e) => setScheduleName(e.target.value)}
              maxLength={128}
              placeholder={suggestScheduleName(form) || "nightly-orders"}
              data-testid="ingest-schedule-name"
            />
          </label>
          <label className="field">
            <span>Cron</span>
            <input value={cron} onChange={(e) => setCron(e.target.value)} placeholder="0 6 * * *" className="mono" data-testid="ingest-cron" />
          </label>
          <button
            type="button"
            className="btn"
            disabled={busy || !cron.trim() || !(scheduleName.trim() || suggestScheduleName(form))}
            onClick={() => {
              const b = build();
              if (b) schedule.mutate(b);
            }}
            data-testid="ingest-schedule"
          >
            <Icon name="clock" /> {schedule.isPending ? "Saving…" : "Save as schedule"}
          </button>
        </div>
      </form>
    </Card>
  );
}

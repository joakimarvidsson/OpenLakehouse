import type { SQLNamespace } from "@codemirror/lang-sql";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { useSearchParams } from "react-router";
import { errorMessage, saveBlob } from "../api/client";
import { api } from "../api/endpoints";
import type { ExecuteResult, SqlSchema } from "../api/types";
import { AssistantPanel } from "../components/Assistant";
import { SavedQuestion } from "../components/CheckedAnswer";
import { CodeEditor, type CodeEditorHandle } from "../components/CodeEditor";
import { Icon } from "../components/Icon";
import { ResultTable } from "../components/ResultTable";
import { canForecast, SeriesForecast } from "../components/SeriesForecast";
import { Dialog, EmptyState, ErrorState, QueryView, Spinner, StatusChip, Tabs } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { PROD, useCatalogEnv } from "../lib/environment";
import { canExport, engineLabel, engineNote } from "../lib/engines";
import { fmtDuration, fmtNumber, fmtRelative, uuid } from "../lib/format";
import { readLocal, writeLocal } from "../lib/storage";

const DRAFT_KEY = "olh.sql.draft";
const ENGINE_KEY = "olh.sql.engine";
const LIMITS = [100, 1000, 5000, 10000];

function toNamespace(schema: SqlSchema | undefined): SQLNamespace | undefined {
  if (!schema) return undefined;
  const byNs: Record<string, Record<string, string[]>> = {};
  for (const t of schema.tables) {
    (byNs[t.namespace] ??= {})[t.table] = t.columns.map((c) => c.name);
  }
  // Tables are addressed as <catalog>.<namespace>.<table>; also offer <namespace>.<table>.
  return { [schema.catalog]: byNs, ...byNs } as SQLNamespace;
}

function SchemaBrowser({ q, onInsert }: { q: ReturnType<typeof useSchemaQuery>; onInsert: (text: string) => void }) {
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [filter, setFilter] = useState("");
  return (
    <div className="schema-browser" data-testid="schema-browser">
      <input
        type="search"
        className="tree-filter"
        placeholder="Filter tables"
        aria-label="Filter tables"
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
      />
      <QueryView q={q} lines={8}>
        {(s) => {
          const f = filter.toLowerCase();
          const tables = s.tables.filter((t) => `${t.namespace}.${t.table}`.toLowerCase().includes(f));
          if (s.tables.length === 0) return <EmptyState title="No tables yet" />;
          return (
            <ul className="tree-root">
              {tables.map((t) => {
                const key = `${t.namespace}.${t.table}`;
                const fq = `${s.catalog}.${key}`;
                return (
                  <li key={key}>
                    <div className="schema-row">
                      <button
                        type="button"
                        className="tree-node"
                        aria-expanded={open.has(key)}
                        onClick={() =>
                          setOpen((o) => {
                            const n = new Set(o);
                            if (n.has(key)) n.delete(key);
                            else n.add(key);
                            return n;
                          })
                        }
                      >
                        <Icon name="chevron" size={12} className={`chev${open.has(key) ? " chev-open" : ""}`} />
                        <span className="mono">{key}</span>
                      </button>
                      <button type="button" className="btn btn-ghost btn-xs" title={`Insert ${fq}`} aria-label={`Insert ${fq}`} onClick={() => onInsert(fq)}>
                        <Icon name="plus" size={12} />
                      </button>
                    </div>
                    {open.has(key) && (
                      <ul className="tree-children">
                        {t.columns.map((c) => (
                          <li key={c.name}>
                            <button type="button" className="tree-leaf col-leaf" onClick={() => onInsert(c.name)} title="Insert column name">
                              <span className="mono">{c.name}</span>
                              <span className="col-type">{c.type}</span>
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                  </li>
                );
              })}
            </ul>
          );
        }}
      </QueryView>
    </div>
  );
}

function useSchemaQuery() {
  const { env } = useCatalogEnv();
  return useQuery({ queryKey: ["sql-schema", env], queryFn: () => api.sqlSchema(env), staleTime: 60_000 });
}

function SaveDialog({ open, onClose, getSql }: { open: boolean; onClose: () => void; getSql: () => string }) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const save = useMutation({
    mutationFn: () => api.saveQuery({ name: name.trim(), sql: getSql(), description: description.trim() || undefined }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["sql-saved"] });
      setName("");
      setDescription("");
      onClose();
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (name.trim()) save.mutate();
  };
  return (
    <Dialog
      title="Save query"
      open={open}
      onClose={onClose}
      testId="save-query-dialog"
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" form="save-form" className="btn btn-primary" disabled={!name.trim() || save.isPending} data-testid="save-query-confirm">
            {save.isPending ? "Saving…" : "Save"}
          </button>
        </>
      }
    >
      <form id="save-form" className="form" onSubmit={submit}>
        <label className="field">
          <span>Name</span>
          <input value={name} onChange={(e) => setName(e.target.value)} required data-testid="save-query-name" />
        </label>
        <label className="field">
          <span>Description</span>
          <textarea rows={2} value={description} onChange={(e) => setDescription(e.target.value)} />
        </label>
        {save.isError && (
          <div className="banner banner-err" role="alert">
            {errorMessage(save.error)}
          </div>
        )}
      </form>
    </Dialog>
  );
}

function HistoryPanel({ onLoad }: { onLoad: (sql: string) => void }) {
  const q = useQuery({
    queryKey: ["sql-history"],
    queryFn: () => api.history(50),
    refetchInterval: (query) => (query.state.data?.some((h) => h.status === "running") ? 3000 : false),
  });
  return (
    <QueryView q={q}>
      {(items) =>
        items.length === 0 ? (
          <EmptyState title="No queries yet" />
        ) : (
          <ul className="side-list" data-testid="history-list">
            {items.map((h) => (
              <li key={h.id}>
                <button type="button" className="side-item" onClick={() => onLoad(h.sql)} title="Load into editor">
                  <code className="side-sql">{h.sql}</code>
                  <span className="side-meta">
                    <StatusChip status={h.status} />
                    <span className="muted">
                      {h.engine} · {fmtDuration(h.elapsed_ms)} · {h.row_count != null ? `${fmtNumber(h.row_count)} rows · ` : ""}
                      {fmtRelative(h.started_at)}
                    </span>
                  </span>
                  {h.error && <span className="err small side-err">{h.error}</span>}
                </button>
              </li>
            ))}
          </ul>
        )
      }
    </QueryView>
  );
}

function SavedPanel({ onLoad }: { onLoad: (sql: string) => void }) {
  const qc = useQueryClient();
  const canCheck = hasRole(useUser(), "engineer");
  const q = useQuery({ queryKey: ["sql-saved"], queryFn: api.saved });
  // A checked query can break when a table changes (ADR-0113).
  const some = canCheck && !!q.data?.some((s) => s.question);
  const broken = useQuery({ queryKey: ["sql-saved", "broken"], queryFn: api.brokenSaved, enabled: some, staleTime: 60_000 });
  const del = useMutation({
    mutationFn: (id: string | number) => api.deleteSaved(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["sql-saved"] }),
  });
  return (
    <QueryView q={q}>
      {(items) => (
        <>
          {del.isError && (
            <div className="banner banner-err" role="alert">
              {errorMessage(del.error)}
            </div>
          )}
          {items.length === 0 ? (
            <EmptyState title="No saved queries">Use Save to keep a query.</EmptyState>
          ) : (
            <ul className="side-list" data-testid="saved-list">
              {items.map((s) => (
                <li key={s.id}>
                  <div className="saved-row">
                    <button type="button" className="side-item" onClick={() => onLoad(s.sql)} title="Load into editor" data-testid="saved-load">
                      <strong>{s.name}</strong>
                      {s.description && <span className="muted small">{s.description}</span>}
                      <code className="side-sql">{s.sql}</code>
                      <span className="muted small">
                        {s.created_by ?? "?"} · {fmtRelative(s.created_at)}
                      </span>
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost btn-xs"
                      aria-label={`Delete saved query ${s.name}`}
                      title="Delete"
                      disabled={del.isPending}
                      onClick={() => {
                        if (window.confirm(`Delete saved query “${s.name}”?`)) del.mutate(s.id);
                      }}
                      data-testid="saved-delete"
                    >
                      <Icon name="trash" size={14} />
                    </button>
                  </div>
                  <SavedQuestion s={s} canCheck={canCheck} problem={broken.data?.find((b) => b.id === s.id)?.error} />
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </QueryView>
  );
}

interface Running {
  id: string;
  controller: AbortController;
  startedAt: number;
}

export default function SqlEditorPage() {
  const user = useUser();
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const editor = useRef<CodeEditorHandle>(null);
  const schemaQ = useSchemaQuery();
  const { env } = useCatalogEnv();
  const engines = useQuery({ queryKey: ["sql-engines"], queryFn: api.engines, staleTime: 60_000 });
  const [engine, setEngine] = useState(() => readLocal(ENGINE_KEY) ?? "duckdb");
  const [limit, setLimit] = useState(1000);
  const [running, setRunning] = useState<Running | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const [result, setResult] = useState<ExecuteResult | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [cancelNote, setCancelNote] = useState<string | null>(null);
  const [side, setSide] = useState("history");
  const [saving, setSaving] = useState(false);
  const [exporting, setExporting] = useState<null | "csv" | "parquet">(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const runningRef = useRef<Running | null>(null);
  runningRef.current = running;

  const canRun = hasRole(user, "analyst");
  const nsSchema = useMemo(() => toNamespace(schemaQ.data), [schemaQ.data]);

  const [initialSql] = useState(() => params.get("sql") ?? readLocal(DRAFT_KEY) ?? "");
  const historyId = params.get("history");

  // ?sql= and ?history= are one-shot: load, then clean the URL.
  useEffect(() => {
    if (params.get("sql")) {
      setParams((p) => {
        const n = new URLSearchParams(p);
        n.delete("sql");
        return n;
      }, { replace: true });
    }
  }, [params, setParams]);

  useEffect(() => {
    if (!historyId) return;
    let alive = true;
    void qc.fetchQuery({ queryKey: ["sql-history"], queryFn: () => api.history(50) }).then((items) => {
      const h = items.find((x) => x.id === historyId);
      if (alive && h) editor.current?.setText(h.sql);
    }).catch(() => {});
    setParams((p) => {
      const n = new URLSearchParams(p);
      n.delete("history");
      return n;
    }, { replace: true });
    return () => {
      alive = false;
    };
  }, [historyId, qc, setParams]);

  // Fall back to the first available engine if the stored one is unavailable.
  useEffect(() => {
    if (!engines.data) return;
    const current = engines.data.find((e) => e.name === engine);
    if (!current?.available) {
      const first = engines.data.find((e) => e.available);
      if (first) setEngine(first.name);
    }
  }, [engines.data, engine]);

  useEffect(() => {
    if (!running) return;
    const t = setInterval(() => setElapsed(Date.now() - running.startedAt), 100);
    return () => clearInterval(t);
  }, [running]);

  // Cancel an in-flight query when leaving the page.
  useEffect(
    () => () => {
      const r = runningRef.current;
      if (r) {
        void api.cancel(r.id).catch(() => {});
        r.controller.abort();
      }
    },
    [],
  );

  const run = useCallback(async () => {
    if (runningRef.current || !canRun) return;
    const sqlText = editor.current?.getRunnableText().trim() ?? "";
    if (!sqlText) return;
    const r: Running = { id: uuid(), controller: new AbortController(), startedAt: Date.now() };
    setRunning(r);
    runningRef.current = r;
    setElapsed(0);
    setError(null);
    setCancelNote(null);
    setResult(null);
    try {
      const res = await api.execute({ sql: sqlText, engine, limit, query_id: r.id, environment: env }, r.controller.signal);
      setResult(res);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") setCancelNote("Query cancelled.");
      else setError(err);
    } finally {
      setRunning(null);
      runningRef.current = null;
      void qc.invalidateQueries({ queryKey: ["sql-history"] });
      void qc.invalidateQueries({ queryKey: ["overview"] });
      if (/^\s*(create|drop|alter)\b/i.test(sqlText)) void qc.invalidateQueries({ queryKey: ["sql-schema"] });
    }
  }, [canRun, engine, env, limit, qc]);

  const cancel = async () => {
    const r = runningRef.current;
    if (!r) return;
    try {
      const res = await api.cancel(r.id);
      if (!res.cancelled) setCancelNote("The server reported the query had already finished.");
    } catch (err) {
      setCancelNote(`Cancel request failed: ${errorMessage(err)}`);
    }
    // Stop waiting either way; the server keeps the history record.
    r.controller.abort();
  };

  const doExport = async (format: "csv" | "parquet") => {
    const sqlText = editor.current?.getRunnableText().trim();
    if (!sqlText) return;
    setExporting(format);
    setExportError(null);
    try {
      const { blob, filename } = await api.exportQuery(sqlText, format, env);
      saveBlob(blob, filename);
    } catch (err) {
      setExportError(errorMessage(err));
    } finally {
      setExporting(null);
    }
  };

  const load = (text: string) => editor.current?.setText(text);

  return (
    <div className="sql-layout">
      <aside className="sql-schema">
        <div className="split-side-head">
          <strong>Schema</strong>
          <button
            type="button"
            className="btn btn-ghost btn-icon btn-sm"
            aria-label="Refresh schema"
            title="Refresh schema"
            onClick={() => void schemaQ.refetch()}
          >
            <Icon name="refresh" />
          </button>
        </div>
        <SchemaBrowser q={schemaQ} onInsert={(t) => editor.current?.insert(t)} />
      </aside>

      <section className="sql-main">
        <div className="toolbar sql-toolbar">
          {running ? (
            <button type="button" className="btn btn-danger" onClick={() => void cancel()} data-testid="sql-cancel">
              <Icon name="stop" /> Cancel
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => void run()}
              disabled={!canRun}
              data-testid="sql-run"
              title={canRun ? "Run (Ctrl/Cmd+Enter)" : "Running SQL requires the analyst role"}
            >
              <Icon name="play" /> Run
            </button>
          )}
          <span className="kbd-hint muted" aria-hidden="true">
            Ctrl/⌘ + Enter
          </span>
          <label className="inline-field">
            <span>Engine</span>
            <select value={engine} onChange={(e) => {
              setEngine(e.target.value);
              writeLocal(ENGINE_KEY, e.target.value);
            }} data-testid="sql-engine" disabled={!!running}>
              {engines.data ? (
                engines.data.map((e) => (
                  <option key={e.name} value={e.name} disabled={!e.available} title={e.error ?? e.description ?? undefined}>
                    {engineLabel(e)}
                  </option>
                ))
              ) : (
                <option value={engine}>{engines.isError ? `${engine} (engine list unavailable)` : engine}</option>
              )}
            </select>
          </label>
          {env !== PROD && (
            <span
              className="env-chip"
              data-testid="sql-env"
              title={engine === "duckdb" ? `Queries run against the ${env} catalog` : `Only DuckDB serves the ${env} catalog`}
            >
              {env}
            </span>
          )}
          <label className="inline-field">
            <span>Limit</span>
            <select value={limit} onChange={(e) => setLimit(Number(e.target.value))} data-testid="sql-limit" disabled={!!running}>
              {LIMITS.map((l) => (
                <option key={l} value={l}>
                  {l.toLocaleString()}
                </option>
              ))}
            </select>
          </label>
          <span className="toolbar-spacer" />
          <button type="button" className="btn" onClick={() => setSaving(true)} data-testid="sql-save" disabled={!canRun}>
            <Icon name="save" /> Save
          </button>
          <button type="button" className="btn" onClick={() => void doExport("csv")} disabled={!canRun || !!exporting || !canExport(engine)} title={canExport(engine) ? undefined : "Export runs on DuckDB; switch the engine to export"} data-testid="sql-export-csv">
            <Icon name="download" /> {exporting === "csv" ? "Exporting…" : "CSV"}
          </button>
          <button type="button" className="btn" onClick={() => void doExport("parquet")} disabled={!canRun || !!exporting || !canExport(engine)} title={canExport(engine) ? undefined : "Export runs on DuckDB; switch the engine to export"} data-testid="sql-export-parquet">
            <Icon name="download" /> {exporting === "parquet" ? "Exporting…" : "Parquet"}
          </button>
        </div>
        {canRun && engines.data && (
          <div className="muted small sql-engine-note" data-testid="sql-engine-note">
            {engineNote(engines.data.find((e) => e.name === engine), hasRole(user, "engineer"))}
          </div>
        )}
        {!canRun && (
          <div className="banner banner-warn" role="status">
            Your role ({user.role}) cannot run SQL. The analyst role or higher is required.
          </div>
        )}
        <div className="sql-editor-wrap">
          <CodeEditor
            ref={editor}
            initialValue={initialSql}
            schema={nsSchema}
            onRun={() => void run()}
            onChange={(v) => writeLocal(DRAFT_KEY, v)}
            placeholder={`-- Write SQL. Tables: ${schemaQ.data?.catalog ?? "lakehouse"}.<namespace>.<table>\n-- Time travel: ... ${engine === "trino" ? "FOR VERSION AS OF <snapshot_id>" : "AT (VERSION => <snapshot_id>)"}`}
          />
        </div>
        <div className="sql-results" aria-live="polite">
          <div className="stats" data-testid="sql-stats">
            {running && (
              <span className="stat">
                <Spinner label="Running query" /> Running… {fmtDuration(elapsed)}
              </span>
            )}
            {result && !running && (
              <>
                <span className="stat">
                  <span className="muted">Elapsed</span> <strong data-testid="sql-elapsed">{fmtDuration(result.elapsed_ms)}</strong>
                </span>
                <span className="stat">
                  <span className="muted">Rows</span> <strong data-testid="sql-row-count">{fmtNumber(result.row_count)}</strong>
                </span>
                <span className="stat">
                  <span className="muted">Engine</span> <strong data-testid="sql-result-engine">{result.engine}</strong>
                </span>
                <span className="stat">
                  <span className="muted">Statement</span> <strong>{result.statement_type}</strong>
                </span>
                {result.truncated && (
                  <span className="chip chip-warn" data-testid="sql-truncated">
                    truncated at {fmtNumber(result.rows.length)} rows
                  </span>
                )}
                <span className="muted mono small">{result.query_id}</span>
              </>
            )}
          </div>
          {cancelNote && (
            <div className="banner banner-info" role="status" data-testid="sql-cancelled">
              {cancelNote}
            </div>
          )}
          {exportError && (
            <div className="banner banner-err" role="alert">
              Export failed: {exportError}
            </div>
          )}
          {error != null && <ErrorState error={error} title="Query failed" />}
          {result && !running && canForecast(result.columns, result.rows) && <SeriesForecast key={result.query_id} columns={result.columns} rows={result.rows} />}
          {result && <ResultTable columns={result.columns} rows={result.rows} />}
          {!result && !error && !running && !cancelNote && <EmptyState title="Run a query to see results" />}
        </div>
      </section>

      <aside className="sql-side">
        <Tabs
          tabs={[
            { id: "history", label: "History" },
            { id: "saved", label: "Saved" },
            { id: "ask", label: "Ask" },
          ]}
          active={side}
          onChange={setSide}
          testIdPrefix="sql-side"
        />
        <div className="sql-side-body">
          {side === "history" && <HistoryPanel onLoad={load} />}
          {side === "saved" && <SavedPanel onLoad={load} />}
          {side === "ask" && (
            <AssistantPanel engine={engine} canUse={canRun} getSql={() => editor.current?.getText() ?? ""} onUse={load} />
          )}
        </div>
      </aside>
      <SaveDialog open={saving} onClose={() => setSaving(false)} getSql={() => editor.current?.getText() ?? ""} />
    </div>
  );
}

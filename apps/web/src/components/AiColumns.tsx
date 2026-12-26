import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { TableDetail } from "../api/types";
import { useCatalogEnv } from "../lib/environment";
import { Dialog } from "./ui";

const TASKS = {
  classify: { label: "Label each row", options: "Labels to choose from", example: "positive, negative, neutral", instruction: "More about the labels (optional)" },
  extract: { label: "Find values in the text", options: "Values to find", example: "product, city, order_number", instruction: "What each value is, such as: product is the kind of item, like pen or paper" },
  write: { label: "Write a short text", options: "", example: "", instruction: "What to write, such as: Summarize the review in one sentence" },
  embed: { label: "Make the rows searchable by meaning", options: "", example: "", instruction: "" },
} as const;
type Task = keyof typeof TASKS;
const KEY_TYPES = ["string", "int", "long", "date", "uuid"];

const show = (v: unknown) => (v === null || v === undefined || v === "" ? "—" : String(v));

/** Have the local model read the text in a table and write what it finds to a new one (ADR-0098). */
export function AiColumnsDialog({ t, open, onClose }: { t: TableDetail; open: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { env } = useCatalogEnv();
  const keys = t.schema.filter((c) => KEY_TYPES.includes(c.type));
  const [key, setKey] = useState((keys.find((c) => /(^|_)id$/i.test(c.name)) ?? keys[0])?.name ?? "");
  // Passages of a document are in "text" (ADR-0100), and what a load adds starts with "_".
  const [columns, setColumns] = useState<string[]>(t.schema.some((c) => c.name === "text") ? ["text"] : []);
  const [task, setTask] = useState<Task>("classify");
  const [options, setOptions] = useState("");
  const [instruction, setInstruction] = useState("");
  const [output, setOutput] = useState(`${t.namespace}.${t.name}_ai`);
  const [maxRows, setMaxRows] = useState<string | null>(null);
  const [follow, setFollow] = useState(false);

  const usual = task === "embed" ? "5000" : "100"; // a vector takes a fraction of a second, an answer about ten

  const source = `${t.namespace}.${t.name}`;
  const params = {
    source,
    key,
    columns: columns.join(", "),
    task,
    options: TASKS[task].options ? options : "",
    instruction: TASKS[task].instruction ? instruction : "",
    output: task === "embed" ? "" : output.trim(),
    max_rows: Number(maxRows ?? usual),
  };
  const preview = useMutation({ mutationFn: () => api.previewAiColumns(params, env) });
  const start = useMutation({
    mutationFn: async () => {
      if (follow) await api.createSchedule({ name: `AI columns ${params.output || `${source}_search`}`, pipeline: "ai_columns", watch_tables: [source], params, environment: env });
      return api.startRun("ai_columns", params, { environment: env });
    },
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: ["runs"] });
      void qc.invalidateQueries({ queryKey: ["schedules"] });
      navigate(`/pipelines/runs/${encodeURIComponent(r.id)}`);
    },
  });
  const ready = key && columns.length > 0 && (task === "embed" || (task === "write" ? instruction.trim() : options.trim()));
  const error = preview.isError ? preview.error : start.isError ? start.error : null;
  const what = TASKS[task];
  // What was tried is only shown while it still is what would run.
  const change = <T,>(set: (v: T) => void) => (v: T) => {
    preview.reset();
    set(v);
  };

  return (
    <Dialog
      title={`AI columns from ${source}`}
      open={open}
      onClose={onClose}
      testId="ai-columns"
      footer={
        <>
          <button type="button" className="btn" disabled={!ready || preview.isPending || task === "embed"} onClick={() => preview.mutate()} data-testid="ai-columns-preview">
            {preview.isPending ? "Reading 3 rows…" : "Try on 3 rows"}
          </button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={!ready || (task !== "embed" && !output.trim()) || start.isPending}
            onClick={() => start.mutate()}
            data-testid="ai-columns-run"
          >
            {start.isPending ? "Starting…" : "Run"}
          </button>
        </>
      }
    >
      <div className="form stack">
        <p className="muted small">The local model reads each row and writes what it finds to a new table. The table here does not change.</p>
        <label className="field">
          <span>What should it do?</span>
          <select value={task} onChange={(e) => change(setTask)(e.target.value as Task)} data-testid="ai-columns-task">
            {Object.entries(TASKS).map(([id, x]) => (
              <option key={id} value={id}>
                {x.label}
              </option>
            ))}
          </select>
        </label>
        <fieldset className="field" data-testid="ai-columns-columns">
          <legend>Columns to read</legend>
          {t.schema.filter((c) => !c.name.startsWith("_")).map((c) => (
            <label key={c.name} className="check">
              <input
                type="checkbox"
                checked={columns.includes(c.name)}
                onChange={(e) => change(setColumns)(e.target.checked ? [...columns, c.name] : columns.filter((x) => x !== c.name))}
              />{" "}
              {c.name}
            </label>
          ))}
        </fieldset>
        {what.options && (
          <label className="field">
            <span>{what.options}</span>
            <input value={options} placeholder={what.example} onChange={(e) => change(setOptions)(e.target.value)} data-testid="ai-columns-options" />
          </label>
        )}
        {what.instruction && (
          <label className="field">
            <span>{what.instruction}</span>
            <textarea rows={2} value={instruction} maxLength={2000} onChange={(e) => change(setInstruction)(e.target.value)} data-testid="ai-columns-instruction" />
          </label>
        )}
        {task === "embed" && (
          <p className="muted small">
            After the run, search on the Preview tab, or ask the assistant what the texts say. The vectors go to <code>{source}_search</code>.
          </p>
        )}
        <div className="row-wrap">
          <label className="field">
            <span>Column that identifies a row</span>
            <select value={key} onChange={(e) => change(setKey)(e.target.value)} data-testid="ai-columns-key">
              {keys.length === 0 && <option value="">No column can be a key</option>}
              {keys.map((c) => (
                <option key={c.name}>{c.name}</option>
              ))}
            </select>
          </label>
          {task !== "embed" && (
            <label className="field">
              <span>New table</span>
              <input className="mono" value={output} onChange={(e) => setOutput(e.target.value)} data-testid="ai-columns-output" />
            </label>
          )}
          <label className="field">
            <span>Rows per run at most</span>
            <input type="number" min={1} max={10000} value={maxRows ?? usual} onChange={(e) => setMaxRows(e.target.value)} data-testid="ai-columns-max" />
          </label>
        </div>
        <label className="check">
          <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} data-testid="ai-columns-follow" /> Also run when this table changes. Only new and
          changed rows are read.
        </label>
        {error && (
          <div className="err small" role="alert">
            {errorMessage(error)}
          </div>
        )}
        {preview.data && (
          <div className="table-wrap" data-testid="ai-columns-result">
            <table className="list small">
              <thead>
                <tr>
                  <th>{key}</th>
                  {columns.map((c) => (
                    <th key={c}>{c}</th>
                  ))}
                  {preview.data.fields.map((f) => (
                    <th key={f}>{f}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {preview.data.rows.map((r, i) => (
                  <tr key={i}>
                    <td>{show(r.key)}</td>
                    {columns.map((c) => (
                      <td key={c}>{show(r.input[c]).slice(0, 200)}</td>
                    ))}
                    {preview.data.fields.map((f) => (
                      <td key={f}>{r.output.ai_error ? <span className="err small">{r.output.ai_error}</span> : <strong>{show(r.output[f])}</strong>}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
            {preview.data.rows.length === 0 && <p className="muted small">This table has no rows.</p>}
          </div>
        )}
      </div>
    </Dialog>
  );
}

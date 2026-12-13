import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { Project, Run, SqlModel, SqlModelPreview } from "../api/types";
import { Icon } from "../components/Icon";
import { ResultTable } from "../components/ResultTable";
import { Card, EmptyState, PageHeader, QueryView } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { fmtRelative } from "../lib/format";
import { useProject } from "../lib/project";
import { MODEL_NAME, MODEL_TEMPLATE, modelRefs, parseTests, TESTS_TEMPLATE, testLabel } from "../lib/transforms";

const ENGINEER_NOTE = "Creating, editing and building models requires the engineer role; analysts can preview them.";

interface Draft {
  name: string;
  namespace: string;
  description: string;
  sql: string;
  tests: string;
}

const blank = (): Draft => ({ name: "", namespace: "", description: "", sql: MODEL_TEMPLATE, tests: TESTS_TEMPLATE });
const fromModel = (m: SqlModel): Draft => ({
  name: m.name,
  namespace: m.namespace,
  description: m.description,
  sql: m.sql,
  tests: m.tests.length ? JSON.stringify(m.tests, null, 2) : "",
});

export function ModelEditor({
  project,
  model,
  canEdit,
  canPreview,
  onSaved,
  onBuilt,
}: {
  project: string;
  model: SqlModel | null;
  canEdit: boolean;
  canPreview: boolean;
  onSaved?: (m: SqlModel | null) => void;
  onBuilt?: (r: Run) => void;
}) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState<Draft>(model ? fromModel(model) : blank());
  const [formError, setFormError] = useState<string | null>(null);
  const [preview, setPreview] = useState<SqlModelPreview | null>(null);
  useEffect(() => {
    setDraft(model ? fromModel(model) : blank());
    setPreview(null);
    setFormError(null);
  }, [model?.id, model?.updated_at]); // eslint-disable-line react-hooks/exhaustive-deps

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ["sql-models", project] });
    void qc.invalidateQueries({ queryKey: ["sql-model-graph", project] });
  };
  const save = useMutation({
    mutationFn: async () => {
      const parsed = parseTests(draft.tests);
      if ("error" in parsed) throw new Error(parsed.error);
      const body = { sql: draft.sql, description: draft.description, tests: parsed.tests };
      if (model) return api.updateSqlModel(project, model.name, { ...body, namespace: draft.namespace || undefined });
      return api.createSqlModel(project, { ...body, name: draft.name.trim(), namespace: draft.namespace.trim() || undefined });
    },
    onSuccess: (m) => {
      invalidate();
      onSaved?.(m);
    },
  });
  const remove = useMutation({
    mutationFn: () => api.deleteSqlModel(project, model!.name),
    onSuccess: () => {
      invalidate();
      onSaved?.(null);
    },
  });
  const runPreview = useMutation({ mutationFn: () => api.previewSqlModel(project, model!.name), onSuccess: setPreview });
  const build = useMutation({
    mutationFn: () => api.buildSqlModels(project, { select: model!.name }),
    onSuccess: (r) => onBuilt?.(r),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    setFormError(null);
    if (!model && !MODEL_NAME.test(draft.name.trim())) {
      setFormError("Use 1-63 lower-case letters, digits or _, starting with a letter.");
      return;
    }
    const parsed = parseTests(draft.tests);
    if ("error" in parsed) {
      setFormError(parsed.error);
      return;
    }
    save.mutate();
  };
  const err = formError ?? [save, remove, runPreview, build].map((m) => (m.isError ? errorMessage(m.error) : null)).find(Boolean);
  const busy = save.isPending || remove.isPending || build.isPending;
  const set = (k: keyof Draft) => (e: { target: { value: string } }) => setDraft({ ...draft, [k]: e.target.value });
  const refs = modelRefs(draft.sql);
  return (
    <form className="form stack" onSubmit={submit} data-testid="model-form">
      <div className="row-wrap">
        <label className="field">
          <span>Name</span>
          <input value={draft.name} onChange={set("name")} disabled={Boolean(model) || !canEdit} maxLength={63} required className="mono" placeholder="symbol_summary" data-testid="model-name" />
        </label>
        <label className="field">
          <span>Namespace</span>
          <input value={draft.namespace} onChange={set("namespace")} disabled={!canEdit} maxLength={63} className="mono" placeholder="default: mdl_<project>" data-testid="model-namespace" />
        </label>
        <label className="field field-grow">
          <span>Description</span>
          <input value={draft.description} onChange={set("description")} disabled={!canEdit} maxLength={4000} data-testid="model-description" />
        </label>
      </div>
      <label className="field">
        <span>SQL (one SELECT; reference models with {"{{ ref('name') }}"})</span>
        <textarea value={draft.sql} onChange={set("sql")} readOnly={!canEdit} rows={12} spellCheck={false} className="mono" data-testid="model-sql" />
      </label>
      {refs.length > 0 && <p className="muted small" data-testid="model-refs">Depends on: {refs.join(", ")}</p>}
      <label className="field">
        <span>Data tests (JSON: not_null, unique, accepted_values, min_rows, expression; add "warn_only": true to warn)</span>
        <textarea value={draft.tests} onChange={set("tests")} readOnly={!canEdit} rows={5} spellCheck={false} className="mono" data-testid="model-tests" />
      </label>
      {err && (
        <div className="err small mono-wrap" role="alert" data-testid="model-error">
          {err}
        </div>
      )}
      <div className="form-actions row-wrap">
        {canEdit && (
          <button type="submit" className="btn btn-primary" disabled={busy} data-testid="model-save">
            <Icon name="save" /> {save.isPending ? "Saving…" : model ? "Save" : "Create model"}
          </button>
        )}
        {model && canPreview && (
          <button type="button" className="btn" disabled={runPreview.isPending} onClick={() => runPreview.mutate()} data-testid="model-preview" title="Run the saved SELECT as you (nothing is written)">
            <Icon name="table" /> {runPreview.isPending ? "Running…" : "Preview"}
          </button>
        )}
        {model && canEdit && (
          <button type="button" className="btn" disabled={busy} onClick={() => build.mutate()} data-testid="model-build" title="Build this model and its upstream models">
            <Icon name="play" /> {build.isPending ? "Starting…" : "Build with upstream"}
          </button>
        )}
        {model && canEdit && (
          <button
            type="button"
            className="btn btn-danger"
            disabled={busy}
            aria-label={`Delete model ${model.name}`}
            onClick={() => {
              if (window.confirm(`Delete model “${model.name}”? Its table ${model.table} is kept.`)) remove.mutate();
            }}
            data-testid="model-delete"
          >
            <Icon name="trash" />
          </button>
        )}
      </div>
      {preview && (
        <div className="stack" data-testid="model-preview-result">
          <p className="muted small">
            {preview.row_count} row(s){preview.truncated ? " (truncated)" : ""} in {preview.elapsed_ms} ms
          </p>
          <ResultTable columns={preview.columns} rows={preview.rows} testId="model-preview-table" />
        </div>
      )}
    </form>
  );
}

export default function TransformsPage() {
  const user = useUser();
  const canEdit = hasRole(user, "engineer");
  const canPreview = hasRole(user, "analyst");
  const { projectId } = useProject();
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const [project, setProject] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [lastRun, setLastRun] = useState<Run | null>(null);

  useEffect(() => {
    const list: Project[] = projects.data ?? [];
    if (!list.length) return;
    const fromBar = list.find((p) => String(p.id) === projectId);
    if (fromBar) setProject(fromBar.name);
    else if (!project || !list.some((p) => p.name === project)) setProject(list[0]!.name);
  }, [projects.data, projectId]); // eslint-disable-line react-hooks/exhaustive-deps

  const models = useQuery({ queryKey: ["sql-models", project], queryFn: () => api.sqlModels(project), enabled: Boolean(project) });
  const graph = useQuery({ queryKey: ["sql-model-graph", project], queryFn: () => api.sqlModelGraph(project), enabled: Boolean(project) });
  const buildAll = useMutation({ mutationFn: () => api.buildSqlModels(project), onSuccess: setLastRun });
  const order = graph.data?.order ?? [];
  const byName = new Map((models.data ?? []).map((m) => [m.name, m]));
  const current = selected ? (byName.get(selected) ?? null) : null;

  return (
    <div className="page">
      <PageHeader
        title="Transforms"
        subtitle="SQL models per project: SELECT statements with {{ ref() }} dependencies, tested and materialized as Iceberg tables in dependency order."
        actions={
          <span className="row-wrap">
            <label className="field field-inline">
              <span className="sr-only">Project</span>
              <select
                value={project}
                onChange={(e) => {
                  setProject(e.target.value);
                  setSelected(null);
                }}
                disabled={!projects.isSuccess}
                data-testid="transforms-project"
              >
                {(projects.data ?? []).map((p) => (
                  <option key={p.id} value={p.name}>
                    {p.name}
                  </option>
                ))}
              </select>
            </label>
            {canEdit && (
              <button type="button" className="btn btn-primary" disabled={!order.length || buildAll.isPending} onClick={() => buildAll.mutate()} data-testid="transforms-build-all">
                <Icon name="play" /> {buildAll.isPending ? "Starting…" : "Build all"}
              </button>
            )}
          </span>
        }
      />
      {!canEdit && <p className="muted small">{ENGINEER_NOTE}</p>}
      {buildAll.isError && (
        <div className="err small" role="alert">
          {errorMessage(buildAll.error)}
        </div>
      )}
      {lastRun && (
        <p className="small" data-testid="transforms-run">
          Build started: <Link to={`/pipelines/runs/${lastRun.id}`}>run {lastRun.id.slice(0, 8)}</Link> ({lastRun.status})
        </p>
      )}
      <Card title={project ? `Models in ${project} (build order)` : "Models"}>
        {projects.isSuccess && projects.data.length === 0 ? (
          <EmptyState title="No projects yet">Create a project in the Workspace first; models belong to a project.</EmptyState>
        ) : !project ? (
          <EmptyState title="Choose a project" />
        ) : (
          <QueryView q={models}>
            {(list) =>
              list.length === 0 ? (
                <EmptyState title="No models yet">{canEdit ? "Create the first model below." : ENGINEER_NOTE}</EmptyState>
              ) : (
                <div className="table-scroll">
                  <table className="list" data-testid="models-table">
                    <thead>
                      <tr>
                        <th scope="col">#</th>
                        <th scope="col">Model</th>
                        <th scope="col">Table</th>
                        <th scope="col">Depends on</th>
                        <th scope="col">Tests</th>
                        <th scope="col">Updated</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(order.length ? order : list.map((m) => m.name)).map((name, i) => {
                        const m = byName.get(name);
                        if (!m) return null;
                        return (
                          <tr key={m.id} data-testid="model-row" data-model-name={m.name} className={selected === m.name ? "selected" : undefined}>
                            <td className="small muted">{i + 1}</td>
                            <td>
                              <button type="button" className="btn btn-sm btn-ghost mono" onClick={() => setSelected(m.name)} data-testid="model-select">
                                {m.name}
                              </button>
                              {m.description && <div className="muted small">{m.description}</div>}
                            </td>
                            <td className="mono small">
                              <Link to={`/data/${m.namespace}/${m.name}`}>{m.table}</Link>
                            </td>
                            <td className="mono small">{m.depends_on.join(", ") || "—"}</td>
                            <td className="small">{m.tests.map(testLabel).join("; ") || "—"}</td>
                            <td className="small">{fmtRelative(m.updated_at ?? m.created_at)}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )
            }
          </QueryView>
        )}
      </Card>
      {project && (current || canEdit) && (
        <Card
          title={current ? `Model ${current.name}` : "New model"}
          actions={
            current && canEdit ? (
              <button type="button" className="btn btn-sm" onClick={() => setSelected(null)} data-testid="model-new">
                <Icon name="plus" /> New model
              </button>
            ) : undefined
          }
        >
          <ModelEditor
            project={project}
            model={current}
            canEdit={canEdit}
            canPreview={canPreview}
            onSaved={(m) => setSelected(m ? m.name : null)}
            onBuilt={setLastRun}
          />
        </Card>
      )}
    </div>
  );
}

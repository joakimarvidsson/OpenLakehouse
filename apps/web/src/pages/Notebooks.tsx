import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { NotebookFile, NotebookRunResult, NotebookSession, Project } from "../api/types";
import { Deleted, History } from "../components/History";
import { Icon } from "../components/Icon";
import { Card, EmptyState, PageHeader, QueryView } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { fmtRelative } from "../lib/format";
import { fmtBytes, NOTEBOOK_NAME, notebookUrl, runValues } from "../lib/notebooks";
import { useProject } from "../lib/project";

const EDITOR_NOTE = "Creating, editing and opening notebooks in the editor requires the engineer role; you can run them.";

function RunResult({ r }: { r: NotebookRunResult }) {
  const values = runValues(r.values);
  return (
    <div className="stack" data-testid="notebook-run-result" data-ok={r.ok ? "true" : "false"}>
      <div className="row-wrap small">
        <span className={`chip chip-${r.ok ? "ok" : "err"}`}>{r.ok ? "succeeded" : "failed"}</span>
        <span className="muted">
          {r.project}/{r.name} as <strong>{r.user}</strong> in {r.elapsed_ms} ms
        </span>
      </div>
      {r.error && (
        <pre className="err small mono-wrap" role="alert" data-testid="notebook-run-error">
          {r.error}
        </pre>
      )}
      {values.length > 0 && (
        <table className="list small" data-testid="notebook-run-values">
          <thead>
            <tr>
              <th scope="col">Variable</th>
              <th scope="col">Value</th>
            </tr>
          </thead>
          <tbody>
            {values.map(([k, v]) => (
              <tr key={k} data-var={k}>
                <td className="mono">{k}</td>
                <td className="mono-wrap">{v}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {r.outputs.length > 0 && (
        <p className="muted small">
          Outputs: {r.outputs.map((o) => o.kind ?? o.mimetype ?? o.type).join(", ")} — open the notebook to see them rendered.
        </p>
      )}
    </div>
  );
}

const refresh = (qc: QueryClient, project: string) => {
  for (const key of ["notebooks", "notebook", "notebook-versions", "deleted-notebooks"]) void qc.invalidateQueries({ queryKey: [key, project] });
};

/** What a notebook was before each change, with a way back (ADR-0088). */
export function NotebookHistory({ project, name }: { project: string; name: string }) {
  const qc = useQueryClient();
  const now = useQuery({ queryKey: ["notebook", project, name], queryFn: () => api.notebook(project, name) });
  return (
    <History
      queryKey={["notebook-versions", project, name]}
      load={() => api.notebookVersions(project, name)}
      restore={(v) => api.restoreNotebook(project, name, v)}
      onRestored={() => refresh(qc, project)}
      code={now.data?.source}
      note={`Earlier versions of ${name}. Everything done in one editor session is one change. Close the notebook in the editor before you go back: an open editor can save over it. You can undo going back here too.`}
    />
  );
}

function NotebookRow({
  nb,
  project,
  canEdit,
  onRun,
  onHistory,
}: {
  nb: NotebookFile;
  project: string;
  canEdit: boolean;
  onRun: (r: NotebookRunResult | null, err: string | null) => void;
  onHistory: () => void;
}) {
  const qc = useQueryClient();
  const [session, setSession] = useState<NotebookSession | null>(null);
  const open = useMutation({
    mutationFn: () => api.openNotebook(project, nb.name),
    onSuccess: (s) => {
      setSession(s);
      window.open(notebookUrl(s, window.location), "_blank", "noopener");
    },
  });
  const run = useMutation({
    mutationFn: () => api.runNotebook(project, nb.name),
    onMutate: () => onRun(null, null),
    onSuccess: (r) => onRun(r, null),
    onError: (e) => onRun(null, errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: () => api.deleteNotebook(project, nb.name),
    onSuccess: () => refresh(qc, project),
  });
  const err = open.error ?? remove.error;
  const busy = open.isPending || run.isPending || remove.isPending;
  return (
    <tr data-testid="notebook-row" data-notebook-name={nb.name}>
      <td>
        <strong className="mono">{nb.name}</strong>
        <div className="muted small mono">{nb.file}</div>
        {session && (
          <div className="small">
            <a href={notebookUrl(session, window.location)} target="_blank" rel="noopener noreferrer" data-testid="notebook-open-link">
              Open in a new tab <Icon name="external" size={12} />
            </a>
          </div>
        )}
        {err && (
          <div className="err small mono-wrap" role="alert" data-testid="notebook-row-error">
            {errorMessage(err)}
          </div>
        )}
      </td>
      <td className="small">{fmtBytes(nb.size)}</td>
      <td className="small" title={new Date(nb.modified * 1000).toISOString()}>
        {fmtRelative(new Date(nb.modified * 1000).toISOString())}
      </td>
      <td className="actions">
        <span className="row-wrap">
          {canEdit && (
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={busy}
              onClick={() => open.mutate()}
              data-testid="notebook-open"
              title="Open in the marimo editor (new tab, runs as you)"
            >
              <Icon name="external" /> {open.isPending ? "Opening…" : "Open"}
            </button>
          )}
          <button
            type="button"
            className="btn btn-sm"
            disabled={busy}
            onClick={() => run.mutate()}
            data-testid="notebook-run"
            title="Run the saved notebook headlessly as you"
          >
            <Icon name="play" /> {run.isPending ? "Running…" : "Run"}
          </button>
          {canEdit && (
            <button type="button" className="btn btn-sm" onClick={onHistory} aria-label={`History of ${nb.name}`} data-testid="notebook-history">
              <Icon name="clock" /> History
            </button>
          )}
          {canEdit && (
            <button
              type="button"
              className="btn btn-sm btn-danger"
              disabled={busy}
              aria-label={`Delete notebook ${nb.name}`}
              onClick={() => {
                if (window.confirm(`Delete notebook “${nb.name}”? You can restore it below the list.`)) remove.mutate();
              }}
              data-testid="notebook-delete"
            >
              <Icon name="trash" />
            </button>
          )}
        </span>
      </td>
    </tr>
  );
}

export function CreateNotebookForm({ project, onCreated }: { project: string; onCreated?: (nb: NotebookFile) => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [template, setTemplate] = useState("gold-features");
  const [formError, setFormError] = useState<string | null>(null);
  const templates = useQuery({ queryKey: ["notebook-templates"], queryFn: api.notebookTemplates, staleTime: 300_000 });
  const create = useMutation({
    mutationFn: () => api.createNotebook(project, { name: name.trim(), template }),
    onSuccess: (nb) => {
      setName("");
      void qc.invalidateQueries({ queryKey: ["notebooks", project] });
      onCreated?.(nb);
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setFormError(null);
    if (!NOTEBOOK_NAME.test(name.trim())) {
      setFormError("Use 1-64 letters, digits, - or _ (starting with a letter or digit).");
      return;
    }
    create.mutate();
  };
  const error = formError ?? (create.isError ? errorMessage(create.error) : null);
  return (
    <form className="form" onSubmit={submit} data-testid="notebook-form">
      <div className="row-wrap">
        <label className="field">
          <span>Name</span>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={64}
            required
            placeholder="gold_features"
            className="mono"
            data-testid="notebook-name"
          />
        </label>
        <label className="field">
          <span>Template</span>
          <select value={template} onChange={(e) => setTemplate(e.target.value)} data-testid="notebook-template">
            {(templates.data ?? [{ name: "gold-features", title: "Gold features (SQL + table + chart)", description: "" }]).map((t) => (
              <option key={t.name} value={t.name} title={t.description}>
                {t.title}
              </option>
            ))}
          </select>
        </label>
      </div>
      {error && (
        <div className="err small" role="alert" data-testid="notebook-form-error">
          {error}
        </div>
      )}
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={!name.trim() || create.isPending} data-testid="notebook-create">
          <Icon name="plus" /> {create.isPending ? "Creating…" : "Create notebook"}
        </button>
      </div>
    </form>
  );
}

export default function NotebooksPage() {
  const qc = useQueryClient();
  const [history, setHistory] = useState<string | null>(null);
  const user = useUser();
  const canEdit = hasRole(user, "engineer");
  const { projectId } = useProject();
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const status = useQuery({ queryKey: ["notebook-status"], queryFn: api.notebookStatus, staleTime: 15_000 });
  const [project, setProject] = useState<string>("");
  const [run, setRun] = useState<{ r: NotebookRunResult | null; err: string | null; busy: boolean } | null>(null);

  // Default to the project chosen in the top bar, else the first project.
  useEffect(() => {
    const list: Project[] = projects.data ?? [];
    if (!list.length) return;
    const fromBar = list.find((p) => String(p.id) === projectId);
    if (fromBar) setProject(fromBar.name);
    else if (!project || !list.some((p) => p.name === project)) setProject(list[0]!.name);
  }, [projects.data, projectId]); // eslint-disable-line react-hooks/exhaustive-deps

  const notebooks = useQuery({
    queryKey: ["notebooks", project],
    queryFn: () => api.notebooks(project),
    enabled: Boolean(project),
  });

  useEffect(() => setHistory(null), [project]);

  const down = status.data && status.data.configured && status.data.reachable === false;
  return (
    <div className="page">
      <PageHeader
        title="Notebooks"
        subtitle="Marimo notebooks per project. Code runs as you: SQL and table reads go through the platform with your role."
        actions={
          <label className="field field-inline">
            <span className="sr-only">Project</span>
            <select value={project} onChange={(e) => setProject(e.target.value)} disabled={!projects.isSuccess} data-testid="notebook-project">
              {(projects.data ?? []).map((p) => (
                <option key={p.id} value={p.name}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
        }
      />
      {down && (
        <div className="err small" role="alert" data-testid="notebook-server-down">
          The notebook server is not reachable: {status.data?.error ?? "unknown error"}
        </div>
      )}
      {!canEdit && <p className="muted small">{EDITOR_NOTE}</p>}
      <Card title={project ? `Notebooks in ${project}` : "Notebooks"}>
        {projects.isSuccess && projects.data.length === 0 ? (
          <EmptyState title="No projects yet">Create a project in the Workspace first; notebooks belong to a project.</EmptyState>
        ) : !project ? (
          <EmptyState title="Choose a project" />
        ) : (
          <QueryView q={notebooks}>
            {(list) =>
              list.length === 0 ? (
                <EmptyState title="No notebooks yet">
                  {canEdit ? "Create one from the template below: it queries Gold features and draws a chart." : EDITOR_NOTE}
                </EmptyState>
              ) : (
                <div className="table-scroll">
                  <table className="list" data-testid="notebooks-table">
                    <thead>
                      <tr>
                        <th scope="col">Notebook</th>
                        <th scope="col">Size</th>
                        <th scope="col">Modified</th>
                        <th scope="col">
                          <span className="sr-only">Actions</span>
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {list.map((nb) => (
                        <NotebookRow
                          key={nb.name}
                          nb={nb}
                          project={project}
                          canEdit={canEdit}
                          onHistory={() => setHistory(history === nb.name ? null : nb.name)}
                          onRun={(r, err) => setRun(r || err ? { r, err, busy: false } : { r: null, err: null, busy: true })}
                        />
                      ))}
                    </tbody>
                  </table>
                </div>
              )
            }
          </QueryView>
        )}
      </Card>
      {run && (
        <Card title="Run result" testId="notebook-run-card">
          {run.busy && <p className="muted">Running the notebook…</p>}
          {run.err && (
            <div className="err small" role="alert" data-testid="notebook-run-error">
              {run.err}
            </div>
          )}
          {run.r && <RunResult r={run.r} />}
        </Card>
      )}
      {canEdit && project && history && notebooks.data?.some((n) => n.name === history) && (
        <NotebookHistory key={history} project={project} name={history} />
      )}
      {canEdit && project && (
        <Deleted
          queryKey={["deleted-notebooks", project]}
          load={() => api.deletedNotebooks(project)}
          restore={(a) => api.restoreNotebook(project, a.name, a.version_id)}
          onRestored={() => refresh(qc, project)}
        />
      )}
      {canEdit && project && (
        <Card title="New notebook">
          <CreateNotebookForm project={project} />
        </Card>
      )}
    </div>
  );
}

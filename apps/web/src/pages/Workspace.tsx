import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import { CapabilityGate } from "../components/Capability";
import { Card, EmptyState, PageHeader, QueryView } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { useProject } from "../lib/project";
import { fmtDate } from "../lib/format";

function CreateProjectForm() {
  const qc = useQueryClient();
  const templates = useQuery({ queryKey: ["project-templates"], queryFn: api.projectTemplates });
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [template, setTemplate] = useState("");
  const create = useMutation({
    mutationFn: () =>
      api.createProject({ name: name.trim(), description: description.trim() || undefined, template: template || undefined }),
    onSuccess: () => {
      setName("");
      setDescription("");
      setTemplate("");
      void qc.invalidateQueries({ queryKey: ["projects"] });
    },
  });
  const selected = templates.data?.find((t) => t.name === template);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (name.trim()) create.mutate();
  };

  return (
    <form className="form" onSubmit={submit} data-testid="create-project-form">
      <label className="field">
        <span>Name</span>
        <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={120} data-testid="project-name" />
      </label>
      <label className="field">
        <span>Description</span>
        <textarea value={description} onChange={(e) => setDescription(e.target.value)} rows={2} data-testid="project-description" />
      </label>
      <label className="field">
        <span>Template</span>
        <select
          value={template}
          onChange={(e) => setTemplate(e.target.value)}
          disabled={!templates.isSuccess}
          data-testid="project-template"
        >
          <option value="">{templates.isPending ? "Loading templates…" : templates.isError ? "Templates unavailable" : "Blank project"}</option>
          {templates.data?.map((t) => (
            <option key={t.name} value={t.name}>
              {t.title}
            </option>
          ))}
        </select>
        {selected && <small className="muted">{selected.description}</small>}
        {templates.isError && <small className="err">{errorMessage(templates.error)}</small>}
      </label>
      {create.isError && (
        <div className="banner banner-err" role="alert">
          {errorMessage(create.error)}
        </div>
      )}
      {create.isSuccess && (
        <div className="banner banner-ok" role="status">
          Project “{create.data.name}” created.
        </div>
      )}
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={!name.trim() || create.isPending} data-testid="project-create">
          {create.isPending ? "Creating…" : "Create project"}
        </button>
      </div>
    </form>
  );
}

const DISABLED_PREVIEW = (what: string) => (
  <p className="muted">
    {what} will appear here once the backend supports it. Controls are disabled until then.
    <br />
    <button type="button" className="btn btn-sm" disabled>
      New {what.toLowerCase()}
    </button>
  </p>
);

function UiPending({ what }: { what: string }) {
  return (
    <p className="muted">
      {what} is reported as available by the API, but this version of the web workspace has no view for it yet. Use the API or
      SDK directly.
    </p>
  );
}

export default function WorkspacePage() {
  const user = useUser();
  const qc = useQueryClient();
  const { projectId, setProjectId } = useProject();
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const remove = useMutation({
    mutationFn: (id: string | number) => api.deleteProject(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["projects"] }),
  });
  const canCreate = hasRole(user, "engineer");
  const isAdmin = hasRole(user, "admin");

  return (
    <div className="page">
      <PageHeader title="Workspace" subtitle="Projects, notebooks, files and Git integration" />
      <div className="grid-2">
        <Card title="Projects" className="span-2-lg" testId="projects-card">
          <QueryView q={projects}>
            {(list) =>
              list.length === 0 ? (
                <EmptyState title="No projects yet">{canCreate ? "Create one with the form." : "An engineer can create projects."}</EmptyState>
              ) : (
                <div className="table-scroll">
                  <table className="list" data-testid="projects-table">
                    <thead>
                      <tr>
                        <th scope="col">Name</th>
                        <th scope="col">Template</th>
                        <th scope="col">Created by</th>
                        <th scope="col">Created</th>
                        <th scope="col">
                          <span className="sr-only">Actions</span>
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {list.map((p) => (
                        <tr key={p.id} className={String(p.id) === projectId ? "row-selected" : undefined}>
                          <td>
                            <strong>{p.name}</strong>
                            {p.description && <div className="muted small">{p.description}</div>}
                          </td>
                          <td>{p.template ?? "—"}</td>
                          <td>{p.created_by ?? "—"}</td>
                          <td>{fmtDate(p.created_at)}</td>
                          <td className="actions">
                            <button
                              type="button"
                              className="btn btn-sm"
                              onClick={() => setProjectId(String(p.id))}
                              disabled={String(p.id) === projectId}
                            >
                              {String(p.id) === projectId ? "Active" : "Select"}
                            </button>
                            {isAdmin && (
                              <button
                                type="button"
                                className="btn btn-sm btn-danger"
                                disabled={remove.isPending}
                                onClick={() => {
                                  if (window.confirm(`Delete project “${p.name}”?`)) remove.mutate(p.id);
                                }}
                              >
                                Delete
                              </button>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )
            }
          </QueryView>
          {remove.isError && (
            <div className="banner banner-err" role="alert">
              {errorMessage(remove.error)}
            </div>
          )}
        </Card>
        <Card title="Create project">
          {canCreate ? (
            <CreateProjectForm />
          ) : (
            <p className="muted">Creating projects requires the engineer role (you are {user.role}).</p>
          )}
        </Card>
      </div>
      <div className="grid-3">
        <Card title="Notebooks">
          <CapabilityGate keys={["workspace:notebook", "notebooks"]} title="Notebooks" compact preview={DISABLED_PREVIEW("Notebooks")}>
            <p className="muted small">
              Marimo notebooks per project, running as you through the platform.{" "}
              <Link to="/notebooks" data-testid="workspace-notebooks-link">
                Open Notebooks
              </Link>
            </p>
          </CapabilityGate>
        </Card>
        <Card title="Files">
          <CapabilityGate keys={["workspace:files", "files"]} title="Workspace files" compact preview={DISABLED_PREVIEW("Files")}>
            <UiPending what="Workspace files" />
          </CapabilityGate>
        </Card>
        <Card title="Git">
          <CapabilityGate keys={["workspace:git", "git"]} title="Git integration" compact preview={DISABLED_PREVIEW("Repos")}>
            <UiPending what="Git integration" />
          </CapabilityGate>
        </Card>
      </div>
    </div>
  );
}

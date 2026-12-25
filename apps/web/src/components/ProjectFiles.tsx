import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type ChangeEvent } from "react";
import { errorMessage, saveBlob } from "../api/client";
import { api } from "../api/endpoints";
import { Card, Dialog } from "./ui";

const ROOT = "openlakehouse.json";
const WANTED = /^(openlakehouse\.json|models\/[^/]+\.(sql|json)|dashboards\/[^/]+\/([^/]+\.sql|dashboard\.json)|notebooks\/[^/]+\.py)$/;

/** The project files in a chosen folder, by their path from the folder that contains openlakehouse.json. */
export async function readFolder(list: File[]): Promise<Record<string, string>> {
  const paths = list.map((f) => f.webkitRelativePath || f.name);
  const roots = paths.filter((p) => p === ROOT || p.endsWith(`/${ROOT}`)).sort((a, b) => a.split("/").length - b.split("/").length);
  if (!roots.length) throw new Error(`There is no ${ROOT} in this folder. Export the project first to get one.`);
  const base = roots[0]!.slice(0, -ROOT.length);
  const out: Record<string, string> = {};
  for (const [i, f] of list.entries()) {
    const path = paths[i]!;
    const rel = path.slice(base.length);
    if (path.startsWith(base) && WANTED.test(rel)) out[rel] = await f.text();
  }
  return out;
}

const LABEL = { create: "New", update: "Changed", only_here: "Not in the folder, left alone", unchanged: "" };

/** Export a project's SQL models, dashboards and notebooks as files, and import a folder with them (ADR-0087). */
export function ProjectFiles({ project, canEdit }: { project: string; canEdit: boolean }) {
  const qc = useQueryClient();
  const [files, setFiles] = useState<Record<string, string> | null>(null);
  const zip = useMutation({ mutationFn: () => api.projectZip(project), onSuccess: (r) => saveBlob(r.blob, r.filename) });
  const plan = useMutation({
    mutationFn: async (list: File[]) => {
      const read = await readFolder(list);
      setFiles(read);
      return api.importProject(project, { files: read, dry_run: true });
    },
  });
  const apply = useMutation({
    mutationFn: () => api.importProject(project, { files: files!, dry_run: false, expected_state: plan.data!.state }),
    onSuccess: () => {
      plan.reset();
      for (const key of ["sql-models", "sql-model-graph", "sql-model-versions", "deleted-models", "dashboards", "dashboard", "notebooks", "notebook", "notebook-versions"])
        void qc.invalidateQueries({ queryKey: [key] });
    },
  });
  const choose = (e: ChangeEvent<HTMLInputElement>) => {
    const list = [...(e.target.files ?? [])];
    e.target.value = ""; // so that the same folder can be chosen again
    apply.reset();
    if (list.length) plan.mutate(list);
  };
  const close = () => {
    plan.reset();
    apply.reset();
  };
  const shown = (plan.data?.changes ?? []).filter((c) => c.action !== "unchanged");
  const count = shown.filter((c) => c.action !== "only_here").length;
  const error = zip.error ?? (plan.data ? null : plan.error);
  return (
    <Card title="Project files">
      <p className="muted small">
        The SQL models, dashboards and notebooks of this project as text files, to keep in Git. Importing shows the changes first, deletes nothing and
        does not build tables or run notebooks. Dashboards belong to the project that is set in their settings.
      </p>
      <div className="row-wrap">
        <button type="button" className="btn" onClick={() => zip.mutate()} disabled={zip.isPending} data-testid="project-export">
          {zip.isPending ? "Exporting…" : "Export as zip"}
        </button>
        {canEdit && (
          <label className="field field-inline">
            <span>Import a folder</span>
            <input
              type="file"
              multiple
              onChange={choose}
              disabled={plan.isPending}
              data-testid="project-import"
              ref={(el) => el?.setAttribute("webkitdirectory", "")}
            />
          </label>
        )}
      </div>
      {apply.data?.applied && (
        <p className="small" role="status">
          Imported. What was replaced is in the history of each model, dashboard and notebook.
        </p>
      )}
      {error && (
        <div className="banner banner-err" role="alert">
          {errorMessage(error)}
        </div>
      )}
      <Dialog
        title={`Import into ${project}`}
        open={Boolean(plan.data)}
        onClose={close}
        testId="project-import-dialog"
        footer={
          <>
            <button type="button" className="btn" onClick={close}>
              {count ? "Cancel" : "Close"}
            </button>
            {count > 0 && (
              <button type="button" className="btn btn-primary" onClick={() => apply.mutate()} disabled={apply.isPending} data-testid="project-import-apply">
                {apply.isPending ? "Importing…" : `Make ${count} change${count === 1 ? "" : "s"}`}
              </button>
            )}
          </>
        }
      >
        {count === 0 && <p>The project already is what the files say.</p>}
        {shown.length > 0 && (
          <ul className="plain-list">
            {shown.map((c) => (
              <li key={`${c.kind}/${c.name}`}>
                {LABEL[c.action]}: {c.kind} <strong>{c.name}</strong>
                {c.changes.length > 0 && <span className="muted small"> ({c.changes.join(", ")})</span>}
              </li>
            ))}
          </ul>
        )}
        {apply.isError && (
          <div className="banner banner-err" role="alert">
            {errorMessage(apply.error)}
          </div>
        )}
      </Dialog>
    </Card>
  );
}

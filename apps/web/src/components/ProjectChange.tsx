import type { ProjectImport, SqlModelTest, TableUse } from "../api/types";
import { Breaks, SqlDiff } from "./ModelChange";

export interface ProjectChangePayload {
  project: string;
  files: Record<string, string>;
  /** The text of each file when the request was made; null for a new one. */
  base: Record<string, string | null>;
  changes: ProjectImport["changes"];
  breaks: { model: string; removed_columns: string[]; broken_tests: SqlModelTest[]; used_by: TableUse[] }[];
}

/** What a coding agent wants to change in a project: a summary, what it breaks, and each file as a diff (ADR-0090). */
export function ProjectChange({ p }: { p: ProjectChangePayload }) {
  const paths = Object.keys(p.files).sort();
  return (
    <div className="stack">
      <ul className="plain-list small">
        {p.changes.map((c) => (
          <li key={`${c.kind}/${c.name}`}>
            {c.action === "create" ? "New" : "Changed"}: {c.kind} <strong>{c.name}</strong>
            {c.changes.length > 0 && <span className="muted"> ({c.changes.join(", ")})</span>}
          </li>
        ))}
      </ul>
      {p.breaks.map((b) => (
        <Breaks key={b.model} p={b} table={`the table of ${b.model}`} />
      ))}
      {paths.map((path) => (
        <details key={path} open={paths.length <= 5} data-testid="project-change-file">
          <summary>
            <code>{path}</code>
            {p.base[path] === null && <span className="muted small"> new</span>}
          </summary>
          {p.base[path] === null ? (
            <pre className="code small">{p.files[path]}</pre>
          ) : (
            <SqlDiff before={p.base[path] ?? ""} after={p.files[path]!} testId="project-change-diff" fold />
          )}
        </details>
      ))}
    </div>
  );
}

import type { AgentProposal } from "../api/types";
import { lineDiff } from "../lib/linediff";
import { UseList } from "./TableUses";

const SIGN = { same: "  ", add: "+ ", del: "- " };

export function SqlDiff({ before, after, testId }: { before: string; after: string; testId: string }) {
  return (
    <pre className="code small" data-testid={testId}>
      {lineDiff(before, after).map((l, i) => (
        <div key={i} className={`diff-${l.kind}`}>
          {SIGN[l.kind]}
          {l.text}
        </div>
      ))}
    </pre>
  );
}

type Edit = Pick<
  Extract<AgentProposal, { kind: "model_edit" }>,
  "sql" | "base_sql" | "removed_columns" | "broken_tests" | "used_by"
>;

/** What an edit to a SQL model changes: the diff, and what it would break (ADR-0061, ADR-0068). */
export function ModelChange({ p }: { p: Edit }) {
  return (
    <>
      <SqlDiff before={p.base_sql} after={p.sql} testId="agent-model-diff" />
      {p.removed_columns.length > 0 && (
        <div className="banner banner-warn small" role="note" data-testid="agent-model-breaks">
          This removes {p.removed_columns.join(", ")} from the table.
          {p.broken_tests.length > 0 &&
            ` ${p.broken_tests.length} data test${p.broken_tests.length === 1 ? "" : "s"} will fail without ${p.removed_columns.length === 1 ? "it" : "them"}.`}
        </div>
      )}
      {p.used_by && p.used_by.length > 0 && (
        <div className="small" data-testid="agent-model-used-by">
          <p>These use what it removes, or may use it:</p>
          <UseList uses={p.used_by} />
        </div>
      )}
    </>
  );
}

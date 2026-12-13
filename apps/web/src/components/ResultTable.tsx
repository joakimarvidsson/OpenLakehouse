import type { Cell } from "../api/types";
import { fmtCell } from "../lib/format";

export const MAX_RENDERED_ROWS = 1000;

const NUMERIC = /^(tiny|small|big)?int|integer|long|short|double|float|real|decimal|numeric|hugeint|ubigint|uinteger/i;

export function ResultTable({
  columns,
  rows,
  maxRows = MAX_RENDERED_ROWS,
  testId = "results-table",
}: {
  columns: { name: string; type: string }[];
  rows: Cell[][];
  maxRows?: number;
  testId?: string;
}) {
  const shown = rows.length > maxRows ? rows.slice(0, maxRows) : rows;
  const numeric = columns.map((c) => NUMERIC.test(c.type));
  return (
    <div className="result-wrap">
      {rows.length > maxRows && (
        <div className="banner banner-info" data-testid="results-capped">
          Showing the first {maxRows.toLocaleString()} of {rows.length.toLocaleString()} rows. Export to get the full result.
        </div>
      )}
      <div className="table-scroll" tabIndex={0} aria-label="Query results">
        <table className="grid" data-testid={testId}>
          <thead>
            <tr>
              <th className="rownum" scope="col">
                #
              </th>
              {columns.map((c, i) => (
                <th key={`${c.name}-${i}`} scope="col" className={numeric[i] ? "num" : undefined}>
                  <span className="col-name">{c.name}</span>
                  <span className="col-type">{c.type}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.length === 0 ? (
              <tr>
                <td className="muted" colSpan={columns.length + 1}>
                  No rows
                </td>
              </tr>
            ) : (
              shown.map((row, r) => (
                <tr key={r}>
                  <td className="rownum">{r + 1}</td>
                  {columns.map((_, c) => {
                    const v = row[c];
                    const isNull = v === null || v === undefined;
                    return (
                      <td key={c} className={`${numeric[c] ? "num" : ""}${isNull ? " null" : ""}`} title={isNull ? undefined : fmtCell(v)}>
                        {fmtCell(v)}
                      </td>
                    );
                  })}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

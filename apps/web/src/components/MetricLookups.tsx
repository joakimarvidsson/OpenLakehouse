// Other tables whose columns a metric can be split by, such as the country of a customer (ADR-0103).
import type { MetricLookup } from "../api/types";

type Columns = { name: string }[];

export function MetricLookups({
  value,
  own,
  columnsOf,
  onChange,
}: {
  value: MetricLookup[];
  /** The columns of the metric's own table. */
  own: Columns;
  columnsOf: (table: string) => Columns;
  onChange: (lookups: MetricLookup[]) => void;
}) {
  const change = (i: number, part: Partial<MetricLookup>) => onChange(value.map((x, j) => (i === j ? { ...x, ...part } : x)));
  const options = (columns: Columns, now: string) => [...new Set([...columns.map((c) => c.name), ...(now ? [now] : [])])];
  return (
    <div className="stack">
      {value.map((x, i) => {
        const theirs = columnsOf(x.table);
        return (
          <fieldset key={i} className="field" data-testid="metric-lookup">
            <legend className="small">Columns of another table</legend>
            <div className="row-wrap">
              <label className="field field-grow">
                <span>Table with one row per key</span>
                <input
                  value={x.table}
                  list="metric-tables"
                  placeholder="gld_sales.customers"
                  onChange={(e) => {
                    const names = columnsOf(e.target.value).map((c) => c.name);
                    change(i, { table: e.target.value, columns: [], key: names.includes(x.on) ? x.on : "" });
                  }}
                />
              </label>
              <label className="field">
                <span>Key in this metric’s table</span>
                <select
                  value={x.on}
                  onChange={(e) => {
                    const same = !x.key && theirs.some((c) => c.name === e.target.value);
                    change(i, { on: e.target.value, ...(same ? { key: e.target.value } : {}) });
                  }}
                >
                  <option value="">Choose…</option>
                  {options(own, x.on).map((c) => (
                    <option key={c}>{c}</option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span>Key in the other table</span>
                <select value={x.key} onChange={(e) => change(i, { key: e.target.value })}>
                  <option value="">Choose…</option>
                  {options(theirs, x.key).map((c) => (
                    <option key={c}>{c}</option>
                  ))}
                </select>
              </label>
              <button type="button" className="btn btn-sm" onClick={() => onChange(value.filter((_, j) => j !== i))}>
                Remove
              </button>
            </div>
            <div className="row-wrap">
              {[...new Set([...theirs.map((c) => c.name).filter((c) => c !== x.key), ...x.columns])].map((c) => (
                <label key={c} className="small">
                  <input
                    type="checkbox"
                    checked={x.columns.includes(c)}
                    onChange={(e) => change(i, { columns: e.target.checked ? [...x.columns, c] : x.columns.filter((d) => d !== c) })}
                  />{" "}
                  {c}
                </label>
              ))}
            </div>
          </fieldset>
        );
      })}
      {value.length < 5 && own.length > 0 && (
        <div>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => onChange([...value, { table: "", on: "", key: "", columns: [] }])}
            data-testid="metric-add-lookup"
          >
            Split by columns of another table
          </button>
        </div>
      )}
    </div>
  );
}

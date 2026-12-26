import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import { useCatalogEnv } from "../lib/environment";
import { ResultTable } from "./ResultTable";

/** Find rows by what their text means (ADR-0099). */
export function RowSearch({ ns, table }: { ns: string; table: string }) {
  const { env } = useCatalogEnv();
  const [q, setQ] = useState("");
  const search = useMutation({ mutationFn: () => api.searchRows(ns, table, q.trim(), env) });
  return (
    <div className="stack" data-testid="row-search">
      <form
        className="toolbar"
        role="search"
        onSubmit={(e) => {
          e.preventDefault();
          search.mutate();
        }}
      >
        <label className="inline-field">
          <span>Find by meaning</span>
          <input value={q} maxLength={1000} placeholder="customers who had to wait" onChange={(e) => setQ(e.target.value)} data-testid="row-search-input" />
        </label>
        <button type="submit" className="btn btn-sm" disabled={q.trim().length < 2 || search.isPending} data-testid="row-search-go">
          {search.isPending ? "Searching…" : "Search"}
        </button>
        {search.data && (
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => search.reset()}>
            Clear
          </button>
        )}
      </form>
      {search.isError && (
        <p className="muted small" role="alert">
          {errorMessage(search.error)}
        </p>
      )}
      {search.data &&
        (search.data.rows.length ? (
          <ResultTable columns={search.data.columns.map((name) => ({ name, type: "" }))} rows={search.data.rows} testId="row-search-result" />
        ) : (
          <p className="muted small">No row has text that can be searched.</p>
        ))}
    </div>
  );
}

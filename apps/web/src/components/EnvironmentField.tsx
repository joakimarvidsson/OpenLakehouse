import { useQuery } from "@tanstack/react-query";
import { api } from "../api/endpoints";

/** Catalog environment a run or schedule writes to (ADR-0034). Hidden when only prod exists. */
export function EnvironmentField({
  value,
  onChange,
  testId,
}: {
  value: string;
  onChange: (env: string) => void;
  testId: string;
}) {
  const q = useQuery({ queryKey: ["environments"], queryFn: api.environments, staleTime: 5 * 60_000 });
  if (!q.isSuccess || q.data.length < 2) return null;
  return (
    <label className="field">
      <span>Environment</span>
      <select value={value} onChange={(e) => onChange(e.target.value)} data-testid={testId}>
        {q.data.map((e) => (
          <option key={e.name} value={e.name}>
            {e.name}
            {e.default ? " (default)" : ""}
          </option>
        ))}
      </select>
      <small className="muted">Catalog the pipeline reads and writes. Promote tables to prod from the Data Explorer.</small>
    </label>
  );
}

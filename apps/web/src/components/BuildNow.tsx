import { useMutation } from "@tanstack/react-query";
import { Link } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";

/** Build the SQL models that were just created or changed, and the models that depend on them (ADR-0092). */
export function BuildNow({ project, models }: { project: string; models: string[] }) {
  const build = useMutation({ mutationFn: () => api.buildSqlModels(project, { select: models.map((m) => `+${m}`).join(" ") }) });
  if (models.length === 0) return null;
  if (build.data)
    return (
      <Link to={`/pipelines/runs/${build.data.id}`} data-testid="build-now-run">
        Build started: view it
      </Link>
    );
  return (
    <>
      <button
        type="button"
        className="btn btn-sm"
        disabled={build.isPending}
        onClick={() => build.mutate()}
        title={`Builds ${models.join(", ")} and the models that depend on ${models.length === 1 ? "it" : "them"}`}
        data-testid="build-now"
      >
        {build.isPending ? "Starting" : "Build now"}
      </button>
      {build.isError && <span role="alert"> {errorMessage(build.error)}</span>}
    </>
  );
}

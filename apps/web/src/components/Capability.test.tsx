import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Capability } from "../api/types";
import { CapabilityGate, findCapability } from "./Capability";

// Shaped like the live /api/capabilities response: features are prose, grouped by area.
const CAPS: Capability[] = [
  { area: "sql", feature: "Interactive SQL on DuckDB", status: "implemented", milestone: "M1", note: "" },
  { area: "ml", feature: "Experiment tracking and model registry (MLflow)", status: "planned", milestone: "M4", note: "MLflow-compatible tracking" },
  { area: "workspace", feature: "Projects", status: "implemented", milestone: "M1", note: "" },
  { area: "workspace", feature: "Notebooks (Marimo / JupyterLab)", status: "planned", milestone: "M3", note: "" },
  { area: "explorer", feature: "Table lineage (pipeline-recorded) and OpenLineage events", status: "partial", milestone: "M2", note: "table-level only" },
  { area: "security", feature: "Row-level security / column masking", status: "unsupported", milestone: "-", note: "" },
];

function withClient(ui: ReactNode, caps: Capability[] | Error) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      caps instanceof Error
        ? new Response(JSON.stringify({ detail: caps.message }), { status: 500 })
        : new Response(JSON.stringify(caps), { status: 200 }),
    ),
  );
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

afterEach(() => vi.unstubAllGlobals());

describe("findCapability", () => {
  it("matches area, feature and area.feature ignoring case and punctuation", () => {
    expect(findCapability(CAPS, ["workspace:notebook"])?.milestone).toBe("M3");
    expect(findCapability(CAPS, ["workspace.projects"])?.status).toBe("implemented");
    expect(findCapability(CAPS, ["machine_learning", "ML"])?.area).toBe("ml");
    expect(findCapability(CAPS, ["explorer:lineage"])?.status).toBe("partial");
    expect(findCapability(CAPS, ["workspace:git", "dashboards"])).toBeUndefined();
  });
});

describe("CapabilityGate", () => {
  it("shows a disabled 'Not available yet (milestone Mx)' panel for planned features", async () => {
    withClient(
      <CapabilityGate keys={["ml"]} title="Machine Learning" preview={<button disabled>New experiment</button>}>
        <div>ml content</div>
      </CapabilityGate>,
      CAPS,
    );
    const panel = await screen.findByTestId("capability-unavailable");
    expect(panel).toHaveTextContent("Machine Learning: Not available yet (milestone M4)");
    expect(panel).toHaveTextContent("MLflow-compatible tracking");
    expect(screen.getByRole("button", { name: "New experiment" })).toBeDisabled();
    expect(screen.queryByText("ml content")).not.toBeInTheDocument();
  });

  it("renders children for implemented features and flags partial ones", async () => {
    withClient(
      <>
        <CapabilityGate keys={["sql:duckdb"]} title="DuckDB">
          <div>duckdb ready</div>
        </CapabilityGate>
        <CapabilityGate keys={["explorer:lineage"]} title="Lineage">
          <div>lineage graph</div>
        </CapabilityGate>
      </>,
      CAPS,
    );
    expect(await screen.findByText("duckdb ready")).toBeInTheDocument();
    expect(await screen.findByText("lineage graph")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Lineage is partially implemented: table-level only");
  });

  it("treats unknown features as unavailable unless the fallback says otherwise", async () => {
    withClient(
      <>
        <CapabilityGate keys={["dashboards"]} title="Dashboards">
          <div>dash</div>
        </CapabilityGate>
        <CapabilityGate keys={["profile"]} title="Profiling" fallback="available">
          <div>profile view</div>
        </CapabilityGate>
      </>,
      CAPS,
    );
    expect(await screen.findByText("profile view")).toBeInTheDocument();
    expect(screen.getByTestId("capability-unavailable")).toHaveTextContent("Dashboards: Not available yet (milestone not yet scheduled)");
    expect(screen.queryByText("dash")).not.toBeInTheDocument();
  });

  it("explains when the capability matrix cannot be loaded", async () => {
    withClient(
      <CapabilityGate keys={["workspace:notebook"]} title="Notebooks">
        <div>nb</div>
      </CapabilityGate>,
      new Error("capabilities exploded"),
    );
    expect(await screen.findByTestId("capability-unavailable")).toHaveTextContent("capabilities exploded");
  });

  it("labels unsupported features without inventing a milestone", async () => {
    withClient(
      <CapabilityGate keys={["security:row-level"]} title="Row-level security">
        <div>rls</div>
      </CapabilityGate>,
      CAPS,
    );
    expect(await screen.findByTestId("capability-unavailable")).toHaveTextContent("Row-level security: Not supported (no milestone planned)");
  });
});

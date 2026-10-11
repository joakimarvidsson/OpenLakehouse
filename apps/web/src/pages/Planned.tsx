import type { ReactNode } from "react";
import { CapabilityGate, useCapabilities } from "../components/Capability";
import { Card, PageHeader, QueryView, StatusChip } from "../components/ui";

const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, "");

function AreaCapabilities({ keys }: { keys: string[] }) {
  const q = useCapabilities();
  return (
    <QueryView q={q} lines={3}>
      {(caps) => {
        const k = keys.map(norm);
        const rows = caps.filter((c) => k.includes(norm(c.area)) || k.includes(norm(c.feature)));
        if (rows.length === 0) return <p className="muted">The capability matrix lists no features for this area yet.</p>;
        return (
          <table className="list" data-testid="area-capabilities">
            <thead>
              <tr>
                <th scope="col">Feature</th>
                <th scope="col">Status</th>
                <th scope="col">Milestone</th>
                <th scope="col">Note</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((c) => (
                <tr key={`${c.area}/${c.feature}`}>
                  <td>{c.feature}</td>
                  <td>
                    <StatusChip status={c.status} />
                  </td>
                  <td>{c.milestone ?? "—"}</td>
                  <td className="muted">{c.note ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        );
      }}
    </QueryView>
  );
}

function PlannedPage({
  title,
  subtitle,
  keys,
  plans,
  actions,
}: {
  title: string;
  subtitle: string;
  keys: string[];
  plans: { name: string; text: string }[];
  actions: string[];
}) {
  const preview: ReactNode = (
    <div className="stack">
      <p className="muted">What this section will provide:</p>
      <ul className="plans">
        {plans.map((p) => (
          <li key={p.name}>
            <strong>{p.name}</strong> <span className="muted">— {p.text}</span>
          </li>
        ))}
      </ul>
      <div className="row-wrap">
        {actions.map((a) => (
          <button key={a} type="button" className="btn" disabled aria-disabled="true">
            {a}
          </button>
        ))}
      </div>
    </div>
  );
  return (
    <div className="page">
      <PageHeader title={title} subtitle={subtitle} />
      <Card>
        <CapabilityGate keys={keys} title={title} preview={preview}>
          <p className="muted">
            {title} is reported as available by the API, but this version of the web workspace has no view for it yet. Use the API or SDK
            directly.
          </p>
        </CapabilityGate>
      </Card>
      <Card title="Capability status">
        <AreaCapabilities keys={keys} />
      </Card>
    </div>
  );
}

export function MachineLearningPage() {
  return (
    <PlannedPage
      title="Machine Learning"
      subtitle="Experiments, model registry and serving"
      keys={["ml", "machine_learning", "mlflow"]}
      plans={[
        { name: "Experiments", text: "track runs, parameters and metrics against lakehouse tables" },
        { name: "Model registry", text: "versioned models with stage transitions and lineage to training data" },
        { name: "Feature tables", text: "Gold-layer tables published as reusable features" },
        { name: "Serving", text: "batch scoring pipelines and online endpoints" },
      ]}
      actions={["New experiment", "Register model"]}
    />
  );
}

export function DashboardsPage() {
  return (
    <PlannedPage
      title="Dashboards"
      subtitle="Charts and dashboards built on saved SQL queries"
      keys={["dashboards", "dashboard"]}
      plans={[
        { name: "Visualizations", text: "charts built from saved queries" },
        { name: "Dashboards", text: "grid layouts with filters and scheduled refresh" },
        { name: "Sharing", text: "role-based access aligned with catalog grants" },
      ]}
      actions={["New dashboard", "New visualization"]}
    />
  );
}

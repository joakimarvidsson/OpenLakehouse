import { lazy, Suspense, type ReactNode } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router";
import { Shell } from "./components/Shell";
import { Skeleton } from "./components/ui";
import { useAuth } from "./lib/auth";
import { LoginPage } from "./pages/Login";

const HomePage = lazy(() => import("./pages/Home"));
const WorkspacePage = lazy(() => import("./pages/Workspace"));
const DataExplorerPage = lazy(() => import("./pages/DataExplorer"));
const SqlEditorPage = lazy(() => import("./pages/SqlEditor"));
const AgentPage = lazy(() => import("./pages/Agent"));
const PipelinesPage = lazy(() => import("./pages/Pipelines"));
const RunDetailPage = lazy(() => import("./pages/RunDetail"));
const SchedulesPage = lazy(() => import("./pages/Schedules"));
const BackfillDetailPage = lazy(() => import("./pages/BackfillDetail"));
const ConnectionsPage = lazy(() => import("./pages/Connections"));
const NotebooksPage = lazy(() => import("./pages/Notebooks"));
const TransformsPage = lazy(() => import("./pages/Transforms"));
const ComputePage = lazy(() => import("./pages/Compute"));
const SettingsPage = lazy(() => import("./pages/Settings"));
const ModelsPage = lazy(() => import("./pages/Models"));
const MetricsPage = lazy(() => import("./pages/Metrics"));
const FeaturesPage = lazy(() => import("./pages/Features"));
const DashboardsPage = lazy(() => import("./pages/Dashboards"));
const OAuthAuthorizePage = lazy(() => import("./pages/OAuthAuthorize"));

function RequireAuth({ children }: { children: ReactNode }) {
  const { state } = useAuth();
  const location = useLocation();
  if (state.status === "loading") {
    return (
      <div className="boot">
        <Skeleton lines={4} />
      </div>
    );
  }
  if (state.status === "anonymous") {
    const next = `${location.pathname}${location.search}`;
    const params = new URLSearchParams();
    if (next !== "/") params.set("next", next);
    if (state.expired) params.set("expired", "1");
    const qs = params.toString();
    return <Navigate to={`/login${qs ? `?${qs}` : ""}`} replace />;
  }
  return <>{children}</>;
}

function Page({ children }: { children: ReactNode }) {
  return <Suspense fallback={<Skeleton lines={6} />}>{children}</Suspense>;
}

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route
        path="/oauth/authorize"
        element={
          <RequireAuth>
            <Page>
              <OAuthAuthorizePage />
            </Page>
          </RequireAuth>
        }
      />
      <Route
        element={
          <RequireAuth>
            <Shell />
          </RequireAuth>
        }
      >
        <Route index element={<Page><HomePage /></Page>} />
        <Route path="workspace" element={<Page><WorkspacePage /></Page>} />
        <Route path="data" element={<Page><DataExplorerPage /></Page>} />
        <Route path="data/:ns/:table" element={<Page><DataExplorerPage /></Page>} />
        <Route path="sql" element={<Page><SqlEditorPage /></Page>} />
        <Route path="assistant" element={<Page><AgentPage /></Page>} />
        <Route path="transforms" element={<Page><TransformsPage /></Page>} />
        <Route path="pipelines" element={<Page><PipelinesPage /></Page>} />
        <Route path="pipelines/runs/:runId" element={<Page><RunDetailPage /></Page>} />
        <Route path="schedules" element={<Page><SchedulesPage /></Page>} />
        <Route path="schedules/backfills/:backfillId" element={<Page><BackfillDetailPage /></Page>} />
        <Route path="connections" element={<Page><ConnectionsPage /></Page>} />
        <Route path="notebooks" element={<Page><NotebooksPage /></Page>} />
        <Route path="models" element={<Page><ModelsPage /></Page>} />
        <Route path="metrics" element={<Page><MetricsPage /></Page>} />
        <Route path="features" element={<Page><FeaturesPage /></Page>} />
        <Route path="ml" element={<Navigate to="/models" replace />} />
        <Route path="dashboards" element={<Page><DashboardsPage /></Page>} />
        <Route path="dashboards/:dashboardId" element={<Page><DashboardsPage /></Page>} />
        <Route path="compute" element={<Page><ComputePage /></Page>} />
        <Route path="settings" element={<Page><SettingsPage /></Page>} />
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  );
}

function NotFound() {
  return (
    <div className="state state-empty">
      <strong>Page not found</strong>
      <a href="/">Go to Home</a>
    </div>
  );
}

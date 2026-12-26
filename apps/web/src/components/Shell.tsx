import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router";
import { api } from "../api/endpoints";
import type { SearchHit } from "../api/types";
import { useAuth, useUser } from "../lib/auth";
import { PROD, useCatalogEnv } from "../lib/environment";
import { useProject } from "../lib/project";
import { useTheme } from "../lib/theme";
import { useCapability } from "./Capability";
import { Icon } from "./Icon";

interface NavItem {
  to: string;
  label: string;
  icon: string;
  id: string;
  /** Capability keys for sections that arrive in later milestones. */
  gated?: string[];
}

const NAV: NavItem[] = [
  { to: "/", label: "Home", icon: "home", id: "home" },
  { to: "/workspace", label: "Workspace", icon: "folder", id: "workspace" },
  { to: "/data", label: "Data Explorer", icon: "database", id: "data" },
  { to: "/sql", label: "SQL Editor", icon: "code", id: "sql" },
  { to: "/assistant", label: "Assistant", icon: "chat", id: "assistant" },
  { to: "/notebooks", label: "Notebooks", icon: "notebook", id: "notebooks" },
  { to: "/transforms", label: "Transforms", icon: "table", id: "transforms" },
  { to: "/pipelines", label: "Pipelines", icon: "flow", id: "pipelines" },
  { to: "/schedules", label: "Schedules", icon: "clock", id: "schedules" },
  { to: "/connections", label: "Connections", icon: "plug", id: "connections" },
  { to: "/features", label: "Features", icon: "table", id: "features" },
  { to: "/metrics", label: "Metrics", icon: "chart", id: "metrics" },
  { to: "/models", label: "Models", icon: "brain", id: "models", gated: ["ml", "machine_learning", "mlflow"] },
  { to: "/dashboards", label: "Dashboards", icon: "chart", id: "dashboards", gated: ["dashboards", "dashboard"] },
  { to: "/compute", label: "Compute", icon: "cpu", id: "compute" },
  { to: "/settings", label: "Settings", icon: "gear", id: "settings" },
];

/** How many requests from connected apps wait for the user, who may be on any page when an agent asks (ADR-0052). */
export function WaitingRequests() {
  const q = useQuery({ queryKey: ["actions", "waiting"], queryFn: api.waitingActions, refetchInterval: 30_000, retry: false });
  const n = q.data?.count ?? 0;
  if (!n) return null;
  const text = `${n} request${n === 1 ? "" : "s"} from connected apps to review`;
  return (
    <span className="nav-count" title={text} data-testid="nav-waiting">
      <span aria-hidden="true">{n}</span>
      <span className="sr-only">{text}</span>
    </span>
  );
}

/** How many of the user's metric alerts reached their limit (ADR-0097). */
export function ActiveAlerts() {
  const q = useQuery({ queryKey: ["metric-alerts", "active"], queryFn: api.activeMetricAlerts, refetchInterval: 60_000, retry: false });
  const n = q.data?.count ?? 0;
  if (!n) return null;
  const text = `${n} metric alert${n === 1 ? "" : "s"}`;
  return (
    <span className="nav-count" title={text} data-testid="nav-alerts">
      <span aria-hidden="true">{n}</span>
      <span className="sr-only">{text}</span>
    </span>
  );
}

function NavEntry({ item, onNavigate }: { item: NavItem; onNavigate: () => void }) {
  const cap = useCapability(item.gated ?? [], item.gated ? "unavailable" : "available");
  const planned = item.gated && !cap.loading && !cap.available;
  return (
    <NavLink
      to={item.to}
      end={item.to === "/"}
      className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}
      data-testid={`nav-${item.id}`}
      onClick={onNavigate}
    >
      <Icon name={item.icon} size={17} />
      <span className="nav-label">{item.label}</span>
      {item.id === "assistant" && <WaitingRequests />}
      {item.id === "metrics" && <ActiveAlerts />}
      {planned && (
        <span className="nav-tag" title={cap.cap?.milestone ? `Planned for ${cap.cap.milestone}` : "Not available yet"}>
          {cap.cap?.milestone ?? "soon"}
        </span>
      )}
    </NavLink>
  );
}

function hitPath(h: SearchHit): string | null {
  if (h.table) return `/data/${encodeURIComponent(h.namespace)}/${encodeURIComponent(h.table)}${h.kind === "column" ? "?tab=schema" : ""}`;
  return `/data?ns=${encodeURIComponent(h.namespace)}`;
}

export function GlobalSearch() {
  const { env } = useCatalogEnv();
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const navigate = useNavigate();

  useEffect(() => {
    const t = setTimeout(() => setDebounced(q.trim()), 220);
    return () => clearTimeout(t);
  }, [q]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
      const t = e.target as HTMLElement | null;
      if (t && (t.closest("input, textarea, select, [contenteditable='true'], .cm-editor") || t.isContentEditable)) return;
      e.preventDefault();
      inputRef.current?.focus();
      inputRef.current?.select();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const results = useQuery({
    queryKey: ["search", debounced, env],
    queryFn: ({ signal }) => api.search(debounced, signal, env),
    enabled: debounced.length >= 2,
    staleTime: 30_000,
  });
  // Tables by meaning (ADR-0049), from a local embedding model; silently absent when none is configured.
  const related = useQuery({
    queryKey: ["semantic-search", debounced, env],
    queryFn: ({ signal }) => api.semanticSearch(debounced, signal, env),
    enabled: debounced.length >= 3,
    staleTime: 30_000,
    retry: false,
  });
  const lexical = (results.data ?? []).slice(0, 20);
  const seen = new Set(lexical.filter((h) => h.table).map((h) => `${h.namespace}.${h.table}`));
  const meaning: SearchHit[] = (related.data ?? [])
    .filter((h) => !seen.has(`${h.namespace}.${h.table}`))
    .slice(0, 5)
    .map((h) => ({ kind: "related", namespace: h.namespace, table: h.table, type: h.comment || null }));
  const hits = [...lexical, ...meaning];

  const go = (h: SearchHit | undefined) => {
    if (!h) return;
    const path = hitPath(h);
    if (path) navigate(path);
    setOpen(false);
    setQ("");
    inputRef.current?.blur();
  };

  return (
    <div className="search" onBlur={(e) => !e.currentTarget.contains(e.relatedTarget) && setOpen(false)}>
      <Icon name="search" className="search-icon" />
      <input
        ref={inputRef}
        type="search"
        placeholder="Search tables, columns, namespaces"
        aria-label="Search catalog"
        data-testid="global-search"
        value={q}
        role="combobox"
        aria-expanded={open && debounced.length >= 2}
        aria-controls="search-results"
        aria-autocomplete="list"
        onChange={(e) => {
          setQ(e.target.value);
          setOpen(true);
          setActive(0);
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") {
            e.preventDefault();
            setActive((a) => Math.min(a + 1, hits.length - 1));
          } else if (e.key === "ArrowUp") {
            e.preventDefault();
            setActive((a) => Math.max(a - 1, 0));
          } else if (e.key === "Enter") {
            go(hits[active]);
          } else if (e.key === "Escape") {
            setOpen(false);
            inputRef.current?.blur();
          }
        }}
      />
      <kbd className="search-kbd" aria-hidden="true">
        /
      </kbd>
      {open && debounced.length >= 2 && (
        <div className="search-pop" id="search-results" role="listbox" data-testid="search-results">
          {results.isPending && <div className="search-msg muted">Searching…</div>}
          {results.isError && <div className="search-msg err">{(results.error as Error).message}</div>}
          {results.isSuccess && hits.length === 0 && related.fetchStatus !== "fetching" && <div className="search-msg muted">No matches for “{debounced}”</div>}
          {hits.map((h, i) => (
            <button
              key={`${h.kind}-${h.namespace}-${h.table ?? ""}-${h.column ?? ""}-${i}`}
              type="button"
              role="option"
              aria-selected={i === active}
              className={`search-hit${i === active ? " active" : ""}`}
              onMouseEnter={() => setActive(i)}
              onClick={() => go(h)}
              data-testid={h.kind === "related" ? "search-related" : undefined}
              title={h.kind === "related" ? "Related by meaning" : undefined}
            >
              <span className="hit-kind">{h.kind}</span>
              <span className="hit-name">
                {h.namespace}
                {h.table ? `.${h.table}` : ""}
                {h.column ? <strong>.{h.column}</strong> : null}
              </span>
              {h.type && <span className="hit-type">{h.type}</span>}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

/** Catalog environment switcher (ADR-0034); hidden when only prod is configured. */
export function EnvironmentSelector() {
  const { env, setEnv } = useCatalogEnv();
  const q = useQuery({ queryKey: ["environments"], queryFn: api.environments, staleTime: 5 * 60_000 });
  const names = q.data?.map((e) => e.name) ?? [];
  useEffect(() => {
    if (q.isSuccess && !names.includes(env)) setEnv(PROD);
  }, [q.isSuccess, names, env, setEnv]);
  if (!q.isSuccess || names.length < 2) return null;
  return (
    <label className={`env-select${env !== PROD ? " env-nonprod" : ""}`}>
      <span className="sr-only">Catalog environment</span>
      <select
        value={env}
        onChange={(e) => setEnv(e.target.value)}
        data-testid="env-selector"
        title="Catalog environment for the Data Explorer, SQL editor and search"
      >
        {q.data.map((e) => (
          <option key={e.name} value={e.name}>
            {e.name}
          </option>
        ))}
      </select>
    </label>
  );
}

function ProjectSelector() {
  const { projectId, setProjectId } = useProject();
  const q = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const projects = q.data ?? [];
  useEffect(() => {
    if (q.isSuccess && projectId && !projects.some((p) => String(p.id) === projectId)) setProjectId(null);
  }, [q.isSuccess, projects, projectId, setProjectId]);
  return (
    <label className="project-select">
      <span className="sr-only">Project</span>
      <select
        value={projectId ?? ""}
        onChange={(e) => setProjectId(e.target.value || null)}
        disabled={!q.isSuccess}
        data-testid="project-selector"
        title={q.isError ? (q.error as Error).message : "Active project"}
      >
        <option value="">{q.isPending ? "Loading projects…" : q.isError ? "Projects unavailable" : "All projects"}</option>
        {projects.map((p) => (
          <option key={p.id} value={String(p.id)}>
            {p.name}
          </option>
        ))}
      </select>
    </label>
  );
}

function UserMenu() {
  const user = useUser();
  const { logout } = useAuth();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", esc);
    };
  }, [open]);
  return (
    <div className="user-menu" ref={ref}>
      <button
        type="button"
        className="btn btn-ghost user-btn"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        data-testid="user-menu"
      >
        <span className="avatar" aria-hidden="true">
          {(user.display_name || user.username).slice(0, 1).toUpperCase()}
        </span>
        <span className="user-name">{user.display_name || user.username}</span>
        <span className={`role role-${user.role}`} data-testid="user-role">
          {user.role}
        </span>
      </button>
      {open && (
        <div className="menu" role="menu">
          <div className="menu-head">
            <strong>{user.display_name || user.username}</strong>
            <span className="muted">@{user.username}</span>
            <span className="muted">Role: {user.role}</span>
          </div>
          <button type="button" role="menuitem" className="menu-item" onClick={logout} data-testid="logout">
            <Icon name="logout" /> Sign out
          </button>
        </div>
      )}
    </div>
  );
}

export function Shell({ children }: { children?: ReactNode }) {
  const { theme, toggle } = useTheme();
  const [navOpen, setNavOpen] = useState(false);
  const location = useLocation();
  useEffect(() => setNavOpen(false), [location.pathname]);

  return (
    <div className={`shell${navOpen ? " nav-open" : ""}`}>
      <a href="#main" className="skip-link">
        Skip to content
      </a>
      <aside className="sidebar" aria-label="Primary">
        <div className="brand">
          <svg width="22" height="22" viewBox="0 0 32 32" aria-hidden="true">
            <rect width="32" height="32" rx="7" fill="var(--accent)" />
            <path d="M6 21c3 0 3-2 6-2s3 2 6 2 3-2 6-2 2 1 2 1" fill="none" stroke="#fff" strokeWidth="2.2" strokeLinecap="round" />
            <path d="M9 14l7-6 7 6" fill="none" stroke="var(--accent-soft-fg)" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span>OpenLakehouse</span>
        </div>
        <nav className="nav">
          {NAV.map((item) => (
            <NavEntry key={item.id} item={item} onNavigate={() => setNavOpen(false)} />
          ))}
        </nav>
      </aside>
      <div className="nav-scrim" onClick={() => setNavOpen(false)} aria-hidden="true" />
      <div className="main-col">
        <header className="topbar">
          <button
            type="button"
            className="btn btn-ghost btn-icon nav-toggle"
            aria-label="Toggle navigation"
            aria-expanded={navOpen}
            onClick={() => setNavOpen((o) => !o)}
          >
            <Icon name="menu" />
          </button>
          <ProjectSelector />
          <EnvironmentSelector />
          <GlobalSearch />
          <div className="topbar-right">
            <button
              type="button"
              className="btn btn-ghost btn-icon"
              onClick={toggle}
              aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
              title={theme === "dark" ? "Light theme" : "Dark theme"}
              data-testid="theme-toggle"
            >
              <Icon name={theme === "dark" ? "sun" : "moon"} />
            </button>
            <UserMenu />
          </div>
        </header>
        <main id="main" className="content" tabIndex={-1}>
          {children ?? <Outlet />}
        </main>
      </div>
    </div>
  );
}

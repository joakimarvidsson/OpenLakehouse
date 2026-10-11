import { useState, type FormEvent } from "react";
import { Navigate, useNavigate, useSearchParams } from "react-router";
import { errorMessage } from "../api/client";
import { useAuth } from "../lib/auth";
import { useTheme } from "../lib/theme";
import { Icon } from "../components/Icon";

function safeNext(next: string | null): string {
  // Only allow in-app relative paths to avoid open redirects.
  if (!next || !next.startsWith("/") || next.startsWith("//") || next.startsWith("/login")) return "/";
  return next;
}

export function LoginPage() {
  const { state, login } = useAuth();
  const { theme, toggle } = useTheme();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const next = safeNext(params.get("next"));

  if (state.status === "authenticated") return <Navigate to={next} replace />;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(username.trim(), password);
      navigate(next, { replace: true });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login">
      <button
        type="button"
        className="btn btn-ghost btn-icon login-theme"
        onClick={toggle}
        aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
      >
        <Icon name={theme === "dark" ? "sun" : "moon"} />
      </button>
      <form className="login-card" onSubmit={submit} data-testid="login-form" noValidate>
        <div className="brand brand-lg">
          <svg width="30" height="30" viewBox="0 0 32 32" aria-hidden="true">
            <rect width="32" height="32" rx="7" fill="var(--accent)" />
            <path d="M6 21c3 0 3-2 6-2s3 2 6 2 3-2 6-2 2 1 2 1" fill="none" stroke="#fff" strokeWidth="2.2" strokeLinecap="round" />
            <path d="M9 14l7-6 7 6" fill="none" stroke="var(--accent-soft-fg)" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span>OpenLakehouse</span>
        </div>
        <p className="muted">Sign in to your workspace</p>
        {params.get("expired") && !error && (
          <div className="banner banner-warn" role="status">
            Your session has expired. Please sign in again.
          </div>
        )}
        {error && (
          <div className="banner banner-err" role="alert" data-testid="login-error">
            {error}
          </div>
        )}
        <label className="field">
          <span>Username</span>
          <input
            name="username"
            autoComplete="username"
            autoFocus
            required
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            data-testid="login-username"
          />
        </label>
        <label className="field">
          <span>Password</span>
          <input
            name="password"
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            data-testid="login-password"
          />
        </label>
        <button
          type="submit"
          className="btn btn-primary btn-block"
          disabled={busy || !username.trim() || !password}
          data-testid="login-submit"
        >
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}

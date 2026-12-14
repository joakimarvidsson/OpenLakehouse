import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { getToken, setToken, setUnauthorizedHandler } from "../api/client";
import { api } from "../api/endpoints";
import type { Role, User } from "../api/types";

const RANK: Record<Role, number> = { viewer: 0, analyst: 1, engineer: 2, admin: 3 };

export function hasRole(user: Pick<User, "role"> | null | undefined, min: Role): boolean {
  if (!user) return false;
  return (RANK[user.role] ?? -1) >= RANK[min];
}

type AuthState =
  | { status: "loading"; user: null }
  | { status: "anonymous"; user: null; expired?: boolean }
  | { status: "authenticated"; user: User };

interface AuthCtx {
  state: AuthState;
  user: User | null;
  login: (username: string, password: string) => Promise<void>;
  /** Adopt a token issued by the single sign-on callback; the user is loaded from /auth/me. */
  acceptToken: (token: string) => void;
  logout: () => void;
}

const Ctx = createContext<AuthCtx | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [state, setState] = useState<AuthState>(() =>
    getToken() ? { status: "loading", user: null } : { status: "anonymous", user: null },
  );

  useEffect(() => {
    setUnauthorizedHandler(() => {
      qc.clear();
      setState({ status: "anonymous", user: null, expired: true });
    });
    return () => setUnauthorizedHandler(null);
  }, [qc]);

  useEffect(() => {
    if (state.status !== "loading") return;
    let alive = true;
    api
      .me()
      .then((user) => alive && setState({ status: "authenticated", user }))
      .catch(() => {
        if (!alive) return;
        setToken(null);
        setState({ status: "anonymous", user: null });
      });
    return () => {
      alive = false;
    };
  }, [state.status]);

  const login = useCallback(
    async (username: string, password: string) => {
      const res = await api.login(username, password);
      setToken(res.access_token);
      qc.clear();
      setState({ status: "authenticated", user: res.user });
    },
    [qc],
  );

  const acceptToken = useCallback(
    (token: string) => {
      setToken(token);
      qc.clear();
      setState({ status: "loading", user: null });
    },
    [qc],
  );

  const logout = useCallback(() => {
    // Forget the notebook-origin cookie too (HttpOnly, so only the API can clear it).
    api.endNotebookSession().catch(() => undefined);
    api.endMlUiSession().catch(() => undefined);
    // End every session of this user server-side (ADR-0039), then, for single sign-on, the provider's session.
    const ended = getToken() ? api.logout().catch(() => null) : Promise.resolve(null);
    void ended.then((res) => {
      setToken(null);
      qc.clear();
      setState({ status: "anonymous", user: null });
      if (res?.end_session_url) window.location.assign(res.end_session_url);
    });
  }, [qc]);

  const value = useMemo<AuthCtx>(
    () => ({ state, user: state.status === "authenticated" ? state.user : null, login, acceptToken, logout }),
    [state, login, acceptToken, logout],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAuth(): AuthCtx {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}

/** The signed-in user; only call inside the authenticated shell. */
export function useUser(): User {
  const { user } = useAuth();
  if (!user) throw new Error("No authenticated user");
  return user;
}

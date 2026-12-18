import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo } from "react";
import { useLocation } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import { useUser } from "../lib/auth";
import { goTo } from "../lib/navigate";
import { Card, Skeleton } from "../components/ui";

/** OAuth consent for an MCP client (ADR-0051): who is asking, where the answer goes, and Allow or Deny. */
export default function OAuthAuthorizePage() {
  const location = useLocation();
  const me = useUser();
  const params = useMemo(() => Object.fromEntries(new URLSearchParams(location.search)), [location.search]);
  const check = useQuery({ queryKey: ["oauth-check", location.search], queryFn: () => api.oauthCheck(params), retry: false });
  const decide = useMutation({
    mutationFn: (approve: boolean) => api.oauthDecide(params, approve),
    onSuccess: (r) => goTo(r.redirect),
  });
  const errorRedirect = check.data?.error_redirect;
  useEffect(() => {
    if (errorRedirect) goTo(errorRedirect);
  }, [errorRedirect]);

  const req = check.data?.request;
  return (
    <div className="login">
      <Card title="Connect an app to OpenLakehouse" className="oauth-card" testId="oauth-consent">
        {check.isPending && <Skeleton lines={4} />}
        {check.isError && (
          <div className="state state-error" role="alert" data-testid="oauth-error">
            <strong>This connection request can't be used.</strong>
            <div className="muted">{errorMessage(check.error)}</div>
          </div>
        )}
        {errorRedirect && <p className="muted">Returning to the app…</p>}
        {req && (
          <div className="stack">
            <p>
              <strong data-testid="oauth-client-name">{req.client_name}</strong> wants to use the OpenLakehouse MCP
              server as <strong>{me.username}</strong>.
            </p>
            <ul className="muted" data-testid="oauth-details">
              <li>
                It can use the read-only tools your role allows: browse the catalog, read pipeline runs
                {me.role === "viewer" ? "" : ", and run read-only SQL"}. It cannot change anything by itself.
              </li>
              {req.scope.split(" ").includes("mcp:write") && (
                <li data-testid="oauth-write">
                  It can also <strong>ask</strong> for changes (start a pipeline, update table descriptions). Nothing
                  changes until you approve each request on the Assistant page.
                </li>
              )}
              <li>
                {req.kind === "metadata" ? (
                  <>
                    The app is identified by <code data-testid="oauth-client-host">{req.client_host}</code>.
                  </>
                ) : (
                  <span data-testid="oauth-unverified">
                    The app registered itself, so its name is not verified. Only continue if you just started this
                    connection.
                  </span>
                )}
              </li>
              <li>
                After you allow it, you go back to <code data-testid="oauth-redirect-host">{req.redirect_host}</code>.
              </li>
              <li>You can disconnect it at any time in Settings, Connected apps.</li>
            </ul>
            {decide.isError && (
              <div className="state state-error" role="alert">
                {errorMessage(decide.error)}
              </div>
            )}
            <div className="row-wrap">
              <button
                type="button"
                className="btn btn-primary"
                disabled={decide.isPending}
                onClick={() => decide.mutate(true)}
                data-testid="oauth-allow"
              >
                Allow
              </button>
              <button
                type="button"
                className="btn"
                disabled={decide.isPending}
                onClick={() => decide.mutate(false)}
                data-testid="oauth-deny"
              >
                Deny
              </button>
            </div>
          </div>
        )}
      </Card>
    </div>
  );
}

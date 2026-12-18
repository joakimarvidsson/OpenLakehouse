import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import { fmtDate, fmtRelative } from "../lib/format";
import { mcpUrl } from "./ApiTokens";
import { Card, EmptyState, QueryView } from "./ui";

/** Adds this workspace to Claude Code; the first tool call opens the browser to sign in (OAuth, ADR-0051). */
export function claudeMcpOAuthCommand(origin?: string): string {
  return `claude mcp add --transport http openlakehouse ${mcpUrl(origin)}`;
}

/** Settings > Connected apps: AI tools the user signed in to the MCP server, with a way to disconnect them. */
export function ConnectedAppsTab() {
  const qc = useQueryClient();
  const grants = useQuery({ queryKey: ["oauth-grants"], queryFn: api.oauthGrants });
  const revoke = useMutation({
    mutationFn: api.revokeOAuthGrant,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["oauth-grants"] }),
  });
  return (
    <div className="grid-2">
      <Card title="Connected apps" className="span-2-lg" testId="connected-apps">
        {revoke.isError && (
          <div className="banner banner-err" role="alert">
            {errorMessage(revoke.error)}
          </div>
        )}
        <QueryView q={grants}>
          {(list) =>
            list.length === 0 ? (
              <EmptyState title="No connected apps">
                AI tools you sign in to the MCP server appear here, and you can disconnect them at any time.
              </EmptyState>
            ) : (
              <div className="table-scroll">
                <table className="list" data-testid="connected-apps-table">
                  <thead>
                    <tr>
                      <th scope="col">App</th>
                      <th scope="col">Connected</th>
                      <th scope="col">Last used</th>
                      <th scope="col">
                        <span className="sr-only">Actions</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {list.map((g) => (
                      <tr key={g.id} data-testid={`app-row-${g.id}`}>
                        <td>
                          <strong>{g.client_name}</strong>
                          <div className="muted small">{g.client_id}</div>
                        </td>
                        <td>{fmtDate(g.created_at)}</td>
                        <td>{g.last_used_at ? fmtRelative(g.last_used_at) : "never"}</td>
                        <td className="actions">
                          <button
                            type="button"
                            className="btn btn-sm btn-danger"
                            disabled={revoke.isPending}
                            onClick={() => revoke.mutate(g.id)}
                            data-testid={`app-revoke-${g.id}`}
                          >
                            Disconnect
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
          }
        </QueryView>
      </Card>
      <Card title="Connect an AI tool">
        <div className="stack">
          <p className="muted small">
            Add this MCP server to your AI tool. It opens this workspace in your browser, you sign in and allow it, and
            it then works with your role. No token to copy.
          </p>
          <code className="mono small" data-testid="mcp-oauth-url" style={{ wordBreak: "break-all" }}>
            {mcpUrl()}
          </code>
          <p className="muted small">
            In Claude Code (with the workspace's own certificate, first run{" "}
            <span className="mono">export NODE_EXTRA_CA_CERTS=$(./olh tls-ca)</span>):
          </p>
          <code className="mono small" data-testid="mcp-oauth-command" style={{ wordBreak: "break-all" }}>
            {claudeMcpOAuthCommand()}
          </code>
        </div>
      </Card>
    </div>
  );
}

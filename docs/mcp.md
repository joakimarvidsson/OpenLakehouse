# MCP server: connect an AI assistant to the lakehouse

OpenLakehouse exposes a [Model Context Protocol](https://modelcontextprotocol.io) server at
`https://<host>:8444/api/mcp` (ADR-0025). Any MCP client that speaks the Streamable HTTP transport can use it:
Claude Code, Claude Desktop (through `mcp-remote`), Cursor, VS Code, or your own agent built with an MCP SDK.
The server speaks MCP 2026-07-28 (stateless: no handshake, `server/discover`) and the older revisions 2025-11-25,
2025-06-18 and 2025-03-26 on the same URL (ADR-0053), so clients connect with whichever they support.

All tools are **read-only**. The server opens the catalog with the reader principal even for engineers and
admins, so an assistant can explore and query but cannot change data, whatever SQL it writes.

## 1. Choose how the assistant signs in

**Sign in with your account (recommended, ADR-0051).** MCP clients that support OAuth (Claude Code, Cursor, VS Code
and others) need only the server URL. On first use the client opens the workspace in your browser; you sign in
(password or single sign-on), see which app is asking and where you will be sent back, and click **Allow**. The
app then works as you, with your role, and the audit log shows your name. **Settings → Connected apps** lists the
apps you connected and disconnects them; signing out everywhere disconnects all of them.

**Or use an API token (automation, CI, clients without OAuth).**

1. Sign in to the workspace as an engineer or admin.
2. **Settings → API tokens → New service account**, e.g. `claude-assistant`.
3. **Create token** with role **analyst** (lets the assistant run SQL) or **viewer** (metadata only). Set an expiry.
4. Copy the token (`olh_…`). It is shown once, together with a ready-made `claude mcp add` command.

Revoking the token on the same page cuts the assistant off immediately.

## 2. Trust the local CA

The workspace uses a certificate from the local CA that `./olh up` creates (ADR-0024). Clients must trust it:

```bash
./olh tls-ca            # prints the path, e.g. .tls/openlakehouse/ca.crt
```

Node-based clients: `export NODE_EXTRA_CA_CERTS=$(./olh tls-ca)`. Python clients: `export SSL_CERT_FILE=$(./olh tls-ca)`
(or add the CA to your system trust store).

## 3. Add the server to your client

**Claude Code**

```bash
claude mcp add --transport http openlakehouse https://127.0.0.1:8444/api/mcp     # sign in through the browser
claude mcp add --transport http openlakehouse https://127.0.0.1:8444/api/mcp \
  --header "Authorization: Bearer olh_…"                                         # or with an API token
```

**Claude Desktop / other stdio-only clients** (bridge with `mcp-remote`), in the client's MCP config:

```json
{
  "mcpServers": {
    "openlakehouse": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://127.0.0.1:8444/api/mcp", "--header", "Authorization:Bearer ${OLH_TOKEN}"],
      "env": { "OLH_TOKEN": "olh_…", "NODE_EXTRA_CA_CERTS": "/path/to/openlakehouse/.tls/openlakehouse/ca.crt" }
    }
  }
}
```

**Python (official MCP SDK)**

```python
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

async with httpx.AsyncClient(headers={"Authorization": "Bearer olh_…"}, verify=".tls/openlakehouse/ca.crt") as hc:
    async with streamable_http_client("https://127.0.0.1:8444/api/mcp", http_client=hc) as (r, w, *_):
        async with ClientSession(r, w) as s:
            await s.initialize()
            print(
                await s.call_tool("run_sql", {"sql": "SELECT count(*) FROM lakehouse.gld_markets.fct_daily_features"})
            )
```

## Tools

| Tool | Minimum role | What it does |
|---|---|---|
| `list_namespaces` | viewer | Namespaces with their medallion layer |
| `list_tables` | viewer | Tables in a namespace |
| `describe_table` | viewer | Schema, partitioning, properties, snapshots |
| `search_catalog` | viewer | Find namespaces, tables and columns by name |
| `table_quality` | viewer | Latest data-quality results |
| `list_quality_issues` | viewer | Checks whose latest result did not pass, across all tables (ADR-0066) |
| `table_lineage` | viewer | Upstream and downstream lineage |
| `search_rows` | analyst | Rows of a table whose text is closest to a question in meaning, for tables made searchable (ADR-0099) |
| `list_metrics` | viewer | The defined metrics: calculation, table, time column and dimensions (ADR-0096) |
| `query_metric` | analyst | The values of a metric by dimension, time step, period and filter, with the SQL that gave them |
| `explain_metric_change` | analyst | Which groups made a metric change from one period to another, with a summary in words (ADR-0104) |
| `find_checked_queries` | analyst | Queries that an engineer confirmed for a question, the closest first (ADR-0113) |
| `review_metrics` | analyst | How all metrics did in the last complete period, the unusual ones first, with a summary in words (ADR-0108) |
| `whats_new` | analyst | The newest values of the numbers that people follow in the loaded data, the most unusual first, such as "the highest since Mar 1995" (ADR-0160) |
| `forecast_metric` | analyst | What a metric will probably be in the coming periods, with a range and how far off such forecasts were (ADR-0109) |
| `forecast_series` | analyst | What the values of a query will probably be next, for any table with dates, with a range and how far off such forecasts were (ADR-0165) |
| `column_lineage` | viewer | The columns a column is computed from and those computed from it, through all SQL models (ADR-0095) |
| `table_usage` | viewer | SQL models, dashboards, saved queries (analysts) and pipelines that read a table or column |
| `list_files` | engineer | Uploaded files that can be loaded: path, size, time and format, never the contents (ADR-0102) |
| `list_pipelines` | viewer | Pipelines, steps, parameters, last run |
| `list_runs` | viewer | Recent pipeline runs |
| `list_failing_pipelines` | viewer | Pipelines whose latest finished run failed, with error and explanation (ADR-0072) |
| `find_tables` | viewer | Tables ranked by meaning and by shared words (words alone without the local embedding model). `not_loaded_yet` names pipelines that would load such data, but have not run; `search_catalog` does the same |
| `get_run` | viewer | One run: steps, error and its last log lines |
| `list_dashboards` | viewer | Dashboards with id, name, project, and whether you may change them (ADR-0062) |
| `get_dashboard` | viewer | One dashboard: each widget's title, SQL and chart settings, no results (ADR-0062) |
| `list_models` | viewer | SQL models by project: table, output columns, data tests, SQL |
| `list_trained_models` | viewer | Machine learning models: what each predicts, its inputs, how good it was and its last check (ADR-0180) |
| `ask_model` | analyst | What a trained model says about one case, from what is known about it (ADR-0180) |
| `get_project_files` | analyst | The SQL models, dashboards and notebooks of a project as text files (ADR-0090) |
| `model_history` | engineer | Changes to one SQL model, with its SQL before each change (ADR-0084) |
| `profile_table` | analyst | Column statistics (nulls, distinct, min, max, mean) |
| `preview_table` | analyst | First rows of a table |
| `run_sql` | analyst | One read-only DuckDB statement (`lakehouse.<ns>.<table>`). `note` says when a join compares different codes (ADR-0134) or joins the rows of every year (ADR-0139) |

`tools/list` shows only the tools the token's role may call.

## Resources and prompts

Catalog metadata is also published as read-only **resources**, so a client can attach a table's schema or lineage
as context without a tool call. Each read is the matching tool call underneath, with the same role check and
audit entry.

| URI | Content |
|---|---|
| `olh://namespaces` | Namespaces with their medallion layer (`list_namespaces`) |
| `olh://pipelines` | Pipelines, steps and last runs (`list_pipelines`) |
| `olh://namespaces/{namespace}/tables` | Tables in a namespace (`list_tables`) |
| `olh://tables/{namespace}/{table}` | Schema, partitioning, snapshots (`describe_table`) |
| `olh://tables/{namespace}/{table}/lineage` | Upstream and downstream lineage (`table_lineage`) |

**Prompts** start common tasks: `explore_table` (viewer; arguments `namespace`, `table`) explains what a table
holds, how fresh it is, its quality checks and lineage; `answer_with_sql` (analyst; argument `question`) finds Gold
tables and answers a question with one read-only query. Resource subscriptions are not offered.

## Requesting changes (opt-in)

With `OLH_MCP_WRITE_TOOLS=true` (ADR-0052), people connected through OAuth can also allow an app to **request**
changes (scope `mcp:write`, shown on the consent page):

| Tool | Role | What it does |
|---|---|---|
| `request_pipeline_run` | engineer | Files a request to start a pipeline with parameters, with a reason |
| `request_table_docs` | engineer | Files a request to set a table description and/or column descriptions |
| `request_column_changes` | engineer | Files a request to add, rename, widen or drop columns of a table; you see what uses them (ADR-0094) |
| `request_metric` | engineer | Files a request to define a metric or change one; you see the difference and the dashboards that show it (ADR-0096) |
| `request_schedule` | engineer | Files a request to schedule a pipeline on a cron expression (ADR-0054) |
| `request_model_tests` | engineer | Files a request to add data tests to a SQL model (ADR-0054) |
| `request_sql_model` | engineer | Files a request to create a SQL model in a project (ADR-0060) |
| `request_model_edit` | engineer | Files a request to change the SQL of an existing SQL model; you approve the diff (ADR-0074) |
| `request_dashboard` | engineer | Files a request to create a dashboard of 1 to 6 widgets; runs each query once to check it (ADR-0060) |
| `request_project_changes` | engineer | Files a request to change or add several SQL models, dashboards and notebooks at once, as files; you approve the diffs (ADR-0090) |
| `get_request` | viewer | Status of a request: pending, approved (with the result, e.g. a run id), rejected, failed, expired |

Nothing changes when the tool is called. The request appears on the **Assistant** page under **Requests from
connected apps**; approving it runs the change as you, with your current role, through the same route the UI uses.
Requests expire after 24 hours (`OLH_MCP_REQUEST_TTL_HOURS`). API tokens never get these tools.

### Work on a project with a coding agent

A coding agent connected this way can work on a whole project, for example: "Add a weekly average to the daily prices model and show it on
the Prices dashboard." It reads the files with `get_project_files`, tries its SQL with `run_sql`, and sends the files it changed with
`request_project_changes`. On the Assistant page you see what is new or changed, what a removed column would break, and each
file as a diff. The number beside **Assistant** in the menu says how many requests wait for you. **Approve** saves all of it or nothing. Nothing is deleted, no table is built and no notebook runs. **Build now** then builds the changed models and what depends on them;
the agent can also request that run. To go back, use the
history of each model, dashboard and notebook. Read the code of a notebook before you run it.

When you approve a pipeline run, you can tick **Always allow** (ADR-0056). The same app connection may then start
that exact run, with the same pipeline and parameters, without asking, at most 6 times an hour. Every other request
still waits for you. **Settings → Connected apps** lists these rules and removes them, and disconnecting the app
ends them.

## Security notes

- Every request needs a bearer token: an OAuth access token from the sign-in above, an API token, or a session token.
- OAuth (ADR-0051): the workspace is the authorization server. Discovery starts from the 401's
  `WWW-Authenticate` (`resource_metadata`), then `/.well-known/oauth-protected-resource/api/mcp` and
  `/.well-known/oauth-authorization-server`. Clients identify themselves with a Client ID Metadata Document (an
  HTTPS URL) or Dynamic Client Registration; PKCE S256 is required. Access tokens last an hour, are bound to this
  server's `/api/mcp` URL and are refused by the rest of the API; refresh tokens rotate and a replayed one
  disconnects the app. Settings: `OLH_PUBLIC_URL` (the workspace URL clients see; default: from each request),
  `OLH_MCP_OAUTH_ENABLED`, `OLH_MCP_OAUTH_CLIENT_HOSTS` (accept metadata documents only from these hosts),
  `OLH_MCP_OAUTH_REGISTRATION_ENABLED`, `OLH_MCP_OAUTH_ACCESS_TTL_S`, `OLH_MCP_OAUTH_REFRESH_TTL_DAYS`.
- Writes, DDL, `COPY`, `ATTACH`, `INSTALL`/`LOAD` and file or network table functions are rejected by the SQL guard;
  the reader catalog would refuse a commit anyway.
- Every tool call is in the audit log (`mcp.tool`; rejected SQL also as `mcp.sql`), and SQL appears in the query
  history under the token's service account.
- Requests from web pages (with an `Origin` header) are refused unless the origin is listed in
  `OLH_MCP_ALLOWED_ORIGINS`.
- Disable the server with `OLH_MCP_ENABLED=false`.
- Query results go to whichever model the client uses. If that is a hosted model, the rows you query leave this
  machine. Use a viewer token, or a local model, for data that must stay local.

# 0086. Restricted schemas

- Status: Accepted
- Date: 2026-12-25
- Refines: ADR-0014 (access enforced by the catalog), ADR-0035 (per-user principals), ADR-0020 (dashboards)

## Context
Every user who can sign in could read every table. Data such as salaries could not be kept in the lakehouse without showing it to all
viewers and analysts. Hiding it only in the web app or in our SQL service would not be security: Trino, Spark and direct catalog clients
would still read it.

## Decision
- An admin restricts a **schema**. Only engineers and admins can then read its tables, in every environment.
- **Polaris enforces it.** Polaris has grants but no denials. While a schema is restricted, the readers' catalog role loses its table
  privileges on the whole catalog and gets them on each other schema instead. Without restrictions nothing differs from before.
- **Mistakes hide data.** A new schema is not readable by readers until it gets its grants: at once when it is made in the workspace,
  otherwise within a minute. Grants are changed in an order that never shows more in between.
- The API says whether a restriction is really in force, read from Polaris, and tries again every minute when it is not.
- **Stored results are not a way around it.** Dashboards share results between users. While a schema is restricted, viewers and analysts get
  their own results, computed with a reader's rights.
- The assistant and connected apps always read as a reader (ADR-0025), so they never see restricted tables, also when an engineer asks.

## Consequences
- To share part of a restricted table, an engineer builds a table in another schema with a SQL model, without the private columns or rows.
  Row filters and column masks per user are still not supported: Polaris hands out credentials for whole tables.
- Still visible to everyone: names of schemas, names of tables in lineage and run details, counts and error messages of pipeline runs and
  data tests, and tables that engineers derive from restricted ones.
- Table credentials handed out before a restriction stay valid for up to an hour. The workspace drops its own at once.
- With restrictions, a dashboard refresh by an engineer runs each query twice.
- **Rollback:** remove the restrictions. An older version of OpenLakehouse does not know them and lets readers read everything again when it
  starts, so move restricted data elsewhere before downgrading.

## Alternatives
- Checks in our SQL service: rejected, other engines go around them.
- Grants per table: a new table in a partly restricted schema would need its own grant before anyone could read it.
- A separate catalog for private data: strong, but the same SQL would no longer work in every environment (ADR-0034).

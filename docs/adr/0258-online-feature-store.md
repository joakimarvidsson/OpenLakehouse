# 0258. An online feature store

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0033 (feature views), ADR-0036 (model serving)

## Context
A model that learned from a training set needs the same features when it has to answer. ADR-0033 left that open: "There is no online store". A lookup read the table of the training set, which is as old as its last build, and opening Iceberg files for one entity takes a tenth of a second or more.

## Decision
1. **The newest values live in the control-plane database.** `online_features` has one row for each view and entity, with the event time and the values. PostgreSQL is there in every installation, so there is no new service, dependency or licence.
2. **`publish_features` fills it.** It takes the newest row of each entity whose values can be used now, by the rule of training sets: event time plus delay has passed. A test compares it with a training set at the same moment. It writes only what changed, in one transaction, so a reader never sees half of it. As a pipeline it has schedules, triggers, retries and logs.
3. **The time to live is applied when a value is read.** When the pipeline stops running, old values run out by themselves.
4. **The names are those of a training set**, `<view>__<feature>`. `predict` with `lookup.online` reads the views from the names of the model's inputs. A model that did not learn from feature views is refused.
5. **The copy opens nothing.** Each request loads the source table of each view from the catalog as the caller. Who cannot read the table does not get the copy. This costs a request to the catalog, and we keep it.
6. **A changed definition takes a view offline.** The old values would have the wrong names or the wrong rule.
7. **At most 200,000 entities for each view.** The control-plane database also holds users, runs and dashboards.

## Checked
On 2026-12-28 with PostgreSQL and 200,000 entities of ten features: 10 seconds for the first write, 2.5 seconds when nothing changed, 0.6 ms (median) for one entity and 13 ms for 500. That is the read alone, without HTTP and the check of access.

## Consequences
- The values are as fresh as the last run. `published_at` says when that was.
- A value whose delay ends between two runs comes with the next run.
- It has the newest values only. What was known at another time comes from `/features/views/<name>/values`.
- **Rollback:** `alembic downgrade d4f6a8c0e2b1` drops the table and three columns, and then the version before. Everything in them comes from Iceberg.

## Alternatives considered
- Redis or Valkey: faster for millions of entities, and one more service to run, back up and secure.
- Feast: a second registry of feature views beside ours, with its own idea of access.
- A cache in the memory of the API: gone after each restart, and different in each process.

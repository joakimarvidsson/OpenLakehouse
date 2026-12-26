# 0128. A list of the real data, to load with one click

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 to ADR-0127 (real data sources), ADR-0124 (offering missing data)

## Context
Eleven pipelines load real data, but a new installation is empty. Somebody who does not know the names of the pipelines finds neither the data nor the ready-made
dashboards: they are on three pages, and a dashboard says only in its description which pipeline it needs.

## Decision
- **One list, on the home page and on the page of the pipelines**: each source with what became of it (loaded, loading, failed, not loaded), a button to load it, and a
  button that opens its dashboard. On the home page it goes away once everything is loaded.
- **"Load all" starts what is missing.** The runs queue, and `OLH_MAX_CONCURRENT_RUNS` of them run at a time.
- **Data with terms is never part of "Load all".** Whoever loads Numerai's data agrees to Numerai's terms, so that is a click of its own next to a link to them. A
  pipeline names them in its new field `terms`.
- **What cannot run says why.** The SEC wants a contact, so the list shows which setting is missing, and has no button that fails.
- **A source is loaded when its Gold tables exist**, not when a run succeeded once. Somebody may have deleted them.
- **Each source has a question that its data answers**, in the new field `example`. A new conversation with the assistant offers those of the loaded sources, so that
  nobody has to guess what can be asked.
- **`GET /pipelines/sources`** is new and only reads. Loading is a normal run of the pipeline, for engineers, with its entry in the audit log.

## Alternatives
- Load everything at the installation: rejected in ADR-0124, because it contacts services that nobody asked for.
- A page of its own: one more entry in a menu that has fourteen.

## Consequences
- A plugin with `topics` is on the list without further work.
- **Rollback:** revert the change. Nothing is stored.

# 0124. The assistant offers to load data that is missing

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0045 (workspace agent), ADR-0049 (search by meaning), ADR-0115 to ADR-0123 (real data sources)

## Context
Nine pipelines load real data, but a new installation has none of it until somebody runs them. Whoever asks the assistant what a government bond pays gets the true and
useless answer that there is no such data, although the pipeline that loads it is installed.

## Decision
- **A pipeline names its topics**, the words people use for its data, such as "interest rate" and "treasury yield". This is a new optional field of the plugin contract.
- **A search says what is not loaded yet.** `find_tables` and `search_catalog` add `not_loaded_yet` with the pipeline, what it loads and the tables it would build, when the
  search or the question names one of its topics and none of its Gold tables exists. Connected apps get the same.
- **The assistant then proposes the run** to an engineer, who starts it with one click. It tells everybody else which pipeline an engineer can run. Nothing starts by itself.
- **The assistant is told once more when it gives up** (1.21.0). A small model sometimes answers without a search that it has no such data, or names the pipeline and
  proposes nothing. It then gets the hint, or the request to propose the run, one time.
- **The platform proposes the run when the model only talks about it** (1.22.0). If the model did no more than search, and still only names the pipeline, the proposal is added for it.
  The user approves it or not, as with any other proposal. A question that names the pipeline itself is left alone.
- **It also proposes the run when the model does not even name the pipeline** (1.25.0), to those who can start it. The answer of the model stays, with one sentence about the
  pipeline after it, because the question may be about something else. Before, that sentence sent people to the page Pipelines.
- **Plain words are compared, no model is asked.** It costs nothing, works without an embedding model, and a test shows which question finds which pipeline.
- **Two evaluation cases** with three wordings each check it on a real model: one that has to propose the run without stating a number, and one for an analyst.

## Alternatives
- Load everything at the installation: it takes minutes, contacts eight services that nobody asked for, and the SEC wants a contact first.
- Compare the meaning of the question with the description of each pipeline: "gold tables" is close to the price of gold.
- List all pipelines in the instructions of the model: longer instructions for every question, which a small local model pays for in seconds.

## Consequences
- A pipeline without topics is never offered. A topic that is too common, such as "price", would offer it too often, so the tests also have questions without a hint.
- When the tables exist, but the user may not read them, there is no hint.
- **Rollback:** revert the change. Nothing is stored.

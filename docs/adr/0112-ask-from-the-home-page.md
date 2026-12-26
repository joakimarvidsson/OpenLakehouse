# 0112. Ask the assistant from the Home page

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0045 (workspace agent), ADR-0111 (goals on metrics)

## Context
The Home page began with the health of the services. Somebody who wants to know something about the data had to know that there is an assistant and what
to ask it.

## Decision
- The Home page begins with a question box and a few questions that fit: about unusual metrics and goals only when there are some and the person may
  query data. It is not shown when no assistant is configured.
- A question from there is sent at once. It travels with the navigation inside the app and not in the address, so a link from elsewhere can still only fill
  in a question, never ask it in the user's name.
- A card shows up to four goals and whether they will be reached.

## Consequences
- The Home page runs one query per goal shown, with the reader's own access. The result is kept for five minutes.
- **Rollback:** revert the change. Nothing is stored.

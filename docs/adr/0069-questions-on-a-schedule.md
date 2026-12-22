# 0069. Questions the assistant answers on a schedule

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0045 (workspace agent), ADR-0047 (saved conversations)

## Context
The assistant only worked when somebody asked. Much of what people ask is the same every morning: did the pipelines run,
are any checks failing, what changed. On a CPU an answer also takes minutes, so it is better to have it ready.

## Decision
- A person schedules a question on the Assistant page (`/assistant/tasks`), with a cron expression and a time zone. The page
  offers every day, Monday to Friday, or every Monday at a time.
- The scheduler tick queues due questions on one worker thread. That leaves one of the two model slots for people.
- Each run starts from the question alone, as its owner with the role they have then. A disabled account is skipped.
- The answers go to one saved conversation, which only its owner can read. The agent keeps its limits: it only reads, and
  what it suggests waits there as a proposal for its owner to approve.
- At most once an hour and 10 questions per person. A question still being answered is not queued again. One missed while the
  platform was down is asked once when it is back.
- Only a signed-in person can create one, not a token or a connected app, so that no program can plant questions.
- An error shows next to the question, and is audited.

## Consequences
- There are no notifications yet; the answers wait on the Assistant page.
- With an opted-in cloud fallback, scheduled questions use its free daily limit. The rules for what is sent do not change.
- Rolling back: the migration only adds the table `agent_tasks`, and its downgrade drops it.

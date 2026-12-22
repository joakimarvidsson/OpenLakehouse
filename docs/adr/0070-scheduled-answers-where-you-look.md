# 0070. Scheduled answers on the home page, and schedules the assistant suggests

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0069 (questions on a schedule), ADR-0065 (what the agent proposes)

## Context
The answers to scheduled questions waited on the Assistant page, where people only look when they have a question. And
someone who told the assistant "tell me every morning which checks fail" was not offered a schedule.

## Decision
- The home page shows the newest answer to each scheduled question, newest first and at most five, or its error, with a link
  to the conversation. The card is hidden for people without any.
- `GET /assistant/tasks` returns `last_answer`: the first 600 characters of the newest answer to the scheduled question
  itself, not to what its owner asked later in the same conversation.
- The agent has the tool `propose_question_schedule` (viewers and above). It is checked like the form, and creates nothing
  until the user clicks. The model does not know the user's time zone, so without one the page uses the browser's.
- New eval case `ask_daily`, which makes 26.

## Consequences
- One more tool in the instructions of every turn, which costs a local model a little reading time.
- Still no e-mail or chat notifications; that needs a decision about where answers with data may be sent.

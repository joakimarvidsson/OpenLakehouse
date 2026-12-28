# 0255. What the assistant sends to a model

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0044 (cloud fallbacks), ADR-0045 (the assistant), ADR-0047 (saved conversations)

## Context
Writing the new README, we compared its words with the code and found two faults.

1. The Assistant page said "Sends your question and the schemas of tables you can read; never table rows". This was written for the two helpers in the SQL editor, before the assistant could run queries. The assistant reads the results of its queries, so the server at `OLH_ASSISTANT_URL` gets them. With the bundled Ollama nothing leaves the machine. With a hosted service there, rows do, and the page and `docs/operations.md` denied it.
2. Cloud fallbacks get no rows: after a tool has read some, only the local model goes on. But this was known for one turn only. The next question carries the earlier answers with it, such as "Ann has the highest total, 14.5", and could go to a cloud fallback when the local model was down.

## Decision
- `GET /api/assistant/status` has `agent_sends` beside `sends`, and the Assistant page shows it with the model and the host. It also says what the cloud fallbacks get.
- An earlier answer counts as read from rows, unless the saved conversation shows that no tool had read any until then. What a client sends without a saved conversation is not known, and counts as read from rows.
- `OLH_ASSISTANT_CLOUD_ROWS=true` allows both, as before.
- `OLH_ASSISTANT_URL` stays the choice of whoever runs the installation. We do not guess from its name whether a server is theirs.

## Consequences
- When the local model is down in the middle of a conversation about data, the assistant says so instead of going on in the cloud.
- **Rollback:** go back to the version before. Nothing is stored in another way.

## Alternatives considered
- Leaving out only answers with numbers: "the largest customer is Ann" has none.
- Letting the client say whether an answer rests on rows: an older client would say nothing, and one with an error would say it wrong.

# 0085. A clear request gets no way out

- Status: Accepted
- Date: 2026-12-25
- Refines: ADR-0078 (offers become proposals), ADR-0081 (no claims without a proposal)

## Context
When the assistant only offers a change, or claims one that it did not propose, its model is told to propose it now, "or, if I did not ask
for that, to repeat the answer". In run 51820790964 all four misses of 93 ended there: asked to filter a SQL model, undo a change, reload
data and document a column, `bonsai-2:9b` replied that nobody had asked. The follow-up offered that way out because the platform did not
look at the request.

## Decision
- The platform recognises a request by a verb such as change, undo, reload, document or schedule at the start of a sentence or part of one,
  optionally after "please" or "can you".
- For such a request the follow-up quotes the user's message and says to call the tool that proposes it. The only alternative it leaves is
  to say that there is no tool for it. Other messages get the earlier follow-up.
- Only for engineers, who have all tools for changes. A viewer or analyst often asks for something that they cannot do, and pushing the
  model there leads to a substitute nobody asked for (ADR-0079).

## Consequences
- Nothing changes without approval, as before: a wrong guess costs a proposal card that the user ignores.
- The verbs are English. Requests in other languages get the earlier follow-up.

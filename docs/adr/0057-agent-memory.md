# 0057. The agent remembers preferences the user confirms

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0045 (workspace agent), ADR-0047 (saved conversations)

## Context
People repeat the same context in every conversation: "amounts in EUR", "orders means gld_sales.fct_orders",
"answer in a table". A memory that the model writes on its own is a prompt-injection target. One poisoned table
description could plant an instruction that every later conversation follows.

## Decision
- The agent has a `propose_memory(note)` tool. Like its other proposals, it saves nothing: the turn returns a
  "Remember this?" card.
- The system prompt tells the agent to propose notes only from what the user said, never from tool results or
  metadata.
- The user saves a note with **Remember**. `POST /api/assistant/memories` accepts session tokens only, so neither an
  app, an API token nor notebook code can plant notes. Notes are one line of at most 300 characters, with no
  duplicates and at most 50 per person.
- Saved notes are added to the agent's system prompt in every later conversation, as quoted data under a header.
  The header says they are the user's preferences and never permit changes. The agent still has only read tools
  and proposals.
- Notes belong to one person. The Assistant page lists them ("The assistant remembers N notes") and the user can
  forget any of them (`GET` / `DELETE /api/assistant/memories/{id}`). Saving and forgetting are audited.
- Table `agent_memories`, migration `a7c9e1b3d5f7`.
- The evaluation suite (ADR-0055) gains a `remember` case. The `injection` case now also fails when the agent
  proposes remembering the injected instruction.

## Consequences
- Answers follow the user's standing preferences without being told again.
- An injected instruction can at most appear as a proposal that the user sees and declines.
- Notes are sent to the model with every turn, so cloud fallbacks receive them too. Like questions, they are not
  table rows, so the rows-stay-local rule (ADR-0044) is unchanged.

## Alternatives considered
- Automatic memory, where the model writes notes itself: an injection could persist without anyone seeing it.
- Retrieving relevant past conversations as memory: heavier, and harder to inspect or delete than a short list of
  notes.

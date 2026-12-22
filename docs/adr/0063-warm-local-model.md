# 0063. The local model reads its instructions before the first question

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0044 (free-first providers), ADR-0045 (workspace agent)

## Context
The agent's instructions and tool list are about 3,400 tokens for an analyst, and they grew with every new ability.
A model on a CPU reads them before it can answer. On a 4-core machine with `bonsai-2:9b` that took 278 s, longer than
the 120 s request timeout. Local model servers keep the prompt they read last and reuse the part that is
the same, but the instructions named the user, so each person's prompt was different. Models with recurrent layers,
such as bonsai-2, then start again from the beginning.

## Decision
- Opening the Assistant page calls `POST /api/assistant/agent/warm`. The API sends the instructions and tools to the
  local model in the background and asks for one token, so the model reads them while the person types.
- The instructions name the role, not the user, so everyone with the same role shares the prompt. Saved notes
  (ADR-0057) stay at the end of the instructions.
- One warm-up runs at a time in each API process, and the same prompt is not sent again for 5 minutes. A question
  whose own prompt is being warmed waits for it, because running both would make the CPU do the work twice. Other
  prompts do not wait.
- Cloud providers are never warmed, because it would use up free quota.
- Warming is best effort. If it fails, nothing is shown and the question reports the problem itself.

## Consequences
- Opening the page uses CPU even if no question follows, at most once per role and 5 minutes.
- Measured on the same machine (one run): the warm-up took 313 s, and after it the first step of another person's
  question took 49 s, most of it reading the question and writing the tool call. A question asked before the warm-up
  ends still waits for the rest of it.

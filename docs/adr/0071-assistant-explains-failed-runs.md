# 0071. The assistant explains failed runs without being asked

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0045 (the workspace agent), ADR-0069 (work in the background)

## Context
A pipeline that fails at night is found in the morning, and then someone has to read its log. The assistant can already do that
("Ask the assistant why"), but only once a person asks, and a local model on a CPU then takes minutes.

## Decision
- When a run fails and has no retry left, the scheduler has the assistant look at the run and its log. The answer is shown on
  the run's page, with the name of the model and a note that it can be wrong. API clients and agents get it as `explanation`.
- Runs that someone started by hand are left out: that person sees them fail and can ask. Their automatic retries are included.
- Everyone who can see the run can read the explanation, so the agent works as a viewer. It cannot read table rows, has nobody's
  notes, and cannot propose changes.
- Only the local model is used, even when cloud fallbacks are set up: nobody asked for this, so it must not cost money or send logs away.
- The same pipeline failing with the same error (numbers and ids aside) reuses the explanation for a day. At most 20 are written a
  day, one at a time, on the worker thread of the scheduled questions. Failures older than an hour are skipped.
- `OLH_ASSISTANT_EXPLAIN_FAILURES=false` turns it off.

## Consequences
- A failure costs some minutes of local model time, and a question asked meanwhile can be slower.
- Log lines can hold text from outside (a source's error message), which can mislead the model. It has no tool that changes
  anything, and its answer is shown as plain text.
- If the model is down, the run gets no explanation and is not tried again; the link to ask the assistant stays.

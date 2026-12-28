# 0230. Ask a local model again when it stopped

- Status: Accepted
- Date: 2026-12-28
- Refines: ADR-0044 (chain of models), ADR-0062 (long answers of local models)

## Context
The process with a local model can end in the middle of an answer, most often because the memory of the machine ran out for a moment. Its server then answers "unexpected EOF" and starts a new process for the next request. An answer has several steps, and on a machine without a graphics card they take minutes. All of them were lost, and the person saw only the error of the server.

## Decision
- When the local server says that the model's process ended, or the connection ends without an answer, the same request is sent once more after three seconds.
- When it happens again, the next model in the chain is tried as before. If there is none, the message says that most often the model needs more memory than is free, and what to do.
- Other errors, an unreachable server and a time limit are not tried again.

## Consequences
- The new process has to read the conversation again, which can take minutes. That is still less than all steps again.
- Nothing is done twice: a request to the model has no effects, and tools run only after its answer.

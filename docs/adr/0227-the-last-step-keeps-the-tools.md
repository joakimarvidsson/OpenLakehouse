# 0227. The last step keeps the tools

- Status: Accepted
- Date: 2026-12-27
- Refines: ADR-0076 (the same call again and again) and ADR-0219 (fewer tools for a question)

## Context
At the last step, or when a model was stuck, the assistant asked for an answer and offered no tools. The tools stand at the start of the prompt. Without them no part of the prompt is the same as before, so a local model reads all of it again. On a machine without a graphics card a question about football teams took 14 minutes for that one step (11,593 tokens at 12 per second), after steps of one to two minutes, and ran into the time limit.

## Decision
The tools stay in the request, and the last message says to call no tool and to answer. A tool call that comes anyway is not run: the model is then asked once more without tools, as before.

## Consequences
The last step reads only the new message. A model that calls a tool against the instruction costs one short reply more. Models in the cloud keep their prompt cache as well.

## Alternatives considered
`tool_choice: none`: some servers leave the tools out of the prompt then, which is the same problem.

# 0219. The assistant reads the tools for drafts when they are needed

- Status: Accepted
- Date: 2026-12-27
- Refines: ADR-0063 (the local model is warmed), ADR-0076 (rules only for tools that are offered)

## Context
Before a local model answers, it reads the instructions and the descriptions of all its tools. For an engineer that was 6,300 tokens. On four CPU cores this took 11 minutes after each restart of the model, and again whenever the model had been unloaded. Almost half of that text describes how to draft dashboards, notebooks, SQL models, tests, descriptions and schedules. Most questions need none of it.

## Decision
- The tools for drafts, and the rules that name them, are offered when the words of the conversation speak of making, changing or scheduling something, as is already done for metrics, files, training and other tools.
- Otherwise the model gets one small tool, `drafting_tools`. Calling it brings the tools for drafts, so a wish in other words or in another language is not lost.
- A question about where people or goods come from no longer brings the tool for the lineage of columns. Any other tool in the prompt makes a local model read all of it again.
- They also come when the model reads one SQL model, offers a draft, or claims to have changed something.
- The prompt that is read ahead (ADR-0063) is the short one.

## Consequences
- The prompt of a question went from 6,300 to 3,650 tokens, and the wait without a graphics card shrinks with it. There is more room for table descriptions and results.
- A request for a draft is read from the start by a local model, because its prompt differs from the one that was read ahead.
- Of the evaluation questions that ask for a draft, all bring the tools by their words. Of the others, fewer than one in six does.

## Alternatives considered
- Keeping the model's state on disk: Ollama does so only for its MLX engine on Apple computers.
- Always only `drafting_tools`: a small model would need one more step for each draft, and can forget to take it.
- Shorter descriptions of all tools: they were lengthened over time because small models made mistakes without them.

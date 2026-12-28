# 0233. A question in two parts gets an answer to both

- Status: Accepted
- Date: 2026-12-28
- Refines: ADR-0078 (an offer to propose becomes a proposal)

## Context
"Is it getting more dangerous to drive in America, and which state is the worst?" got the right state from the small model, and then: "Would you like me to analyze the trend over time to see if driving safety is getting worse?" The user had asked exactly that. On a machine without a graphics card each round takes minutes, so an offer costs more than the work.

## Decision
- When a question has two parts or more, and the answer ends with an offer to look something up, or with "I would need to query", and that sentence shares two words with the question, the model is told once: you left this part open, look it up now, then answer all of it.
- An offer to do something else is a courtesy and stays, and so is every offer after a question in one part.

## Consequences
- One or two more steps for such a question, and only then. In 67 answers recorded in the evaluations the check found nothing to complain about.
- It works on the words of the question, in English like the other checks of answers.

## Alternatives considered
- One more rule in the instructions: the small model has many already, and forgets this kind.
- Splitting the question first: a call to the model for each question, for a problem that few have.

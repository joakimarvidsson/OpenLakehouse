# 0169. Numbers the assistant works out are worked out again

- Status: Accepted
- Date: 2026-12-27
- Refines: ADR-0067 (numbers must be looked up)

## Context
Asked by how much the grants of the US government changed, a small local model looked up both years, gave them to the cent, and said that the difference was $32,973,338,021.47. It is
$33,023,338,021.47. Language models do sums by feel. ADR-0067 could only say "this number was not looked up", for right and wrong sums alike, and each such question costs a small model on a CPU
minutes.

## Decision
- Code works out what an answer may have worked out: for every number that no tool returned, the difference, sum and ratio of any two looked-up numbers in the same answer, and for a percentage their
  change and share. It uses the values as the tool gave them, not as the answer rounded them.
- **A right result is accepted.** The model is not asked again, and the reader gets no warning.
- **A result that is nearly right**, at most 0.5% off, is a wrong sum. The model gets the right one and writes its answer again, also when it had no steps left. If it still says the wrong number, the
  warning to the reader has the right one.
- **Anything else** stays what it was: a number that was not looked up.
- Numbers of fewer than three digits, such as "40%", are not accepted this way, because some pair always gives something close. For the same reason nothing is worked out from an answer with more than
  12 numbers, and years are not amounts.

## Alternatives
- A calculator as a tool: a small model that thinks that it can do the sum does not call it, and it has SQL already.
- Only stronger instructions: there is one, "every number must come from a tool result".

## Consequences
- Averages, totals of more than two rows and growth over many years are not worked out, so they still get the warning.
- An invented number can be close to a result by chance. Then the model is told the right sum, which does no harm.
- **Rollback:** go back to the version before. Nothing is stored in another form.

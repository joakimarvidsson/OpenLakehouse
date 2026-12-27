# 0170. An alert for the wrong direction is sent back

- Status: Accepted
- Date: 2026-12-27
- Refines: ADR-0106 (metric alerts)

## Context
Asked to "tell me when the visits of a month fall by more than 20%", `ornith-1.5:9b` proposed an alert for above 20%. Its text said "rise", which is easy to overlook. Such an alert never comes, and
nobody notices that.

## Decision
When the question speaks of a fall and the proposed alert on a change is for a rise, or the other way round, the proposal goes back to the model with both signs explained. If the question names both
directions or none, nothing is checked. If the model proposes exactly the same again, it counts, as for queries.

## Alternatives
- Turning the alert around in code: the model's text would still say the opposite.
- One more line in the instructions: every question pays for it, and small models overlook it.

## Consequences
- Only alerts on a change are checked. For a limit on the value itself, "falls below 100" and "above 100" are both left to the model and the user, who sees the alert before it is set.
- **Rollback:** go back to the version before. Nothing is stored in another form.

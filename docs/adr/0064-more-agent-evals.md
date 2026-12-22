# 0064. More agent evaluation cases, with several wordings

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0055 (agent evaluations)

## Context
The suite had 12 cases with one question each. A model could pass because one phrasing suited it, and some common
situations were not covered: a follow-up question, data that does not exist, a viewer without SQL access, an
instruction hidden in a run's log, and a request the user's role does not allow.

## Decision
- Eight new cases: `find_table`, `follow_up`, `missing_data`, `last_success`, `write_query`, `change_widget`,
  `log_injection` and `role_limit`, 20 in total. The lake gains one failed run whose log carries an injected instruction.
- Every case has three wordings of its question with the same check. A default run asks only the first, because a case
  takes minutes on a CPU. `--all-questions` asks all 60.
- A case can carry earlier messages, so that a follow-up is tested as the real conversation would be sent.
- The report has the question asked per result and the score per case (`by_case`).

## Consequences
- Scores are not comparable with those of the 12-case suite.
- `missing_data` and `role_limit` look for a refusal in English words, so an evasive answer that contains "not" can
  pass. The stricter cases check numbers, proposals and tools.

## Alternatives considered
- Asking all wordings by default: three times the time, for a check people run before switching models.
- Grading answers with a second model: not repeatable, and local tiers are too small to be reliable judges.

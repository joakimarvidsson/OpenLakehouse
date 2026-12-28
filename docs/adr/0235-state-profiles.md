# 0235. A profile of every US state across domains

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0134 (joins between domains), ADR-0188 (county profiles), ADR-0203 (country profiles), ADR-0232 (how Americans live)

## Context
Twelve Gold tables of ten pipelines have a row for each US state. "How do Texas and California compare" or "which states have high incomes and low rents" needs most of them, each with its own newest year, its own unit and its own rows to leave out. Small models get lost in such joins, and people do not enjoy them either. Counties, companies and countries have profiles already.

## Decision
- A pipeline `state_profiles` in `domains/places`. It loads nothing itself and builds `gld_state_profiles` from the Gold tables of the others.
- **One row for each state** in `fct_state_profile`, with 34 figures, for the 50 states and the District of Columbia. `fct_state_figure` has the same by row with title, unit, year, standing, percentile and the value five years before, so that "what is this state best and worst at" needs no join.
- **One year for all states.** States report each year, so a figure is of the newest year in which at least 80% of them have a value. A rank then never compares two years. Countries need another rule (ADR-0203).
- **Chance is smoothed** for small states: road deaths over five years, new homes over five, storm damage and climate over ten.
- **`better` is empty where people disagree**: rents, home values, the share of renters, moves and inequality have no good end.
- **Best and worst are columns of their own.** `best_rank` and `worst_rank` go by the better end and are empty where there is none, and `standing` says it in words ("worst of 51", or "highest of 51" where no end is better). With one rank by value, the small model called Texas the state with the fewest uninsured people, although its share is the highest. The profiles of counties, countries and companies have the same columns now, and keep the ones they had.

## Checked
On 2026-12-28, on the real Gold tables: 51 rows and 34 figures in seconds. First in road deaths is Mississippi (25.1 for 100,000 people and a year), in home values Hawaii (901,500 USD), in people without health insurance Texas (16.5%). Alabama is most like Kentucky, California like New York.

## What it cannot say
- Kentucky and Pennsylvania are missing in the survey of health behavior of 2023, and the District of Columbia in the climate data: these stay empty.
- The District of Columbia is a city. It is first or last in many figures.
- The score of the dashboard is a mean percentile, a way to sort, not a judgement of a state.

## Consequences
- A new figure is a title, a unit and a query in `state_figures.py`.
- **Rollback:** go back to the version before. The schema `gld_state_profiles` can be deleted. Nothing else reads it.

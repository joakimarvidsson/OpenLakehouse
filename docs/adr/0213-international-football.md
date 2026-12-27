# 0213. International football with a measured forecast

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0011 (contracts), ADR-0134 (joins)

## Context
All sources so far are about the economy, health and nature. The list of all matches of men's national football teams is one of the most used public datasets, has a free licence (CC0), and gets new matches within days. It is also a good case for a forecast, because each one is proved right or wrong soon.

## Decision
- A plugin `domains/football` loads three files (results, goals, penalty shootouts) of the list by Mart Jürisoo and others.
- **Strength**: the rating of chess (Elo) with the weights of the World Football Elo Ratings. It is worked out from the first match on in each run, so a corrected result corrects all that follows.
- **Forecast**: ordered logistic regression on the difference of the ratings and on playing at home, with borders at the same distance on both sides. So a forecast at a neutral place is the same from both sides. A first version favoured the team named first there, and a test on both sides of a pair found it.
- The fit for a year uses only the twenty years before it. A test changes all results after 2010 and expects the same forecasts up to then.
- `fct_year` has the share of forecasts that were right and the error of the probabilities (log loss), next to simple guesses.
- Teams of regions and former countries have a rating but no place, because they never play the others.
- NumPy alone does the fit, in 40 lines. A library for it would be a new dependency.

## Consequences
- On 2026-12-27: 50,093 matches in 4 seconds. Since 1950 the most likely outcome happened in 58% of the matches, and naming the first team each time is right in 49%. Log loss 0.907 against 1.046.
- The probabilities are honest: of the matches since 2000 where the first team had about 80%, it won 78%.
- Goals are known for competitions only. A player has more goals in all, and the tables say so.
- The list does not say who won a tournament. The last match of a World Cup is its final, but not in 1950.
- It is not for betting, and there are no odds in it.
- Added in 1.70.0: `dim_team` has the rating of one year before and the change since then. Without it a small model took the distance to the best rating for progress, and named teams that had become worse.

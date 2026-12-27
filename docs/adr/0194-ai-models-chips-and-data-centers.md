# 0194. AI models, chips and data centers

- Status: Accepted
- Date: 2026-12-27

## Context
This platform runs open AI models, and each installation has to choose one. Which are good, how large they are and whether anybody can download them changes every week. The money behind AI, its chips and its data centers, also
moves the markets, power and companies that other pipelines are about. Epoch AI keeps tables of all this, updates them most days, and lets everybody use them with credit.

## Decision
- A new plugin `domains/aimodels`, pipeline `ai_models_medallion`, which loads seven files whole each time, because they are small and name each other's models and chips.
- **`dim_model` has one row for each model**, with maker, country, size, `access` (open, closed or unknown), capability index and rank. Versions that only the tests know, such as GPT-4o (May 2024), have a row too, so that every
  score finds its model.
- **How far open models are behind** is a number of months in `fct_frontier_month`: how long ago the first closed model was as good as the best open one at the end of each month.
- **Only results that Epoch AI measured itself.** The archive also holds results of other projects with licences of their own. Those files are never read.
- **No names of people.** Columns with authors and with who changed a row are dropped before anything is stored.
- **Plans are kept apart.** Data centers have rows for days to come. `is_planned` marks them, and `dim_data_center` shows today.
- **Two tables of places.** `dim_data_center` has the newest sites with address and state. `fct_cluster` has supercomputers with a position for maps, most of them older.
- What newspapers say about revenue, staff and users stays one row for each report with its source, because the numbers differ in what they count.

## Checked
On 2026-12-27: 3,920 models, 292 with an index, 1,905 scores in 14 tests. Every score has its model, and every country of a model its code. 101 data centers work with 21.2 GW, or are planned. The best open model was as good as
the best closed one 8 months before.

## What it cannot say
- Most numbers about training, chips and data centers are estimates. `confidence` and the ranges say how sure they are.
- Two models whose ranges of the index overlap may be equally able.
- Whether a licence allows a use: `accessibility` only tells free, restricted and not commercial apart.
- The list of data centers has the largest ones only, and that of supercomputers is mostly from before 2026.

## Alternatives
- The leaderboards of other projects: more tests, but each with its own licence, some without one.
- The list of models of Hugging Face: millions of them, without saying which are good.

## Consequences
- **Rollback:** go back to the version before. The schemas `brz_ai`, `slv_ai` and `gld_ai` can be deleted.

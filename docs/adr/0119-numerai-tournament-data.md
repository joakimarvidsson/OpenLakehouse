# 0119. Numerai's real tournament data, downloaded by each installation

- Status: Accepted
- Date: 2026-12-26
- Refines: ADR-0023 (its points 2 and 3: made-up rows). Builds on: ADR-0115 (real data only)

## Context
`numerai_medallion` made up its rows. The maintainer asked for real data only, and chose that an installation downloads Numerai's data itself.
[Numerai's terms](https://numer.ai/terms) do not allow passing the data on. ADR-0023 keeps Numerai's data and credentials out of this repository, its tests and
the environment that builds it.

## Decision
- **The pipeline downloads the data into the installation that runs it**, when somebody there starts it. The description of the pipeline, the table comments and the
  handbook say that Numerai's terms apply. Nothing is sent to Numerai but the names of files. No key is needed.
- **Only the parts that are needed.** The files hold more than a thousand columns for every stock and date. The pipeline reads the dates first, and then
  ranges of the files: the columns of one feature set (`small`) for the newest 52 dates and the live one.
- **A date with a target is not loaded again.** The target of recent dates is known only weeks later, so these dates are loaded until it is.
- **Version 6.0 of the data.** `id` is `numerai_ticker` and `era` is the date, because the files have no era any more. Both columns keep their names, so that training
  and scoring settings stay the same.
- **Missing values stay missing.** Some features have none for some stocks. The ranks in Gold leave them out. Features that are text, such as the country, are left out.
- **Old schedules keep working**: the parameters of the generator are accepted and do nothing. **The first run removes the generated rows** and their columns, after Numerai
  has answered. Models that learned from them stay registered; train them again.
- **Tests use rows written by hand** in the format of the files, 16 of them. No test and no workflow of this repository asks Numerai for data. The generator is gone.
- Submissions stay refused on every path (ADR-0023).

## Alternatives
- Numerai's own client library: it saves whole files, many gigabytes, and brings the code for submissions with it.
- Removing the plugin: then there is no example of training on a tournament.

## Consequences
- The pipeline needs access to `api-tournament.numer.ai` and to the file store that it points to. `OLH_NUMERAI_URL` names another address.
- **Not tested here against Numerai itself**, because that would download the data. The names of files and columns are from
  [Numerai's documentation](https://docs.numer.ai/numerai-tournament/data) and its public list of files. If a file is different, the run stops with the reason, and the
  tables stay as they were.
- Whoever runs it must not give the tables to people outside, for example with a share.
- Training on Numerai's table is no longer part of the end-to-end tests: 16 rows are too few. Training and scoring are tested on the real exchange rates.
- **Rollback:** each table keeps its snapshots until they expire, so go back to the one before the first run. Reverting the change brings the generator back.

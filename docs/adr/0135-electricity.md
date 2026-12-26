# 0135. Electricity of every country by source, from Ember

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0125 (countries of the world), ADR-0133 (maps), ADR-0134 (joins)

## Context
Energy was missing among the real data, apart from the prices of oil, gas and coal. The US Energy Information Administration wants a key from every user and covers mostly the
United States. Ember, a think tank in the form of a community interest company, collects what every country makes its electricity from out of national and international sources, updates it
twice a month, and publishes [all of it under CC BY 4.0](https://ember-energy.org/creative-commons/).

## Decision
- **Both files, by [year](https://ember-energy.org/data/yearly-electricity-data/) and by [month](https://ember-energy.org/data/monthly-electricity-data/)**: 46 MB, and a few
  seconds. Years since 1985 for about 210 countries, months for about 90. They stay apart in Gold, because nobody should add them up.
- **A star with a location dimension.** `gld_electricity.dim_country` has every country and 15 groups, such as the world, the EU and the G20. The key is the ISO code, and for groups that
  the World Bank also has, the World Bank's code. So it joins to the countries of the world. `gld_electricity.dim_source` has nine sources in three groups.
- **Two shapes of facts**: `fct_source_year` and `fct_source_month` have a row for each source, and `fct_country_year` and `fct_country_month` a column for each, which is easier
  for people and for the assistant.
- **Shares, changes and sums are calculated here**, not copied, so that they always fit the values next to them.
- **Ember checks itself.** The nine sources have to add up to Ember's total, and the total and the net imports to what was used. The run stops when more than 1% of the rows
  differ by more than 0.5%. On 2026-12-26 none of 19,477 did.
- **A file is stored once for each edition**, known by its digest.

## Alternatives
- The US Energy Information Administration: a key for each user. It stays an idea for US power plants and stocks of oil.
- Ember's API: a key, for the same data.

## Consequences
- The pipeline needs access to `files.ember-energy.org`. `OLH_ELECTRICITY_URL` names another folder with the two files.
- The figures of the newest months are estimates, and Ember corrects them.
- Whoever shows the figures has to name Ember. The table comments say so.
- **Rollback:** delete the schemas `brz_electricity`, `slv_electricity` and `gld_electricity`. Nothing else reads them.

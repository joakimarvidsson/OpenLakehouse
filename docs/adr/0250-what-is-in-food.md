# 0250. What is in food

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0011 (data contracts)

## Context
Nothing here said what food is made of: calories, protein, vitamins, salt. These are questions that everybody has. The US Department of Agriculture publishes the answers as FoodData Central, under CC0 and without a key for the files.

## Decision
- `domains/foods` reads three sets: basic foods that the laboratory analyzed since 2019, the standard reference that ended in 2018, and the foods and dishes that people name in the national survey. `food_source` tells them apart, because the same food can be in all three.
- **Two views of an amount**: in 100 g, and in the portion that people eat. By weight, dried thyme has the most iron. By portion it has almost none.
- **The usual portion** is the amount that the survey takes for people who do not say how much they ate. Elsewhere it is the first portion that the source names.
- **The need of a day** is the Daily Value of the Food and Drug Administration for adults, in `dim_nutrient`. `is_limit` marks those that one should stay under, such as sodium.
- **`rich_in` and `high_in`** name what a usual portion has at least 20% of. That is what the Food and Drug Administration calls high.
- **One number for a nutrient.** Laboratories measure energy, sugar and fiber in several ways. The best that is there is taken, in the order of `names.py`.
- **Nine amounts are left out after Bronze.** The source has mg where it means µg: 100 g of a toddler drink with 370 mg of copper would be poison. They are listed in `names.py`, and the weekly test against the source looks for new ones.
- **An archive that is not complete is asked for again**, up to eight times. The address is two servers. One of them had the archive of October 2026 without `food.csv`, the other had it whole.
- The packaged foods of the makers are not read. They are 450 MB of what labels say.

## Checked
On 2026-12-28: 13,648 foods, 502,590 amounts, 8 seconds. No food has more than 110 g of water, protein, fat and carbohydrate in 100 g. An egg has 72 kcal, a banana 122, a Big Mac 535.

## What it cannot say
- Amounts are means of samples, and a food in the shop can differ. The standard reference has not changed since 2018.
- An empty amount was not measured. It does not mean that there is none. Biotin is known for 118 foods only.
- Needs differ by age, sex and pregnancy. This is no advice on health.

## Consequences
- **Rollback:** go back to the version before. The schemas `brz_foods`, `slv_foods` and `gld_foods` can be deleted. Nothing else reads them.

## Alternatives considered
- Open Food Facts has products of the whole world, under the Open Database License, which asks that databases made from it are shared alike.
- The API of FoodData Central needs a key for each user.

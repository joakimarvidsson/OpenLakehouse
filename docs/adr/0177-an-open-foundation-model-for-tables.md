# 0177. An open foundation model for tables

- Status: Accepted
- Date: 2026-12-27

## Context
The six model families of `train_tabular` start from nothing: they know only the rows they are trained on, and need many of them, or good settings, to do well. Foundation models for tables are trained once, on millions
of made-up tables, and then answer about a new table by reading some of its rows, the way a language model reads examples in a question. The platform had none.

## Decision
- **TabICL version 2 is a seventh family, `tabicl`** ([code](https://github.com/soda-inria/tabicl), [weights](https://huggingface.co/jingang/TabICL), both BSD-3-Clause), for yes/no and for numbers. Nothing is trained. The
  model is the published weights together with up to `context_rows` rows of the table (4,000), drawn at random from the rows before the split. A rare answer always stays in.
- **One version of the weights, with its checksum in the code.** They are fetched from Hugging Face the first time (110 MB), or from a mirror (`OLH_TABICL_WEIGHTS_URL`), or put into a folder by hand. A file with another
  checksum is refused. PyTorch reads them as numbers only, so they cannot run code.
- **A stored model holds its weights and rows.** It works without a download, and a later version of the weights does not change it.
- **What it costs is bounded.** After reading the rows it keeps them in memory (about 0.8 GB) and answers a single row in 0.03 seconds, a thousand in one to five on four processor cores. Its result is measured on at most 20,000
  test rows, and what each column adds on 1,000. There is no result on the training rows: it would only show that the model can look them up.
- **The run says when another family fits better:** when there are more than ten times as many rows as it reads.
- Text columns, the row filter, the warning about columns that give the answer away, promotion, batch scoring and online predictions work as for the other families (ADR-0173). The assistant can propose it when asked.

## What it brings, on the real tables of the platform
Each family got the same 500 or 2,000 rows, with its standard settings, and was tested on 2,000 later rows. The error of a probability is the log loss, that of a number the root mean square error; lower is better.

| Question | Rows | TabICL | Best of linear, LightGBM, XGBoost, CatBoost | LightGBM on all rows |
|---|---|---|---|---|
| Will this loan fail? | 500 | **0.245** | 0.251 | 0.234 (18,726) |
| | 2,000 | **0.250** | 0.256 | |
| Will this flight be late? | 500 | 0.594 | **0.590** | 0.528 (45,494) |
| | 2,000 | **0.542** | 0.543 | |
| Is this bank gone in two years? | 500 | **0.225** | 0.240 | 0.227 (12,113) |
| | 2,000 | **0.229** | 0.233 | |
| Will it rain or snow tomorrow? | 500 | **0.463** | 0.475 | 0.459 (14,556) |
| | 2,000 | **0.464** | 0.490 | |
| Demand at an auction of US debt | 500 | **0.273** | 0.280 | 0.266 (5,443) |
| | 2,000 | **0.258** | 0.271 | |
| Growth of a country next year | 500 | **5.65** | 5.66 | 5.57 (5,743) |
| | 2,000 | 5.72 | **5.53** | |
| House prices in a county next year | 500 | 10.52 | **8.47** | 8.77 (73,820) |
| | 2,000 | 8.25 | **7.81** | |

With few rows its probabilities were the best in seven of eight cases, against the best of four other families. It is no good at numbers that move away from what they were, such as house prices. And many rows beat it: on all
667,919 loans LightGBM reaches an AUC of 0.68, TabICL with 4,000 of them 0.63. So LightGBM stays the default.

## Alternatives
- **TabPFN 2.5 and 3:** the weights may not be used commercially.
- **Weights in the image:** 225 MB for everybody, also for those who never use them.
- **More rows or several passes (`n_estimators`):** possible as settings. Four passes cost four times the time and changed little.

## Rollback
Choose another `model_family`. Stored models of the other families are untouched. Before going back to an older release, promote a model of another family: the older image cannot load `tabicl` ones.

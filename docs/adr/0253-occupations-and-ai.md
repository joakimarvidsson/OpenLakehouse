# 0253. Occupations, and where AI is used in them

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0011 (data contracts)

## Context
`gld_ai` knows the models. Nothing here knew what people use them for, or what the work of an occupation is. O*NET of the US Department of Labor describes 1,016 occupations: tasks, skills, software, education. The Anthropic Economic Index measures for the same occupations and tasks how much AI is used at work. Both are published under CC BY 4.0, as files without a key.

## Decision
- `domains/occupations` reads both and puts them side by side: `occupations_medallion`.
- **They fit by code and by words.** The index has occupations with six digits, and O*NET divides some of them further: Acute Care Nurses get the value of Registered Nurses. Tasks have no common number, so the words of the task are the key.
- **When the words stop fitting, the run stops.** O*NET has a new version each quarter. When less than 70% of the tasks or occupations have a value, Gold keeps the version before.
- **Each source has its own version.** Only the one that is new is downloaded.
- **Skills, knowledge, abilities and activities are one table** with a `kind`. In O*NET they are five files with the same columns.
- **Education has two scales.** Since 2026, O*NET asks with other words, and 143 occupations have only the new scale. Reading one of them would leave their education empty.
- **54,000 job titles.** People say Scrum Master or Barista, and O*NET says Information Technology Project Managers and Fast Food and Counter Workers.

## Checked
On 2026-12-28: 18,678 of 18,838 tasks and 899 of 1,016 occupations have a value. The others are 19 military ones and 98 that the index leaves out, mostly named "All Other". AI is used the most by Computer Programmers (75 of 100), Data Entry Keyers and Customer Service Representatives. In 16,699 of the tasks, too little use is seen to count.

## What it cannot say
- **Whether a job goes away.** The measure describes where Claude is used at work. It says nothing about jobs lost or won, and each table says so.
- It is the use of one AI, from August and November 2025. Others are used in other ways.
- What robots can do is rated by an AI model from sources on the web, and is not measured.
- The occupations are those of the United States. How many people work in them, and what they earn, is not in these sources.
- Means of groups count each occupation once, however many people work in it.

## Consequences
- **Rollback:** go back to the version before. The schemas `brz_occupations`, `slv_occupations` and `gld_occupations` can be deleted. Nothing else reads them.

## Alternatives considered
- The monthly files of the index with countries and conversations by topic (2 GB): a later step.
- Wages and employment of the Bureau of Labor Statistics: its terms bind whoever uses its service, so an installation has to agree itself.

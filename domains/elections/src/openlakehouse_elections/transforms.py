"""The SQL of the elections pipeline. ``{candidates}`` and the like are table names."""

from __future__ import annotations

DEMOCRATIC, REPUBLICAN, OTHER = "Democratic", "Republican", "Other"
# Names of the FEC. A code that is not here keeps its code as name.
PARTIES = {
    "DEM": "Democratic Party",
    "REP": "Republican Party",
    "DFL": "Democratic-Farmer-Labor",
    "DNL": "Democratic-Nonpartisan League",
    "LIB": "Libertarian Party",
    "GRE": "Green Party",
    "IND": "Independent",
    "NPA": "No Party Affiliation",
    "NOP": "No Party Preference",
    "NNE": "None",
    "NON": "Non-Party",
    "UN": "Unaffiliated",
    "UNK": "Unknown",
    "OTH": "Other",
    "W": "Write-In",
    "CON": "Constitution Party",
    "CRV": "Conservative Party",
    "REF": "Reform Party",
    "AIP": "American Independent Party",
    "IAP": "Independent American Party",
    "IDP": "Independence Party",
    "PAF": "Peace And Freedom",
    "PFP": "Peace And Freedom Party",
    "PSL": "Party for Socialism and Liberation",
    "PRO": "Progressive Party",
    "PPD": "Popular Democratic Party",
    "NPP": "New Progressive Party",
    "SWP": "Socialist Workers Party",
    "WFP": "Working Families Party",
    "GOP": "Republican Party",
    "ICD": "Independent Conservative Democratic",
    "COM": "Communist Party",
    "CST": "Constitutional",
    "N": "Nonpartisan",
    "VET": "Veterans Party",
    "FED": "Federalist",
    "AIC": "American Independent Conservative",
    "AMP": "American Party",
    "APF": "American People's Freedom Party",
    "TX": "Taxpayers",
    "UST": "U.S. Taxpayers Party",
}
OFFICES = {"P": "President", "S": "Senate", "H": "House"}
STANDINGS = {"I": "incumbent", "C": "challenger", "O": "open seat"}
TYPES = {
    "C": "company or union informing its members",
    "D": "delegate committee",
    "E": "electioneering communication",
    "H": "House campaign",
    "I": "independent spender, no committee",
    "N": "PAC",
    "O": "super PAC",
    "P": "presidential campaign",
    "Q": "PAC",
    "S": "Senate campaign",
    "U": "super PAC",
    "V": "hybrid PAC",
    "W": "hybrid PAC",
    "X": "party",
    "Y": "party",
    "Z": "party",
}
ORGANIZATIONS = {
    "C": "company",
    "L": "union",
    "M": "membership organization",
    "T": "trade association",
    "V": "cooperative",
    "W": "company without stock",
}
FOR, AGAINST, GIFT, PARTY, TOLD_FOR, TOLD_AGAINST = (
    "spent for",
    "spent against",
    "contribution",
    "party with the campaign",
    "told members for",
    "told members against",
)
SUPPORT = {
    "24K": GIFT,
    "24Z": GIFT,
    "24E": FOR,
    "24A": AGAINST,
    "24C": PARTY,
    "24F": TOLD_FOR,
    "24N": TOLD_AGAINST,
}
SUMMARY, COMMITTEE = "candidate summary", "own committee"
KNOWN_REASONS = ("counted in another row", "no candidate named", "other kind of payment")


def _names(column: str, names: dict[str, str], otherwise: str = "NULL") -> str:
    whens = " ".join(f"WHEN '{code}' THEN '{name.replace(chr(39), chr(39) * 2)}'" for code, name in names.items())
    return f"CASE {column} {whens} ELSE {otherwise} END"


def _n(column: str) -> str:
    return f"try_cast({column} AS DOUBLE)"


def _day(column: str) -> str:
    return f"try_strptime({column}, '%m/%d/%Y')::DATE"


_GROUP = (
    f"CASE WHEN party_code IN ('DEM', 'DFL', 'DNL') THEN '{DEMOCRATIC}' "
    f"WHEN party_code IN ('REP', 'GOP') THEN '{REPUBLICAN}' ELSE '{OTHER}' END"
)

# Payments of committees for or against candidates, typed. There are millions, so they are read cycle by cycle.
PAID_SQL = f"""
SELECT cycle, try_cast(sub_id AS BIGINT) AS sub_id, cmte_id AS committee_id, cand_id AS candidate_id, transaction_tp,
       {_n("transaction_amt")} AS amount_usd, coalesce(memo_cd = 'X', false) AS is_memo,
       try_strptime(transaction_dt, '%m%d%Y')::DATE AS day
FROM support_raw
"""

# One row for each candidate and cycle. A campaign that became a PAC is missing in the summary of the candidates, so
# its figures come from the summary of the committees. Two candidate ids can have the same committee: only one of them
# is the main one.
CANDIDATES_SQL = f"""
WITH made_up AS (SELECT DISTINCT committee_id AS id FROM false_filings_raw),
registered AS (
    SELECT * FROM candidates_raw QUALIFY row_number() OVER (PARTITION BY cycle, cand_id ORDER BY cand_name) = 1
), money AS (
    SELECT cycle, cand_id, cand_name, cand_ici, cand_pty_affiliation, {_n("ttl_receipts")} AS receipts_usd,
           {_n("ttl_disb")} AS spending_usd, {_n("coh_cop")} AS cash_usd, {_n("debts_owed_by")} AS debts_usd,
           {_n("ttl_indiv_contrib")} AS from_people_usd, {_n("other_pol_cmte_contrib")} AS from_pacs_usd,
           {_n("pol_pty_contrib")} AS from_party_usd, {_n("cand_contrib")} + {_n("cand_loans")} AS own_money_usd,
           {_n("trans_from_auth")} AS transfers_usd, {_day("cvg_end_dt")} AS through_date
    FROM candidate_money_raw
), pacs AS (
    SELECT cycle, cmte_id, {_n("ttl_receipts")} AS receipts_usd, {_n("ttl_disb")} AS spending_usd,
           {_n("coh_cop")} AS cash_usd, {_n("debts_owed_by")} AS debts_usd, {_n("indv_contrib")} AS from_people_usd,
           {_n("other_pol_cmte_contrib")} AS from_pacs_usd, NULL::DOUBLE AS from_party_usd,
           {_n("cand_contrib")} + {_n("cand_loans")} AS own_money_usd, {_n("trans_from_aff")} AS transfers_usd,
           {_day("cvg_end_dt")} AS through_date
    FROM committee_money_raw
), joined AS (
    SELECT coalesce(m.cycle, r.cycle) AS cycle, coalesce(m.cand_id, r.cand_id) AS candidate_id,
           -- A few registered without a name.
           regexp_replace(trim(coalesce(r.cand_name, m.cand_name, r.cand_id, m.cand_id)), '\\s+', ' ', 'g')
               AS candidate,
           upper(coalesce(m.cand_pty_affiliation, r.cand_pty_affiliation)) AS party_code,
           {_names("left(coalesce(m.cand_id, r.cand_id), 1)", OFFICES)} AS office,
           CASE WHEN left(coalesce(m.cand_id, r.cand_id), 1) <> 'P' THEN nullif(r.cand_office_st, 'US') END
               AS state_code,
           CASE WHEN left(coalesce(m.cand_id, r.cand_id), 1) = 'H' THEN lpad(r.cand_office_district, 2, '0') END
               AS district,
           {_names("coalesce(m.cand_ici, r.cand_ici)", STANDINGS)} AS standing,
           try_cast(r.cand_election_yr AS INTEGER) AS election_year,
           coalesce(try_cast(r.cand_election_yr AS INTEGER) = coalesce(m.cycle, r.cycle) AND r.cand_status = 'C', false)
               AS is_running,
           r.cand_pcc AS own_committee_id, m.cand_id IS NOT NULL AS has_summary,
           coalesce(p.cmte_id IS NOT NULL AND is_running
               AND p.receipts_usd > coalesce(m.receipts_usd, 0) * 1.05 + 100000, false) AS from_committee,
           coalesce(m.cand_id, r.cand_id) IN (FROM made_up) OR coalesce(r.cand_pcc IN (FROM made_up), false)
               AS is_made_up,
           COLUMNS(m.* EXCLUDE (cycle, cand_id, cand_name, cand_ici, cand_pty_affiliation)) AS 'm_\\0',
           COLUMNS(p.* EXCLUDE (cycle, cmte_id)) AS 'p_\\0'
    FROM money m FULL JOIN registered r ON r.cycle = m.cycle AND r.cand_id = m.cand_id
    LEFT JOIN pacs p ON p.cycle = r.cycle AND p.cmte_id = r.cand_pcc
), chosen AS (
    SELECT cycle, candidate_id, candidate, party_code, {_GROUP} AS party_group, office, state_code, district, standing,
           election_year, is_running, own_committee_id, is_made_up,
           CASE WHEN from_committee THEN '{COMMITTEE}' WHEN has_summary THEN '{SUMMARY}' END AS basis,
           {
    ", ".join(
        f"CASE WHEN from_committee THEN p_{c} ELSE m_{c} END AS {c}"
        for c in (
            "receipts_usd",
            "spending_usd",
            "cash_usd",
            "debts_usd",
            "from_people_usd",
            "from_pacs_usd",
            "from_party_usd",
            "own_money_usd",
            "transfers_usd",
            "through_date",
        )
    )
}
    FROM joined
), outside AS (
    SELECT cycle, candidate_id, sum(amount_usd) AS usd FROM paid
    WHERE transaction_tp IN ('24A', '24E') AND NOT is_memo GROUP BY ALL
)
SELECT c.*, basis IS NOT NULL AND NOT is_made_up AND row_number() OVER (
           PARTITION BY cycle, coalesce(own_committee_id, candidate_id), basis IS NULL
           ORDER BY is_running DESC, coalesce(election_year = cycle, false) DESC,
                    CASE office WHEN 'President' THEN 0 WHEN 'Senate' THEN 1 ELSE 2 END, o.usd DESC NULLS LAST,
                    candidate_id) = 1 AS is_main
FROM chosen c LEFT JOIN outside o USING (cycle, candidate_id)
WHERE candidate_id IS NOT NULL AND office IS NOT NULL
"""

COMMITTEES_SQL = f"""
WITH made_up AS (SELECT DISTINCT committee_id AS id FROM false_filings_raw),
listed AS (SELECT * FROM committees_raw QUALIFY row_number() OVER (PARTITION BY cycle, cmte_id ORDER BY cmte_nm) = 1)
SELECT coalesce(m.cycle, l.cycle) AS cycle, coalesce(m.cmte_id, l.cmte_id) AS committee_id,
       regexp_replace(trim(coalesce(l.cmte_nm, m.cmte_nm, coalesce(m.cmte_id, l.cmte_id))), '\\s+', ' ', 'g')
           AS committee,
       CASE WHEN coalesce(l.cmte_dsgn, m.cmte_dsgn) = 'J' THEN 'joint fundraising'
            ELSE {_names("coalesce(l.cmte_tp, m.cmte_tp)", TYPES, "'other'")} END AS kind,
       {_names("l.org_tp", ORGANIZATIONS)} AS organization_kind,
       CASE WHEN upper(trim(l.connected_org_nm)) NOT IN ('NONE', 'N/A', 'NA', 'NOT APPLICABLE', '')
            THEN trim(l.connected_org_nm) END AS organization,
       upper(l.cmte_pty_affiliation) AS party_code,
       nullif(regexp_extract(upper(l.cmte_st), '^[A-Z]{{2}}$'), '') AS state_code,
       coalesce(m.cmte_id, l.cmte_id) IN (FROM made_up) AS is_made_up, m.cmte_id IS NOT NULL AS has_money,
       {_n("ttl_receipts")} AS receipts_usd, {_n("ttl_disb")} AS spending_usd, {_n("coh_cop")} AS cash_usd,
       {_n("debts_owed_by")} AS debts_usd, {_n("indv_contrib")} AS from_people_usd,
       {_n("contrib_to_other_cmte")} AS given_usd, {_n("ind_exp")} AS outside_usd, {_day("cvg_end_dt")} AS through_date
FROM committee_money_raw m FULL JOIN listed l ON l.cycle = m.cycle AND l.cmte_id = m.cmte_id
WHERE coalesce(m.cmte_id, l.cmte_id) IS NOT NULL
"""

PAYMENTS_SQL = f"""
WITH known AS (SELECT DISTINCT candidate_id FROM candidates)
SELECT p.cycle, sub_id, committee_id, p.candidate_id, {_names("transaction_tp", SUPPORT)} AS kind, transaction_tp,
       amount_usd,
       -- A day far outside the two years is a slip of the pen. The payment itself counts.
       CASE WHEN year(day) BETWEEN p.cycle - 2 AND p.cycle + 1 THEN day END AS day,
       CASE WHEN is_memo THEN 'counted in another row'
            WHEN kind IS NULL THEN 'other kind of payment'
            WHEN p.candidate_id IS NULL THEN 'no candidate named'
            WHEN k.candidate_id IS NULL THEN 'candidate unknown'
            WHEN committee_id IS NULL THEN 'no committee'
            WHEN amount_usd IS NULL THEN 'amount cannot be read' END AS reason
FROM paid p LEFT JOIN known k USING (candidate_id)
"""
SUPPORT_SQL = """
SELECT cycle, committee_id, candidate_id, kind, day, sum(amount_usd) AS amount_usd, count(*) AS payments
FROM payments WHERE reason IS NULL GROUP BY ALL ORDER BY cycle, committee_id, candidate_id, kind, day
"""
REJECTS_SQL = """
SELECT cycle, reason, transaction_tp AS code, count(*) AS payments, sum(amount_usd) AS amount_usd,
       min(sub_id)::VARCHAR AS example_sub_id
FROM payments WHERE reason IS NOT NULL GROUP BY ALL ORDER BY ALL
"""

# The checks compare two files that the FEC makes in different ways. The payments of the newest cycle arrive later than
# the summaries, so they are compared once a cycle is over for more than a year.
CHECK_SQL = f"""
WITH old AS (SELECT * FROM committees WHERE has_money AND cycle <= (
    SELECT year(max(through_date) FILTER (year(through_date) <= cycle)) - 2 FROM committees)),
paid AS (SELECT cycle, committee_id, sum(amount_usd) AS usd FROM support WHERE kind IN ('{FOR}', '{AGAINST}')
         GROUP BY ALL),
both_ AS (SELECT cycle, sum(usd) AS usd, sum(outside_usd) AS summary FROM old JOIN paid USING (cycle, committee_id)
          WHERE outside_usd > 0 GROUP BY cycle)
SELECT 'outside spending is that of the summaries', coalesce(max(abs(usd / summary - 1)), 0) < 0.15,
       coalesce(max(abs(usd / summary - 1)), 0), 'less than 15% apart in every cycle' FROM both_
UNION ALL
SELECT 'one id for each campaign', count(*) = 0, count(*), 'no committee counted twice' FROM (
    SELECT cycle, own_committee_id FROM candidates WHERE is_main AND own_committee_id IS NOT NULL
    GROUP BY ALL HAVING count(*) > 1)
UNION ALL
SELECT 'no campaign is larger than any before', coalesce(max(receipts_usd), 0) < 3e9, coalesce(max(receipts_usd), 0),
       'less than 3 billion USD: more is a made-up filing that is not on the list yet' FROM candidates WHERE is_main
"""

_PARTY = _names("party_code", PARTIES, "party_code")
DIM_CANDIDATE_SQL = f"""
SELECT candidate_id, arg_max(candidate, cycle) AS candidate,
       {_PARTY.replace("party_code", "arg_max(party_code, cycle)")} AS party,
       arg_max(party_group, cycle) AS party_group, arg_max(office, cycle) AS office,
       arg_max(state_code, cycle) AS state_code, arg_max(district, cycle) AS district,
       min(cycle) AS first_cycle, max(cycle) AS last_cycle, max(election_year) AS last_election_year,
       bool_or(is_made_up) AS is_made_up
FROM {{candidates}} GROUP BY candidate_id ORDER BY candidate_id
"""
DIM_COMMITTEE_SQL = f"""
WITH every AS (
    SELECT cycle, committee_id, committee, kind, organization_kind, organization, party_code, state_code, is_made_up
    FROM {{committees}}
    UNION ALL  -- a few that paid are not in the list of committees
    SELECT cycle, committee_id, committee_id, 'other', NULL, NULL, NULL, NULL, false FROM {{support}}
    WHERE committee_id NOT IN (SELECT committee_id FROM {{committees}})
)
SELECT committee_id, arg_max(committee, cycle) AS committee, arg_max(kind, cycle) AS kind,
       arg_max(organization_kind, cycle) AS organization_kind, arg_max(organization, cycle) AS organization,
       {_PARTY.replace("party_code", "arg_max(party_code, cycle)")} AS party, arg_max(state_code, cycle) AS state_code,
       min(cycle) AS first_cycle, max(cycle) AS last_cycle, bool_or(is_made_up) AS is_made_up
FROM every GROUP BY committee_id ORDER BY committee_id
"""
_OUTSIDE = f"""outside AS (
    SELECT cycle, candidate_id, sum(amount_usd) FILTER (kind = '{FOR}') AS outside_for_usd,
           sum(amount_usd) FILTER (kind = '{AGAINST}') AS outside_against_usd
    FROM {{support}} WHERE kind IN ('{FOR}', '{AGAINST}') GROUP BY ALL
)"""
CANDIDATE_CYCLE_SQL = f"""
WITH {_OUTSIDE}
SELECT c.candidate_id, c.cycle, c.candidate, office, state_code, district, party_group, standing, is_running,
       receipts_usd, spending_usd, cash_usd, debts_usd, from_people_usd, from_pacs_usd, from_party_usd, own_money_usd,
       transfers_usd, coalesce(outside_for_usd, 0) AS outside_for_usd,
       coalesce(outside_against_usd, 0) AS outside_against_usd, through_date, basis, is_main, is_made_up
FROM {{candidates}} c LEFT JOIN outside o USING (cycle, candidate_id)
WHERE basis IS NOT NULL OR o.candidate_id IS NOT NULL ORDER BY cycle, candidate_id
"""
COMMITTEE_CYCLE_SQL = """
SELECT committee_id, cycle, committee, kind, receipts_usd, spending_usd, cash_usd, debts_usd, from_people_usd,
       given_usd, outside_usd, through_date, is_made_up
FROM {committees} WHERE has_money ORDER BY cycle, committee_id
"""
SUPPORT_CYCLE_SQL = """
SELECT cycle, committee_id, candidate_id, kind, sum(amount_usd) AS amount_usd, sum(payments)::BIGINT AS payments
FROM {support} GROUP BY ALL ORDER BY ALL
"""
# A cycle is over when somebody has reported the weeks after its election.
_COUNTED = """counted AS (
    SELECT *, coalesce(max(through_date) FILTER (year(through_date) <= cycle) OVER (PARTITION BY cycle)
                       >= make_date(cycle, 11, 15), false) AS is_over
    FROM {candidate_cycle} WHERE NOT is_made_up
)"""
# A copy of a campaign under another id has no money of its own, but outside groups can name either id.
_SUMS = """sum(receipts_usd) FILTER (is_main) AS receipts_usd, sum(spending_usd) FILTER (is_main) AS spending_usd,
       sum(outside_for_usd) AS outside_for_usd, sum(outside_against_usd) AS outside_against_usd,
       coalesce(sum(spending_usd) FILTER (is_main), 0) + sum(outside_for_usd) + sum(outside_against_usd) AS total_usd"""
RACE_CYCLE_SQL = f"""
WITH {_COUNTED}
SELECT cycle, CASE office WHEN 'President' THEN office WHEN 'Senate' THEN 'Senate ' || state_code
                          ELSE 'House ' || state_code || '-' || district END AS race,
       office, state_code, district, is_over, count(*) FILTER (is_main) AS candidates, {_SUMS}
FROM counted WHERE is_running AND (office = 'President' OR state_code IS NOT NULL)
    AND (office <> 'House' OR district IS NOT NULL)
GROUP BY ALL HAVING count(*) FILTER (is_main) > 0 ORDER BY cycle, race
"""
PARTY_CYCLE_SQL = f"""
WITH {_COUNTED}
SELECT cycle, office, party_group, is_over, count(*) FILTER (is_main AND is_running) AS candidates_running, {_SUMS},
       sum(own_money_usd) FILTER (is_main) AS own_money_usd
FROM counted GROUP BY ALL ORDER BY ALL
"""
CYCLE_SQL = """
WITH groups AS (
    SELECT cycle, sum(outside_usd) AS outside_usd FROM {committee_cycle} WHERE NOT is_made_up GROUP BY cycle
)
SELECT cycle, bool_and(is_over) AS is_over, sum(candidates_running)::BIGINT AS candidates_running,
       sum(receipts_usd) AS receipts_usd, sum(spending_usd) AS spending_usd,
       sum(receipts_usd) FILTER (office = 'House') AS house_receipts_usd,
       sum(receipts_usd) FILTER (office = 'Senate') AS senate_receipts_usd,
       sum(receipts_usd) FILTER (office = 'President') AS president_receipts_usd,
       coalesce(any_value(g.outside_usd), 0) AS outside_usd
FROM {party_cycle} LEFT JOIN groups g USING (cycle) GROUP BY cycle ORDER BY cycle
"""
OUTSIDE_MONTH_SQL = f"""
SELECT date_trunc('month', day)::DATE AS month, s.cycle, d.office, d.party_group,
       coalesce(sum(amount_usd) FILTER (kind = '{FOR}'), 0) AS for_usd,
       coalesce(sum(amount_usd) FILTER (kind = '{AGAINST}'), 0) AS against_usd
FROM {{support}} s JOIN {{dim_candidate}} d USING (candidate_id)
WHERE kind IN ('{FOR}', '{AGAINST}') AND day IS NOT NULL GROUP BY ALL ORDER BY ALL
"""

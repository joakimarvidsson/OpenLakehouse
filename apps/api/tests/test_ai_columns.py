"""AI columns (ADR-0098): a model reads the text of each row, and what it finds goes to a table of its own."""

from __future__ import annotations

import json
from typing import Any

import pyarrow as pa
import pytest
from openlakehouse import ai_columns as ai
from openlakehouse import llm
from test_agent import env as agent  # noqa: F401
from test_metric_defs import lake  # noqa: F401
from test_transform import FakeCtx

REVIEWS = pa.table(
    {
        "id": pa.array([1, 2, 3, None], pa.int64()),
        "review": ["The pen leaks", "Love this ink", "It arrived", "No key"],
        "city": ["Oslo", None, "Bergen", "Rome"],
    }
)
PARAMS = {
    "source": "slv_shop.reviews",
    "key": "ID",
    "columns": "review",
    "task": "classify",
    "options": "good, bad, neutral",
    "output": "gld_shop.review_labels",
}


class Model:
    """Stands in for the local model: ``reply`` gets the record, and returns what the model writes."""

    def __init__(self):
        self.asked: list[tuple[list[dict[str, str]], dict[str, Any]]] = []
        self.reply = lambda record: json.dumps(
            {"label": "bad" if "leaks" in record["review"] else "good" if "Love" in record["review"] else "neutral"}
        )

    def complete(self, messages, tools=None, **kw):
        self.asked.append((messages, kw))
        return llm.Completion(self.reply(json.loads(messages[1]["content"])), "local", "tiny:1b", [])

    def texts(self) -> list[str]:
        out = [json.loads(m[1]["content"])["review"] for m, _ in self.asked]
        self.asked.clear()
        return out


@pytest.fixture
def shop(control_db, tmp_path, monkeypatch):
    from pyiceberg.catalog.sql import SqlCatalog

    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/cat.db", warehouse=f"file://{tmp_path}/wh")
    cat.create_namespace("slv_shop")
    cat.create_table("slv_shop.reviews", schema=REVIEWS.schema).append(REVIEWS)
    model = Model()
    monkeypatch.setattr(llm, "complete", model.complete)
    return cat, model


def go(cat, **change):
    ctx = FakeCtx(cat, ai.pipeline.resolve_params({**PARAMS, **change}))
    return ctx, ai.run(ctx)


def labels(cat, table="gld_shop.review_labels", field="label") -> dict[int, Any]:
    rows = cat.load_table(table).scan().to_arrow().to_pylist()
    return {r["id"]: r[field] for r in rows}


def test_rows_are_labelled_once_and_again_when_their_text_changes(shop):
    cat, model = shop
    ctx, out = go(cat)
    assert labels(cat) == {1: "bad", 2: "good", 3: "neutral"}  # the row without a key is left out
    assert (out.rows_in, out.rows_out) == (3, 3) and out.snapshot_id
    assert ctx.edges == [(["slv_shop.reviews"], ["gld_shop.review_labels"])] and ctx.checks[0]["passed"]
    messages, kw = model.asked[0]
    assert kw["local_only"] is True  # rows stay with the local model
    assert kw["schema"]["properties"]["label"]["enum"] == ["good", "bad", "neutral"]
    assert "Oslo" not in str(messages)  # only the chosen columns are sent
    saved = cat.load_table("gld_shop.review_labels").scan().to_arrow().to_pylist()[0]
    assert saved["ai_model"] == "tiny:1b" and saved["ai_error"] is None and saved["ai_at"] is not None
    model.asked.clear()

    _, out = go(cat)
    assert out.rows_out == 0 and model.asked == []  # nothing is new
    changed = REVIEWS.slice(1, 1).append_column("x", [[1]]).drop(["x"])
    src = cat.load_table("slv_shop.reviews")
    src.overwrite(
        pa.concat_tables(
            [
                changed,
                pa.table({"id": [3, 4], "review": ["It leaks", "Love it"], "city": ["B", "C"]}, schema=REVIEWS.schema),
            ]
        )
    )
    _, out = go(cat)
    assert sorted(model.texts()) == ["It leaks", "Love it"]
    assert labels(cat) == {2: "good", 3: "bad", 4: "good"} and "1 removed" in out.message

    go(cat, redo=True)
    assert len(model.texts()) == 3
    go(cat, options="good, bad, neutral, unsure")  # another definition reads everything again
    assert len(model.texts()) == 3


def test_a_run_stops_at_the_limit_and_the_next_one_goes_on(shop):
    cat, model = shop
    _, out = go(cat, max_rows=2)
    assert set(labels(cat)) == {1, 2} and "run it again" in out.message
    model.asked.clear()
    go(cat, max_rows=2)
    assert model.texts() == ["It arrived"] and set(labels(cat)) == {1, 2, 3}


def test_bad_answers_are_asked_for_again_then_left_empty_and_retried_last(shop):
    cat, model = shop
    good = model.reply
    model.reply = lambda r: '{"label": "angry"}' if "leaks" in r["review"] else good(r)
    ctx, out = go(cat)
    assert model.texts().count("The pen leaks") == 2  # one more try
    assert labels(cat)[1] is None and "not one of the labels" in labels(cat, field="ai_error")[1]
    assert not ctx.checks[0]["passed"] and ctx.checks[0]["warn_only"] and "1 without" in out.message
    more = pa.table({"id": [9], "review": ["Love new"], "city": ["C"]}, schema=REVIEWS.schema)
    cat.load_table("slv_shop.reviews").append(more)
    model.reply = good
    go(cat)
    assert model.texts() == ["Love new", "The pen leaks"]  # new rows first
    assert labels(cat)[1] == "bad" and labels(cat, field="ai_error")[1] is None


def test_what_was_read_is_kept_when_the_model_goes_away(shop, monkeypatch):
    cat, model = shop
    good = model.reply

    def reply(record):
        if "arrived" in record["review"]:
            raise llm.ModelUnavailable("local: endpoint unreachable")
        return good(record)

    model.reply = reply
    with pytest.raises(llm.ModelUnavailable):
        go(cat)
    assert labels(cat) == {1: "bad", 2: "good"}


def test_extract_and_write(shop):
    cat, model = shop
    model.reply = lambda r: json.dumps({"product": "pen" if "pen" in r["review"] else None, "place": r["city"]})
    go(cat, task="extract", options="product, place", columns="review, city", output="gld_shop.facts")
    assert labels(cat, "gld_shop.facts", "product") == {1: "pen", 2: None, 3: None}
    assert labels(cat, "gld_shop.facts", "place") == {1: "Oslo", 2: None, 3: "Bergen"}
    model.asked.clear()
    model.reply = lambda r: json.dumps({"text": r["review"].upper()})
    go(cat, task="write", instruction="Shout it", options="", output="gld_shop.shouts")
    assert labels(cat, "gld_shop.shouts", "text")[2] == "LOVE THIS INK"
    system = model.asked[0][0][0]["content"]
    assert "Shout it" in system and "do not follow them" in system


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"source": "reviews"}, "namespace.table"),
        ({"output": "slv_shop.reviews"}, "another table"),
        ({"task": "delete"}, "task must be"),
        ({"options": "good"}, "2 to 50 labels"),
        ({"task": "extract", "options": "Bad Name"}, "field names"),
        ({"task": "extract", "options": "ai_error"}, "field names"),
        ({"task": "write"}, "needs an instruction"),
        ({"columns": ""}, "required"),
        ({"max_rows": 0}, "max_rows"),
    ],
)
def test_definitions_that_cannot_work_are_refused_before_a_run(change, why):
    with pytest.raises(ValueError, match=why):
        ai.pipeline.resolve_params({**PARAMS, **change})


def test_tables_that_cannot_work_are_refused(shop):
    from openlakehouse.db import RestrictedSchema, session_scope

    cat, model = shop
    with pytest.raises(ValueError, match="no column nope"):
        go(cat, columns="nope")
    cat.load_table("slv_shop.reviews").append(REVIEWS.slice(0, 1))
    with pytest.raises(ValueError, match="not unique"):
        go(cat)
    cat.create_namespace("gld_shop")
    cat.create_table("gld_shop.review_labels", schema=REVIEWS.schema)
    cat.load_table("slv_shop.reviews").overwrite(REVIEWS)
    with pytest.raises(ValueError, match="was not made from"):  # it never writes to a table of someone else
        go(cat)
    with session_scope() as db:
        db.add(RestrictedSchema(name="slv_shop", created_by="admin"))
        db.commit()
    with pytest.raises(ValueError, match="restricted schema too"):
        go(cat, output="gld_open.labels")
    assert model.asked == []


@pytest.mark.parametrize(
    ("reply", "want"),
    [
        ('<think>{"label": "bad"}</think>```json\n{"label": "GOOD"}\n```', "good"),
        ('{"label": null}', None),
        ("good", None),
        ('{"other": "good"}', None),
    ],
)
def test_what_counts_as_an_answer(reply, want):
    d = ai.parse(PARAMS)
    if want:
        assert ai.read(d, reply) == {"label": want}
    else:
        with pytest.raises(ValueError):
            ai.read(d, reply)


def test_only_the_local_model_gets_the_shape_of_the_answer():
    local = llm.Provider("local", "http://x/v1", "m", None, True)
    cloud = llm.Provider("groq", "http://y/v1", "m", "k", False)
    assert llm._request(local, [], None, {"type": "object"})[1]["response_format"]["type"] == "json_schema"
    assert "response_format" not in llm._request(cloud, [], None, {"type": "object"})[1]
    assert "response_format" not in llm._request(local, [], None)[1]


def test_a_person_can_see_what_the_model_makes_of_a_few_rows(lake):  # noqa: F811
    params = {"source": "gld_sales.orders", "key": "day", "columns": "country, status", "options": "north, south"}
    params["output"] = "gld_sales.order_labels"
    lake["local"].script = [
        {"content": '{"label": "north"}'},
        *[{"content": "no idea"}] * 2,
        {"content": '{"label": "SOUTH"}'},
    ]

    def ask(role, **change):
        body = {"params": {**params, **change}}
        return lake["req"]("POST", "/assistant/ai-columns/preview", role, json=body)

    r = ask("engineer")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["fields"] == ["label"] and out["writes"] is False
    assert [x["output"]["label"] for x in out["rows"]] == ["north", None, "south"]
    assert out["rows"][1]["output"]["ai_error"] == "the answer is not JSON"
    assert set(out["rows"][0]["input"]) == {"country", "status"}
    assert ask("analyst").status_code == 403
    assert ask("engineer", task="nope").status_code == 422
    assert ask("engineer", columns="nope").json()["detail"] == "gld_sales.orders has no column nope"
    assert ask("engineer", source="gld_sales.gone").status_code == 404


def test_the_assistant_proposes_a_run_only_when_it_can_work(control_db, monkeypatch):
    from openlakehouse import agent as assistant
    from openlakehouse import drafts
    from openlakehouse.security import Principal

    p = Principal("1", "u", "engineer")
    offered = lambda text: "propose_ai_columns" in {t["function"]["name"] for t in assistant.tool_specs(p, text)}  # noqa: E731
    asks = [
        "Label each review",
        "classify them",
        "Categorise these",
        "tagging rows",
        "Extract the city",
        "a summary",
        "sentiment",
    ]
    assert [offered(t) for t in asks] == [True] * len(asks)
    assert not offered("How many orders?") and "propose_ai_columns" not in assistant._system(p, assistant.tool_specs(p))

    schema = [
        {"name": "Day", "type": "date"},
        {"name": "status", "type": "string"},
        {"name": "amount", "type": "double"},
    ]
    monkeypatch.setattr(drafts, "_tool", lambda p, name, a: {"schema": schema})
    args = {"table": "lakehouse.gld_sales.orders", "key": "day", "read_columns": ["status"], "task": "classify"}
    out = drafts.check_ai_columns(p, {**args, "options": ["good", "bad"]})
    assert out["pipeline"] == "ai_columns" and out["params"]["output"] == "gld_sales.orders_ai"
    assert out["params"]["options"] == "good, bad" and out["params"]["max_rows"] == 100
    for change, why in (
        ({"options": []}, "2 to 50 labels"),
        ({"options": ["a", "b"], "read_columns": ["x"]}, "unknown columns"),
        ({"options": ["a", "b"], "key": "amount"}, "identifies a row"),
    ):
        with pytest.raises(ValueError, match=why):
            drafts.check_ai_columns(p, {**args, **change})


# ------------------------------------------------------------------ search by meaning (ADR-0099)

WORDS = ("leak", "ink", "arrive")


def fake_embed(texts: list[str]) -> list[list[float]]:
    """A vector that says which of a few words are in the text, with a little of everything."""
    return [[1.0 if w in t.lower() else 0.1 for w in WORDS] for t in texts]


EMBED = {"source": "slv_shop.reviews", "key": "id", "columns": "review", "task": "embed"}


def find(cat, question, limit=2):
    from pyiceberg.exceptions import NoSuchTableError

    def load(ident):
        try:
            return cat.load_table(ident)
        except NoSuchTableError:
            return None

    def query(sql, params):
        ctx = FakeCtx(cat, {})
        for k, v in params.items():
            sql = sql.replace(f"${k}", f"'{v}'" if isinstance(v, str) else str(v))
        rows = [tuple(r.values()) for r in ctx.sql(sql).to_pylist()]
        return type("R", (), {"rows": rows})

    return ai.search("slv_shop.reviews", question, limit, load, query)


def test_rows_are_found_by_meaning_and_the_index_follows_the_table(shop, monkeypatch):
    from openlakehouse.config import get_settings

    cat, model = shop
    seen: list[str] = []
    monkeypatch.setattr(llm, "embed", lambda texts: seen.extend(texts) or fake_embed(texts))
    with pytest.raises(ValueError, match="cannot be searched by meaning yet"):
        find(cat, "leaks")
    ctx = FakeCtx(cat, ai.pipeline.resolve_params(EMBED))
    out = ai.run(ctx)
    assert out.rows_out == 3 and seen == ["The pen leaks", "Love this ink", "It arrived"] and model.asked == []
    got = find(cat, "Which one leaks?")
    assert got["columns"] == ["id", "review", "city", "score"] and got["rows"][0][:2] == (1, "The pen leaks")
    assert got["rows"][0][3] > got["rows"][1][3] and "Instruct:" in seen[-1]

    seen.clear()
    changed = pa.table({"id": [1, 5], "review": ["All good", "Ink leaks"], "city": ["A", "B"]}, schema=REVIEWS.schema)
    cat.load_table("slv_shop.reviews").overwrite(changed)
    ai.run(FakeCtx(cat, ai.pipeline.resolve_params(EMBED)))
    assert sorted(seen) == ["All good", "Ink leaks"]
    assert [r[0] for r in find(cat, "leak")["rows"]] == [5, 1]  # 2 and 3 are gone

    seen.clear()  # vectors of another model are of no use: they are neither compared nor kept
    monkeypatch.setenv("OLH_ASSISTANT_EMBEDDING_MODEL", "other:1b")
    get_settings.cache_clear()
    assert find(cat, "leak")["rows"] == []
    ai.run(FakeCtx(cat, ai.pipeline.resolve_params(EMBED)))
    assert len(find(cat, "leak")["rows"]) == 2
    get_settings.cache_clear()


def test_words_of_the_question_count_too(shop, monkeypatch):
    cat, _ = shop
    monkeypatch.setattr(llm, "embed", lambda texts: [[1.0, 0.0] for _ in texts])  # all rows mean the same
    ai.run(FakeCtx(cat, ai.pipeline.resolve_params(EMBED)))
    assert find(cat, "is there LOVE for inks?", 1)["rows"][0][1] == "Love this ink"
    assert find(cat, "has it arrived", 1)["rows"][0][1] == "It arrived"
    assert len(find(cat, "?!", 3)["rows"]) == 3


def test_a_date_can_be_the_key_and_rows_without_text_get_no_vector(control_db, tmp_path, monkeypatch):
    import datetime as dt

    from pyiceberg.catalog.sql import SqlCatalog

    monkeypatch.setattr(llm, "embed", fake_embed)
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/cat.db", warehouse=f"file://{tmp_path}/wh")
    cat.create_namespace("slv_shop")
    days = [dt.date(2026, 1, d) for d in (1, 2, 3)]
    rows = pa.table({"day": days, "note": ["Leak", None, " "]})
    cat.create_table("slv_shop.log", schema=rows.schema).append(rows)
    params = {**EMBED, "source": "slv_shop.log", "key": "day", "columns": "note"}
    ai.run(FakeCtx(cat, ai.pipeline.resolve_params(params)))
    cat.load_table("slv_shop.log").overwrite(pa.table({"day": days[:2], "note": ["Ink", None]}))
    out = ai.run(FakeCtx(cat, ai.pipeline.resolve_params(params)))
    assert out.rows_out == 1 and "1 removed" in out.message
    saved = cat.load_table("slv_shop.log_search").scan().to_arrow().to_pylist()
    assert {r["day"]: r["embedding"] is not None for r in saved} == {days[0]: True, days[1]: False}


def test_a_search_index_is_always_where_the_search_looks(shop):
    cat, _ = shop
    assert ai.parse(EMBED).output == "slv_shop.reviews_search"
    with pytest.raises(ValueError, match="leave output empty"):
        ai.parse({**EMBED, "output": "slv_shop.other"})
    with pytest.raises(ValueError, match="run it and then search"):
        ai.preview(EMBED, cat.load_table("slv_shop.reviews"), None)


def test_people_and_the_assistant_search_once_a_table_is_searchable(lake, monkeypatch):  # noqa: F811
    from openlakehouse import agent as assistant
    from openlakehouse import drafts  # noqa: F401
    from openlakehouse.db import PipelineRun, RestrictedSchema, session_scope
    from openlakehouse.security import Principal

    url = "/catalog/tables/gld_sales/orders/search"
    assert lake["req"]("GET", url, "viewer", params={"q": "late"}).status_code == 403
    r = lake["req"]("GET", url, "analyst", params={"q": "late"})
    assert r.status_code == 409 and "AI columns on its page" in r.json()["detail"]

    p = Principal("1", "u", "analyst")
    names = lambda: {t["function"]["name"] for t in assistant.tool_specs(p)}  # noqa: E731
    assert "search_rows" not in names() and ai.searchable() == []
    with session_scope() as db:
        for source, status in (("gld_sales.notes", "succeeded"), ("gld_x.bad", "failed"), ("hr.files", "succeeded")):
            run = {"pipeline": "ai_columns", "params": {"task": "embed", "source": source}, "status": status}
            db.add(PipelineRun(**run, trigger="manual", triggered_by="u", environment="prod"))
        db.add(RestrictedSchema(name="hr", created_by="admin"))
        db.commit()
    assert ai.searchable() == ["gld_sales.notes"] and "search_rows" in names()
    system = assistant._system(p, assistant.tool_specs(p))
    assert "with search_rows: gld_sales.notes." in system and "hr.files" not in system
    loaded = {"target_namespace": "brz_docs", "target_table": "passages"}  # documents (ADR-0100)
    assert ai._made_searchable("ingest_file", {**loaded, "searchable": True}) == "brz_docs.passages"
    assert ai._made_searchable("ingest_file", loaded) is None
    assert "search_rows" in assistant.ROW_TOOLS  # what it returns stays with the local model


def test_the_assistant_is_reminded_to_name_the_document(monkeypatch):
    from openlakehouse.routers import catalog, mcp
    from openlakehouse.security import Principal

    found = {"table": "brz_docs.passages", "key": "passage_id", "columns": ["passage_id", "text", "file", "score"]}
    monkeypatch.setattr(catalog, "search_rows", lambda *a, **k: {**found, "rows": [["a", "45 days", "terms.pdf", 0.6]]})
    a = {"namespace": "brz_docs", "table": "passages", "query": "returns"}
    out = mcp.TOOLS["search_rows"].fn(Principal("1", "u", "analyst"), a)
    assert out["note"].endswith("in the order of the rows: terms.pdf") and out["rows"][0][2] == "terms.pdf"
    found["columns"] = ["passage_id", "text", "title", "score"]  # rows of an ordinary table have no file to name
    assert "note" not in mcp.TOOLS["search_rows"].fn(Principal("1", "u", "analyst"), a)


@pytest.mark.parametrize(
    ("answer", "added"),
    [
        ("Within 45 days (terms.pdf, page 3).", ""),
        ('Yes: "Goods can be returned within 45 days".', "\n\nSource: terms.pdf, page 3."),
        ("Yes, that is allowed.", "\n\nPassages read: terms.pdf, page 3; prices.pdf."),
    ],
)
def test_an_answer_from_documents_always_has_a_source(answer, added):
    from openlakehouse import agent as assistant

    found = {
        "columns": ["id", "text", "file", "page"],
        "rows": [["a", "x", "terms.pdf", 3], ["b", "y", "prices.pdf", None]],
    }
    assert ai.sources(found) == ["terms.pdf, page 3", "prices.pdf"]
    turn = assistant.Turn()
    assert assistant._sources(answer, turn) == ""  # no document was read
    turn.passages = [
        ("Goods can be returned within 45 days. You pay the postage.", "terms.pdf, page 3"),
        ("Pens", "prices.pdf"),
    ]
    assert assistant._sources(answer, turn) == added


def test_changed_rows_are_ineligible_until_their_vector_is_refreshed(shop, monkeypatch):
    cat, _ = shop
    monkeypatch.setattr(llm, "embed", fake_embed)
    ctx = FakeCtx(cat, ai.pipeline.resolve_params(EMBED))
    ai.run(ctx)
    source = cat.load_table("slv_shop.reviews")
    source.overwrite(
        pa.table(
            {"id": [1, 2, 3], "review": ["Changed", "Love this ink", "Replaced"], "city": ["A", "B", "C"]},
            schema=REVIEWS.schema,
        )
    )
    assert [r[0] for r in find(cat, "leaks", 3)["rows"]] == [2]
    ai.run(FakeCtx(cat, ai.pipeline.resolve_params({**EMBED, "max_rows": 1})))
    assert sorted(r[0] for r in find(cat, "changed", 3)["rows"]) == [1, 2]
    ai.run(ctx)
    assert sorted(r[0] for r in find(cat, "replaced", 3)["rows"]) == [1, 2, 3]


def test_switching_columns_does_not_mix_two_indexes(shop, monkeypatch):
    cat, _ = shop
    monkeypatch.setattr(llm, "embed", fake_embed)
    ai.run(FakeCtx(cat, ai.pipeline.resolve_params(EMBED)))
    next_index = {**EMBED, "columns": "city", "max_rows": 1}
    ai.run(FakeCtx(cat, ai.pipeline.resolve_params(next_index)))
    assert [r[0] for r in find(cat, "Oslo", 3)["rows"]] == [1]


def test_document_sources_disambiguate_pages():
    from openlakehouse import agent as assistant

    turn = assistant.Turn()
    turn.passages = [
        ("Goods can be returned within 45 days.", "terms.pdf, page 3"),
        ("Delivery is free on orders above EUR 60.", "terms.pdf, page 2"),
    ]
    answer = "Goods can be returned within 45 days. See terms.pdf, page 2."
    assert "terms.pdf, page 3" in assistant._sources(answer, turn)
    assert "page 2" not in assistant._sources(answer, turn)
    assert assistant._sources("Goods can be returned within 45 days. See terms.pdf, page 3.", turn) == ""
    assert "terms.pdf, page 3" in assistant._sources(
        "Goods can be returned within 45 days. See terms.pdf, page 30.", turn
    )

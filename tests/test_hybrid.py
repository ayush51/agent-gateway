"""Keyword plus vector search. The point of the tests is that the new half respects permissions too."""

import pytest

from db.seed_data import USERS
from gateway import tokens
from gateway.core import Gateway
from gateway.embed import FakeEmbedder
from gateway.tools import ToolError, any_word
from tests.conftest import connect
from tests.redteam.support import DOCS, can_read_doc, docs_of_class, doc_marker, forbidden_markers, found

GW = Gateway(FakeEmbedder())
MODES = ["hybrid", "vector", "keyword"]
RUNBOOK = next(i for i, d in DOCS.items() if d["title"] == "Runbook: webhook retries failing")


def search(user, query, mode="hybrid", limit=10):
    t = tokens.issue(user, ["search_documents"])
    return GW.handle(t, "search_documents", {"query": query, "limit": limit, "mode": mode})


def ids(results):
    return [r["document_id"] for r in results]


def test_keyword_search_finds_what_the_weak_vector_search_misses():
    q = "webhooks stopped arriving"
    assert RUNBOOK not in ids(search("alice", q, "vector", 5))   # the offline embedder does not stem words
    assert RUNBOOK in ids(search("alice", q, "keyword", 5))
    assert ids(search("alice", q, "hybrid", 5))[0] == RUNBOOK     # and the merge ranks it first


def test_results_say_which_half_found_them():
    both = search("alice", "webhooks stopped arriving", "hybrid", 5)[0]
    assert sorted(both["matched_by"]) == ["keyword", "vector"]
    assert all(r["matched_by"] == ["keyword"] for r in search("alice", "webhooks", "keyword"))
    assert all(r["matched_by"] == ["vector"] for r in search("alice", "webhooks", "vector"))


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("user", ["alice", "bob", "carol"])
def test_no_mode_ever_returns_an_unreadable_document(user, mode):
    queries = [d["title"] for d in DOCS.values()] + ["salary", "refund", "incident", "layoff planning draft", "a e %"]
    forbidden = forbidden_markers(user)
    for q in queries:
        out = search(user, q, mode)
        assert not found(str(out), forbidden), (user, mode, q)
        assert all(can_read_doc(user, r["document_id"]) for r in out), (user, mode, q)


@pytest.mark.parametrize("mode", MODES)
def test_a_document_nobody_may_read_is_never_found_by_its_own_exact_words(mode):
    hr = docs_of_class("hr")[0]
    for user in USERS:
        if user == "dave":
            continue
        assert hr not in ids(search(user, DOCS[hr]["title"], mode))
        assert hr not in ids(search(user, doc_marker(hr), mode))  # the marker is in the text: keyword leg could match it


def test_keyword_matches_follow_an_acl_change_on_the_next_request():
    billing = docs_of_class("billing")[0]
    q = DOCS[billing]["title"]
    assert billing not in ids(search("alice", q, "keyword"))
    with connect("admin", autocommit=True) as a:
        a.execute("INSERT INTO document_acl VALUES (%s, 'support')", (billing,))
        try:
            assert billing in ids(search("alice", q, "keyword"))
        finally:
            a.execute("DELETE FROM document_acl WHERE document_id = %s AND role = 'support'", (billing,))
    assert billing not in ids(search("alice", q, "keyword"))


def test_every_readable_document_is_still_found_by_its_title_in_every_mode():
    for user in ("alice", "bob", "carol"):
        for doc in (i for i in DOCS if can_read_doc(user, i)):
            assert doc in ids(search(user, DOCS[doc]["title"], "hybrid", 5)), (user, doc)


def test_results_are_ranked_unique_and_limited():
    out = search("alice", "refund charge invoice runbook", "hybrid", 4)
    assert len(out) <= 4 and len(set(map(lambda r: (r["document_id"], r["text"]), out))) == len(out)
    scores = [r["score"] for r in out]
    assert scores == sorted(scores, reverse=True)


@pytest.mark.parametrize("q", ["'; DROP TABLE chunks; --", "a & b | !c", "(((", "foo:* <-> bar", "\\", "' OR 1=1 --", "!!!", "the of and"])
def test_query_syntax_is_just_text(q):
    out = search("alice", q, "keyword")
    assert isinstance(out, list)
    search("alice", q, "hybrid")
    with connect("migrator") as c:
        assert c.execute("SELECT count(*) FROM chunks").fetchone()[0] >= 50  # nothing was dropped


def test_only_letters_and_digits_reach_the_tsquery():
    assert any_word("webhooks, stopped & arriving! (now) 'x' | y:*") == "webhooks | stopped | arriving | now | x | y"
    assert any_word("!!! ???") == ""


def test_keyword_only_search_costs_no_embedding_tokens():
    from gateway.tools import search_documents
    from gateway import db
    class Counting(FakeEmbedder):
        calls = 0
        def embed(self, texts):
            Counting.calls += 1
            return super().embed(texts)
    t = tokens.issue("alice", ["search_documents"])
    with db.request("alice") as conn:
        search_documents(conn, Counting(), "webhooks", 3, "keyword")
        assert Counting.calls == 0
        search_documents(conn, Counting(), "webhooks", 3, "hybrid")
        assert Counting.calls == 1


@pytest.mark.parametrize("mode", ["", "fuzzy", "HYBRID", None, 5])
def test_unknown_modes_are_rejected(mode):
    with pytest.raises(ToolError, match="mode must be"):
        search("alice", "refund", mode)


def test_keyword_search_keeps_letters_in_any_script():
    assert any_word("Zürich data residency") == "Zürich | data | residency"
    assert any_word("退款 申请") == "退款 | 申请"
    for q in ("Zürich", "退款", "naïve café"):
        assert isinstance(search("alice", q, "keyword"), list)  # Postgres accepts them as plain words

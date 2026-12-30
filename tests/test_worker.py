"""M3: documents arrive through a background queue, and permissions apply the moment they land."""

import json

import pytest

from gateway import tokens
from gateway.core import Gateway
from gateway.embed import FakeEmbedder
from gateway.worker import CLAIM, MAX_ATTEMPTS, claim_params, finish, run_once
from tests.conftest import connect

GW = Gateway(FakeEmbedder())
EMB = FakeEmbedder()


def doc(ident="DOC-TEST-1", roles=("support",), body="Zorblax calibration procedure for the flux capacitor."):
    return {"id": ident, "title": "Zorblax calibration", "body": body, "classification": "support_kb", "roles": list(roles)}


def enqueue(payload, kind="ingest_document"):
    with connect("migrator", autocommit=True) as c:
        return c.execute("INSERT INTO jobs (kind, payload) VALUES (%s, %s) RETURNING id", (kind, json.dumps(payload))).fetchone()[0]


def job(job_id):
    with connect("migrator") as c:
        return c.execute("SELECT status, attempts, error FROM jobs WHERE id = %s", (job_id,)).fetchone()


def found_by(user, query="Zorblax calibration flux capacitor"):
    t = tokens.issue(user, ["search_documents"])
    return {r["document_id"] for r in GW.handle(t, "search_documents", {"query": query, "limit": 10})}


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setenv("RETRY_BACKOFF_SECONDS", "0")  # tests that want backoff set it themselves


@pytest.fixture(autouse=True)
def clean():
    def wipe():
        with connect("migrator", autocommit=True) as c:
            c.execute("DELETE FROM documents WHERE id LIKE 'DOC-TEST-%'")
            c.execute("DELETE FROM jobs WHERE payload->>'id' LIKE 'DOC-TEST-%' OR kind = 'mystery'")
    wipe()
    yield
    wipe()


@pytest.fixture
def worker():
    with connect("worker", autocommit=True) as c:
        # Other tests may leave queued jobs behind; this test file only cares about its own.
        yield c


def drain(conn):
    n = 0
    while run_once(conn, EMB):
        n += 1
    return n


def test_a_queued_document_becomes_searchable_for_the_right_people_only(worker):
    jid = enqueue(doc())
    assert "DOC-TEST-1" not in found_by("alice")  # queued, not ingested yet
    drain(worker)
    assert job(jid)[0] == "done"
    assert "DOC-TEST-1" in found_by("alice")
    assert "DOC-TEST-1" not in found_by("bob")


def test_ingestion_is_audited_with_cost_and_latency(worker):
    enqueue(doc())
    drain(worker)
    with connect("migrator") as c:
        row = c.execute(
            "SELECT allowed, latency_ms, cost_tokens FROM audit_log WHERE tool = 'ingest_document' "
            "AND detail->>'document' = 'DOC-TEST-1' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row[0] is True and row[1] > 0 and row[2] == 0  # the fake embedder costs nothing


def test_ingesting_twice_replaces_instead_of_duplicating(worker):
    enqueue(doc())
    enqueue(doc(body="Zorblax calibration procedure, revised for the flux capacitor."))
    drain(worker)
    with connect("migrator") as c:
        assert c.execute("SELECT count(*) FROM documents WHERE id = 'DOC-TEST-1'").fetchone()[0] == 1
        assert c.execute("SELECT count(*) FROM chunks WHERE document_id = 'DOC-TEST-1'").fetchone()[0] == 1


def test_a_bad_job_is_retried_then_marked_failed_and_the_queue_moves_on(worker):
    bad = enqueue(doc("DOC-TEST-BAD", roles=("no_such_role",)))
    good = enqueue(doc("DOC-TEST-2"))
    drain(worker)
    status, attempts, error = job(bad)
    assert (status, attempts) == ("failed", MAX_ATTEMPTS) and error
    assert job(good)[0] == "done"


def test_unknown_job_kinds_fail_without_crashing_the_worker(worker):
    jid = enqueue({"id": "x"}, kind="mystery")
    drain(worker)
    assert job(jid)[0] == "failed" and "unknown job kind" in job(jid)[2]


def test_a_claimed_job_cannot_be_claimed_again(worker):
    jid = enqueue(doc())
    with connect("worker", autocommit=True) as other:
        first = worker.execute(CLAIM, claim_params()).fetchone()
        second = other.execute(CLAIM, claim_params()).fetchone()
    assert first[0] == jid and (second is None or second[0] != jid)
    with connect("worker", autocommit=True) as c:
        drain(c)  # clean up the claimed job


def test_a_job_abandoned_by_a_crashed_worker_is_picked_up_again(worker):
    jid = enqueue(doc())
    worker.execute(CLAIM, claim_params())  # claimed, then the worker "crashes"
    assert job(jid)[0] == "running"
    with connect("migrator", autocommit=True) as c:
        c.execute("UPDATE jobs SET updated_at = now() - interval '10 minutes' WHERE id = %s", (jid,))
    drain(worker)
    assert job(jid)[0] == "done"


def test_the_worker_role_cannot_read_audit_or_change_permissions(worker):
    import psycopg
    for sql in ["SELECT * FROM audit_log", "INSERT INTO user_roles VALUES ('dave', 'finance')", "DELETE FROM tickets"]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            worker.execute(sql)


# ---- review fixes ------------------------------------------------------------------------------

def test_a_failed_job_waits_before_it_is_retried(worker, monkeypatch):
    monkeypatch.setenv("RETRY_BACKOFF_SECONDS", "30")
    bad = enqueue(doc("DOC-TEST-BAD", roles=("no_such_role",)))
    assert run_once(worker, EMB)            # attempt 1 fails
    assert job(bad)[:2] == ("queued", 1)
    assert not run_once(worker, EMB)        # not retried straight away
    with connect("migrator", autocommit=True) as c:
        c.execute("UPDATE jobs SET updated_at = now() - interval '31 seconds' WHERE id = %s", (bad,))
    assert run_once(worker, EMB) and job(bad)[1] == 2  # retried once the wait is over


def test_a_worker_that_lost_its_claim_cannot_overwrite_the_newer_outcome(worker):
    jid = enqueue(doc())
    first = worker.execute(CLAIM, claim_params()).fetchone()           # worker A, attempt 1
    with connect("migrator", autocommit=True) as c:                     # A goes quiet for too long
        c.execute("UPDATE jobs SET updated_at = now() - interval '10 minutes' WHERE id = %s", (jid,))
    drain(worker)                                                       # worker B reclaims and finishes it
    assert job(jid)[0] == "done"
    assert finish(worker, jid, first[3], "queued", "late failure from A") is False
    assert job(jid)[0] == "done"


def test_a_huge_paragraph_is_split_into_bounded_chunks(worker):
    from gateway.ingest import CHUNK_CHARS
    enqueue(doc(body="Sentence about zorblax calibration. " * 400))
    drain(worker)
    with connect("migrator") as c:
        sizes = [r[0] for r in c.execute("SELECT length(text) FROM chunks WHERE document_id = 'DOC-TEST-1'")]
    assert len(sizes) > 1 and max(sizes) <= CHUNK_CHARS


def test_an_empty_document_is_stored_without_calling_the_embedder(worker):
    class Refuses(FakeEmbedder):
        def embed(self, texts):
            raise AssertionError("embedder called for an empty document")
    enqueue(doc(body="   \n\n  "))
    while run_once(worker, Refuses()):
        pass
    with connect("migrator") as c:
        assert c.execute("SELECT count(*) FROM documents WHERE id = 'DOC-TEST-1'").fetchone()[0] == 1
        assert c.execute("SELECT count(*) FROM chunks WHERE document_id = 'DOC-TEST-1'").fetchone()[0] == 0

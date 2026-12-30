"""Background ingestion worker. Pulls jobs from a Postgres table.

FOR UPDATE SKIP LOCKED lets several workers run at once without taking the same job.
A failed job waits attempts x RETRY_BACKOFF_SECONDS before it is tried again, so a rate limit
is not hammered three times in a second. A job that crashes a worker is picked up again after
STALE_AFTER, up to MAX_ATTEMPTS. The attempt number is the claim: only the worker holding the
current attempt may mark the job done or failed, so a slow worker cannot overwrite a newer one.
Runs as the worker database role: it can write documents and chunks, nothing else.
"""

import argparse
import logging
import os
import time

import psycopg
from psycopg.types.json import Jsonb

from gateway.config import conninfo
from gateway.embed import get_embedder
from gateway.ingest import ingest_document

MAX_ATTEMPTS = 3
STALE_AFTER = "5 minutes"

log = logging.getLogger("worker")

CLAIM = f"""
UPDATE jobs SET status = 'running', attempts = attempts + 1, updated_at = now()
WHERE id = (
    SELECT id FROM jobs
    WHERE ((status = 'queued' AND updated_at <= now() - make_interval(secs => attempts * %(backoff)s))
           OR (status = 'running' AND updated_at < now() - interval '{STALE_AFTER}'))
      AND attempts < %(max)s
    ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1)
RETURNING id, kind, payload, attempts
"""

FINISH = "UPDATE jobs SET status = %s, error = %s, updated_at = now() WHERE id = %s AND attempts = %s AND status = 'running'"


def claim_params() -> dict:
    return {"max": MAX_ATTEMPTS, "backoff": float(os.environ.get("RETRY_BACKOFF_SECONDS", "30"))}


def finish(conn, job_id: int, attempts: int, status: str, error: str | None) -> bool:
    """Record the outcome only if this worker still holds the claim. Returns False if it lost it."""
    return conn.execute(FINISH, (status, error, job_id, attempts)).rowcount == 1


GIVE_UP = f"""
UPDATE jobs SET status = 'failed', error = 'worker stopped responding', updated_at = now()
WHERE status = 'running' AND attempts >= %s AND updated_at < now() - interval '{STALE_AFTER}'
"""


def run_once(conn, embedder) -> bool:
    """Handle at most one job. conn must be autocommit. Returns False when the queue is empty."""
    conn.execute(GIVE_UP, (MAX_ATTEMPTS,))
    job = conn.execute(CLAIM, claim_params()).fetchone()
    if job is None:
        return False
    job_id, kind, payload, attempts = job
    start = time.perf_counter()
    try:
        if kind != "ingest_document":
            raise ValueError(f"unknown job kind {kind!r}")
        tokens = ingest_document(conn, payload, embedder)
    except Exception as e:  # a bad job must not stop the worker
        log.warning("job %s failed (attempt %s): %s", job_id, attempts, e)
        status = "failed" if attempts >= MAX_ATTEMPTS else "queued"
        if finish(conn, job_id, attempts, status, f"{type(e).__name__}: {e}"[:500]):
            _audit(conn, job_id, payload, False, f"{type(e).__name__}", start, 0)
        return True
    if finish(conn, job_id, attempts, "done", None):
        _audit(conn, job_id, payload, True, "", start, tokens)
    else:  # another worker reclaimed it after STALE_AFTER; its outcome is the one that counts
        log.warning("job %s was reclaimed by another worker; leaving its status alone", job_id)
    return True


def _audit(conn, job_id, payload, allowed, reason, start, tokens) -> None:
    usd = tokens / 1_000_000 * float(os.environ.get("EMBED_USD_PER_MTOK", "0"))
    conn.execute(
        "INSERT INTO audit_log (user_id, tool, allowed, reason, latency_ms, cost_tokens, cost_usd, detail) "
        "VALUES ('worker', 'ingest_document', %s, %s, %s, %s, %s, %s)",
        (
            allowed, reason, round((time.perf_counter() - start) * 1000, 2), tokens, usd,
            Jsonb({"job": job_id, "document": payload.get("id") if isinstance(payload, dict) else None}),
        ),
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--drain", action="store_true", help="exit when the queue is empty")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    embedder = get_embedder()
    delay = float(os.environ.get("WORKER_DELAY_SECONDS", "0"))  # pace a rate-limited provider
    with psycopg.connect(conninfo("worker"), autocommit=True) as conn:
        done = 0
        while True:
            if run_once(conn, embedder):
                done += 1
                time.sleep(delay)
            elif args.drain:
                log.info("queue empty, %s jobs handled", done)
                return
            else:
                time.sleep(1)


if __name__ == "__main__":
    main()

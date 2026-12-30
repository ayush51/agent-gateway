"""Connection pool for the gateway role, and the per-request identity switch."""

import atexit
import threading
from contextlib import contextmanager

from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool

from gateway.config import conninfo

_pool: ConnectionPool | None = None
_lock = threading.Lock()


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        with _lock:  # without the lock, two first requests in two threads could open two pools
            if _pool is None:
                _pool = ConnectionPool(
                    conninfo("gateway"), min_size=1, max_size=5, configure=register_vector, open=True
                )
                atexit.register(_pool.close)
    return _pool


@contextmanager
def request(user_id: str):
    """One transaction that runs as this user.

    set_config(..., true) lasts until the transaction ends, so a pooled connection can
    never carry one user's identity into the next request. Row-level security reads it.
    """
    with pool().connection() as conn:
        conn.execute("SELECT set_config('app.user_id', %s, true)", (user_id,))
        conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")  # keep k results after RLS
        yield conn


@contextmanager
def plain():
    """A transaction with no user identity. Used to audit calls that never got that far."""
    with pool().connection() as conn:
        yield conn

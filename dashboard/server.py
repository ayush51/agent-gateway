"""A small read-only dashboard for the audit log. No login: bind it to localhost only."""

import os
from pathlib import Path

import psycopg
import uvicorn
from starlette.applications import Starlette
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from dashboard import queries
from gateway.config import conninfo

PAGE = Path(__file__).parent / "index.html"


def _db():
    return psycopg.connect(conninfo("dashboard_ro"), autocommit=True)


def index(request):  # sync: Starlette runs it in a thread
    return FileResponse(PAGE)


def api_summary(request):  # sync: Starlette runs it in a thread
    hours = request.query_params.get("hours")
    try:
        since = int(hours) if hours else None
    except ValueError:
        return JSONResponse({"error": "hours must be a number"}, status_code=400)
    with _db() as conn:
        return JSONResponse(queries.summary(conn, since))


def api_audit(request):  # sync: Starlette runs it in a thread
    q = request.query_params
    allowed = {"true": True, "false": False}.get(q.get("allowed", ""))
    try:
        limit = int(q.get("limit", 100))
    except ValueError:
        return JSONResponse({"error": "limit must be a number"}, status_code=400)
    with _db() as conn:
        rows = queries.audit(conn, q.get("user") or None, q.get("tool") or None, allowed, limit)
    return JSONResponse(rows)


app = Starlette(routes=[Route("/", index), Route("/api/summary", api_summary), Route("/api/audit", api_audit)])

if __name__ == "__main__":
    uvicorn.run(app, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8080")))

"""One structured JSON line per request, on stderr.

Fields: request_id, user, client, tool, outcome, allowed, reason, latency_ms, cost_tokens, cost_usd,
shadow. The same request_id is stored in the audit row, so a log line and its audit row can be joined.

What is never logged: tokens, tool arguments, tool results, or exception messages (a database error
message can quote data). Only the exception's type is recorded.
"""

import json
import logging
import sys
import time

log = logging.getLogger("gateway.request")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + "Z",
                "level": record.levelname, "event": record.getMessage()}
        data.update(getattr(record, "fields", {}))
        return json.dumps(data, separators=(",", ":"), default=str)


def configure() -> None:
    """Call once from a process entry point. Importing the library never touches logging."""
    if log.handlers:
        return
    handler = logging.StreamHandler(sys.stderr)  # stderr, because stdout carries the MCP protocol on stdio
    handler.setFormatter(JsonFormatter())
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False


def event(name: str, level: int = logging.INFO, **fields) -> None:
    log.log(level, name, extra={"fields": fields})

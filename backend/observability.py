import json
import logging
import time
import uuid
from contextlib import contextmanager


log = logging.getLogger("setuhaul")


def new_trace_id() -> str:
    return uuid.uuid4().hex


def event(name: str, trace_id: str, **fields) -> None:
    safe = {k: v for k, v in fields.items() if k not in {"access_token", "message_text"}}
    log.info(json.dumps({"event": name, "trace_id": trace_id, **safe}, default=str))


@contextmanager
def span(name: str, trace_id: str, **fields):
    started = time.perf_counter()
    event(name + ".start", trace_id, **fields)
    try:
        yield
    except Exception as exc:
        event(name + ".error", trace_id, error_type=type(exc).__name__)
        raise
    finally:
        event(name + ".end", trace_id, duration_ms=round((time.perf_counter() - started) * 1000, 2))


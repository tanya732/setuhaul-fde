import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .config import ROOT, settings


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(path: Path | None = None) -> sqlite3.Connection:
    db = sqlite3.connect(path or settings().db_path, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=10000")
    return db


def migrate(path: Path | None = None) -> None:
    with connect(path) as db:
        for migration in ("001_runtime_tables.sql", "002_scheduling_policy.sql", "003_operations_cases.sql", "004_approval_requests.sql"):
            db.executescript((ROOT / "sql" / migration).read_text())


@contextmanager
def write_transaction(path: Path | None = None):
    db = connect(path)
    try:
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def row_dict(row):
    return dict(row) if row is not None else None


def append_history(session_id: str, role: str, content) -> None:
    with write_transaction() as db:
        seq = db.execute(
            "SELECT COALESCE(MAX(sequence_no),0)+1 FROM conversation_history WHERE session_id=?",
            (session_id,),
        ).fetchone()[0]
        db.execute("INSERT INTO conversation_history VALUES (?,?,?,?,?)",
                   (session_id, seq, role, json.dumps(content, default=str), now_iso()))


def load_history(session_id: str, limit: int = 30) -> list[dict]:
    with connect() as db:
        rows = db.execute(
            "SELECT role,content_json FROM conversation_history WHERE session_id=? "
            "ORDER BY sequence_no DESC LIMIT ?", (session_id, limit)).fetchall()
    return [{"role": r["role"], "content": json.loads(r["content_json"])} for r in reversed(rows)]


def audit_tool(trace_id: str, session_id: str, principal, tool: str,
               arguments: dict, result: dict) -> None:
    import uuid
    with write_transaction() as db:
        db.execute(
            "INSERT INTO tool_audit VALUES (?,?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, trace_id, session_id, principal.subject, principal.role,
             tool, json.dumps(arguments, default=str), result.get("code", "OK"),
             json.dumps(result, default=str), now_iso()),
        )


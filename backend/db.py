import json
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .config import PROTECTED_DBS, ROOT, RUNTIME_DB, SNAPSHOT_DB, settings


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ProtectedDatabaseError(RuntimeError):
    pass


def connect(path: Path | None = None) -> sqlite3.Connection:
    target = Path(path or settings().db_path).resolve()
    if target in {protected.resolve() for protected in PROTECTED_DBS}:
        raise ProtectedDatabaseError(
            f"{target} is the supplied snapshot and must not be modified. "
            "Point SETUHAUL_DB_PATH at a working copy, or leave it unset to use "
            f"{RUNTIME_DB.relative_to(ROOT)}."
        )
    db = sqlite3.connect(target, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=10000")
    return db


def ensure_runtime_db(path: Path | None = None) -> Path:
    """Create the working copy from the supplied snapshot the first time the app runs."""
    target = Path(path or settings().db_path)
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SNAPSHOT_DB, target)
    return target


def driver_session_id(driver_id: str) -> str:
    """Every driver has one persistent conversation, keyed by driver ID."""
    return f"driver:{driver_id}"


def migrate(path: Path | None = None) -> None:
    with connect(path) as db:
        for migration in ("001_runtime_tables.sql", "002_scheduling_policy.sql", "003_operations_cases.sql", "004_approval_requests.sql",
                          "005_coordinator_tools.sql", "006_capacity_requests.sql"):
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


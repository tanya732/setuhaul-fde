"""Replace the app's working database with a fresh copy of the supplied snapshot.

Run from the project root with the API stopped:

    python -m scripts.reset_runtime_db
"""
import shutil

from backend.config import SNAPSHOT_DB, settings
from backend.db import migrate


def main():
    target = settings().db_path
    if target.resolve() == SNAPSHOT_DB.resolve():
        raise SystemExit("Refusing to overwrite the supplied snapshot.")
    target.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        target.with_name(target.name + suffix).unlink(missing_ok=True)
    shutil.copy2(SNAPSHOT_DB, target)
    migrate(target)
    print(f"Working database reset from {SNAPSHOT_DB.name} -> {target}")


if __name__ == "__main__":
    main()

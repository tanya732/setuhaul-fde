import os
import shutil
import tempfile
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
TEST_DIR = Path(tempfile.mkdtemp(prefix="setuhaul-tests-"))
TEST_DB = TEST_DIR / "setuhaul-test.db"
shutil.copy2(ROOT / "data" / "setuhaul.db", TEST_DB)
os.environ["SETUHAUL_DB_PATH"] = str(TEST_DB)
os.environ["SETUHAUL_AUTH_MODE"] = "demo"
os.environ["SETUHAUL_AGENT_MODE"] = "deterministic"
os.environ["SETUHAUL_DEMO_START"] = ""
os.environ["SETUHAUL_UI_REFRESH_SECONDS"] = "0"
os.environ["SETUHAUL_JWT_SECRET"] = "test-signing-secret-for-isolated-fixtures"


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(TEST_DIR, ignore_errors=True)



@pytest.fixture
def scheduling_db(tmp_path, monkeypatch):
    from backend.config import settings
    from backend.db import migrate

    path = tmp_path / "scheduling.db"
    shutil.copy2(ROOT / "data" / "setuhaul.db", path)
    monkeypatch.setattr(settings(), "db_path", path)
    migrate()
    return path

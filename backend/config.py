from functools import lru_cache
import os
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel


ROOT = Path(__file__).resolve().parents[1]
# Values already set in the environment (for example by tests) take precedence over .env.
load_dotenv(ROOT / ".env", override=False)

# The supplied snapshot. The app never writes to it; it runs against a working copy.
SNAPSHOT_DB = ROOT / "data" / "setuhaul.db"
RUNTIME_DB = ROOT / "data" / "runtime" / "setuhaul-runtime.db"
PROTECTED_DBS = (SNAPSHOT_DB, ROOT / "SetuHaul_Data_Package" / "setuhaul_freight_operations.db")


def _path(value: str | None, default: Path) -> Path:
    if not value:
        return default
    path = Path(value).expanduser()
    return path if path.is_absolute() else ROOT / path


class Settings(BaseModel):
    db_path: Path = _path(os.getenv("SETUHAUL_DB_PATH"), RUNTIME_DB)
    auth_mode: str = os.getenv("SETUHAUL_AUTH_MODE", "demo")
    jwt_secret: str = os.getenv("SETUHAUL_JWT_SECRET", "local-development-only")
    agent_mode: str = os.getenv("SETUHAUL_AGENT_MODE", "deterministic")
    demo_start: str = os.getenv("SETUHAUL_DEMO_START", "")
    notification_mode: str = os.getenv("SETUHAUL_NOTIFICATION_MODE", "simulated")
    notification_recipients: str = os.getenv("SETUHAUL_NOTIFICATION_RECIPIENTS", "{}")
    coordinator_url: str = os.getenv("SETUHAUL_COORDINATOR_URL", "http://localhost:8502")
    smtp_host: str = os.getenv("SETUHAUL_SMTP_HOST", "")
    smtp_port: int = int(os.getenv("SETUHAUL_SMTP_PORT", "587"))
    smtp_sender: str = os.getenv("SETUHAUL_SMTP_SENDER", "")
    smtp_username: str = os.getenv("SETUHAUL_SMTP_USERNAME", "")
    smtp_password: str = os.getenv("SETUHAUL_SMTP_PASSWORD", "")
    hold_ttl_seconds: int = int(os.getenv("SETUHAUL_HOLD_TTL_SECONDS", "300"))


@lru_cache(maxsize=1)
def settings() -> Settings:
    return Settings()

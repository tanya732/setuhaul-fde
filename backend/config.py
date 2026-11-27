from functools import lru_cache
import os
from pathlib import Path

from pydantic import BaseModel


ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseModel):
    db_path: Path = Path(os.getenv("SETUHAUL_DB_PATH", ROOT / "data" / "setuhaul.db"))
    auth_mode: str = os.getenv("SETUHAUL_AUTH_MODE", "demo")
    jwt_secret: str = os.getenv("SETUHAUL_JWT_SECRET", "local-development-only")
    agent_mode: str = os.getenv("SETUHAUL_AGENT_MODE", "deterministic")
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


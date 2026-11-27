"""Create a separate copy of the snapshot for the multi-day disruption demo."""
import argparse
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import app
from backend.auth import issue_demo_token
from backend.config import ROOT, settings
from backend.db import migrate, write_transaction


FACILITY = "FAC-JAI-01"
URGENT = "SHP1013"
FLEXIBLE = "SHP1017"
CRITICAL = "SHP1015"
RESERVED = "SLOT-DEMO-RESERVED"
LATER = "SLOT-DEMO-LATER"



def seed_disruption(coordinator):
    now = datetime.now(timezone.utc)
    with write_transaction() as db:
        for slot_id, day in [(RESERVED, "2026-08-06"), (LATER, "2026-08-07")]:
            db.execute(
                "INSERT INTO appointment_slots VALUES (?,?,'DOCK-JAI-D1',?,?,'OPEN',NULL,?)",
                (slot_id, FACILITY, f"{day}T13:00:00+05:30", f"{day}T14:00:00+05:30", now.isoformat()),
            )
        db.execute("UPDATE appointments SET slot_id=? WHERE shipment_id=? AND is_current=1",
                   (RESERVED, FLEXIBLE))
    for day in ("2026-08-05", "2026-08-06", "2026-08-07"):
        result = coordinator.put(f"/operations/facilities/{FACILITY}/schedule/{day}",
                                 json={"valid_until": (now + timedelta(days=1)).isoformat()})
        assert result.status_code == 200
    closure = coordinator.post(f"/operations/facilities/{FACILITY}/closures", json={
        "scope": "facility", "starts_at": "2026-08-05T00:00:00+05:30",
        "ends_at": "2026-08-06T00:00:00+05:30", "reason": "Flooding",
    })
    assert closure.status_code == 200
    for shipment, urgency, tags, deadline in (
        (URGENT, "urgent", ["perishable"], "2026-08-06T14:00:00+05:30"),
        (FLEXIBLE, "routine", [], "2026-08-07T15:00:00+05:30"),
        (CRITICAL, "emergency", ["medical", "temperature_controlled"], "2026-08-06T18:00:00+05:30"),
    ):
        result = coordinator.put(f"/operations/shipments/{shipment}/policy", json={
            "urgency": urgency, "cargo_tags": tags, "latest_unload_by": deadline,
            "deadline_source": "Receiving team", "verified_eta": "2026-08-05T12:00:00+05:30",
            "reason": "Dispatch and receiver verified",
        })
        assert result.status_code == 200, result.text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    path = args.destination.expanduser().resolve()
    if path.exists():
        parser.error("Choose a new destination database file")
    with (ROOT / "data" / "setuhaul.db").open("rb") as source, path.open("xb") as target:
        shutil.copyfileobj(source, target)
    settings().db_path = path
    migrate()
    token = issue_demo_token("coordinator-fac-jai-01", "operations", facility_id=FACILITY)
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as client:
        seed_disruption(client)
    print(f"Prepared scenario database: {path}")


if __name__ == "__main__":
    main()

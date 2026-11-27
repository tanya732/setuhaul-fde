import uuid
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from backend.app import app
from backend.auth import Principal
from backend.db import connect
from backend.tools import find_feasible_slots, hold_slot


def driver(driver_id="DRV013"):
    return Principal(subject="test-" + driver_id, role="driver", driver_id=driver_id)


def test_feasible_slots_are_structured_offers(scheduling_db):
    with connect() as db:
        db.execute("UPDATE eta_updates SET confidence_code='HIGH' WHERE shipment_id='SHP1013'")
    result = find_feasible_slots("SHP1013", driver())
    assert result["code"] == "OK"
    assert result["options"]
    assert all(option["availability_status"] == "AVAILABLE" for option in result["options"])


def test_driver_cannot_read_another_drivers_shipment(scheduling_db):
    client = TestClient(app)
    token = client.post("/dev/token", json={
        "subject": "driver-13", "role": "driver", "driver_id": "DRV013"
    }).json()["access_token"]
    response = client.get("/shipments/SHP1015/slots", headers={"Authorization": "Bearer " + token})
    assert response.status_code == 403


def test_concurrent_holds_create_exactly_one_winner(scheduling_db):
    with connect() as db:
        db.execute("UPDATE eta_updates SET confidence_code='HIGH' WHERE shipment_id='SHP1013'")
    principal = driver()
    slot = find_feasible_slots("SHP1013", principal)["options"][0]["slot_id"]

    def compete(index):
        return hold_slot("SHP1013", slot, f"concurrency-{index}-{uuid.uuid4()}", principal)

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(compete, range(10)))

    assert sum(r["code"] == "HELD" for r in results) == 1
    assert sum(r["code"] == "SLOT_CONFLICT" for r in results) == 9
    with connect() as db:
        active = db.execute("SELECT COUNT(*) FROM slot_holds WHERE slot_id=? AND status='ACTIVE'",
                            (slot,)).fetchone()[0]
    assert active == 1


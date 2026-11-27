from fastapi.testclient import TestClient

from backend.app import app
from backend.auth import issue_demo_token


def api(role, subject, driver_id=None, facility_id=None):
    token = issue_demo_token(subject, role, driver_id, facility_id)
    return TestClient(app, headers={"Authorization": f"Bearer {token}"})


def test_case_handoff_is_durable_and_facility_scoped(scheduling_db):
    driver = api("driver", "driver", driver_id="DRV015")
    coordinator = api("operations", "coordinator", facility_id="FAC-JAI-01")
    outsider = api("operations", "outsider", facility_id="FAC-GGN-01")
    other_driver = api("driver", "other-driver", driver_id="DRV013")
    planner = api("warehouse_planner", "planner", facility_id="FAC-JAI-01")
    route = "/shipments/SHP1015/cases"
    case = driver.post(route, json={"session_id": "driver-thread-001"}).json()
    case_id = case["case_id"]
    assert driver.post(route).json()["case_id"] == case_id

    detail = f"/operations/cases/{case_id}"
    messages = f"/cases/{case_id}/messages"
    assert outsider.get(detail).status_code == 403
    assert other_driver.get(messages).status_code == 403
    assert planner.get("/operations/cases").status_code == 403
    assert coordinator.post(f"{detail}/claim").status_code == 200
    assert coordinator.post(messages, json={"message": "What is your updated ETA?",
                                           "request_id": "coordinator-msg-001"}).status_code == 200
    assert driver.post(messages, json={"message": "18:30 IST", "request_id": "driver-msg-001"}).status_code == 200
    refreshed = api("driver", "driver", driver_id="DRV015")
    assert [msg["author_type"] for msg in refreshed.get(messages).json()] == [
        "system", "system", "coordinator", "driver",
    ]


def test_warehouse_can_report_and_clear_closure_without_inbox_access(scheduling_db):
    planner = api("warehouse_planner", "planner", facility_id="FAC-JAI-01")
    coordinator = api("operations", "coordinator", facility_id="FAC-JAI-01")
    route = "/operations/facilities/FAC-JAI-01/closures"
    result = planner.post(route, json={"scope": "dock", "dock_id": "DOCK-JAI-D5",
                                      "starts_at": "2026-08-04T12:00:00+05:30",
                                      "reason": "Power loss"})
    assert result.status_code == 200
    assert planner.post(f"{route}/{result.json()['closure_id']}/clear").status_code == 200
    assert coordinator.put("/operations/shipments/SHP1015/policy", json={
        "urgency": "urgent", "cargo_tags": ["perishable"],
        "latest_unload_by": "2026-08-05T15:00:00+05:30", "deadline_source": "Receiver",
        "verified_eta": "2026-08-04T19:00:00+05:30", "reason": "Dispatch verified",
    }).status_code == 200

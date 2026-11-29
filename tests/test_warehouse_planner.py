"""The warehouse planner approves or rejects capacity before anyone can book it."""
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from backend.app import app
from backend.db import connect
from test_coordinator_tools import EARLY_D5, JAIPUR, open_drv015_case, ops, planner
from test_operations_cases import api


def ask(coordinator, case_id, key="cap-ask-000001", **window):
    body = {"dock_id": EARLY_D5["dock_id"], "starts_at": EARLY_D5["starts_at"], "ends_at": EARLY_D5["ends_at"],
            "note": "Reefer load SHP1015, driver ~6 h late", "request_id": key, **window}
    return coordinator.post(f"/operations/cases/{case_id}/capacity-requests", json=body)


def test_request_waits_for_the_planner_and_shows_the_load_not_the_driver(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    request = ask(coordinator, case_id).json()["request"]
    assert request["status"] == "PENDING" and request["window"] == "05 Aug, 06:00–07:00 IST"
    assert ask(coordinator, case_id, key="cap-ask-000002").status_code == 409  # one pending per case

    # Nothing is bookable yet.
    board = coordinator.get("/operations/shipments/SHP1015/board").json()
    assert board["fits"] == []

    pending = planner().get("/warehouse/capacity-requests").json()
    assert [item["request_id"] for item in pending] == [request["request_id"]]
    item = pending[0]
    assert item["temperature_control_required"] == 1 and item["load_weight_kg"] == 15000
    assert "driver_id" not in item and "driver_name" not in item

    # Planners can't read cases or driver conversations.
    assert planner().get("/operations/queue").status_code == 403
    assert planner().get(f"/cases/{case_id}/messages").status_code == 403
    queue = coordinator.get("/operations/queue").json()
    assert queue[0]["planner_status"] == "PENDING"


def test_rejection_carries_a_reason_and_a_suggested_time(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    request_id = ask(coordinator, case_id).json()["request"]["request_id"]
    rejected = planner().post(f"/warehouse/capacity-requests/{request_id}/decision", json={
        "decision": "reject", "reason": "No reefer crew before 08:00",
        "suggested_start": "2026-08-05T08:00:00+05:30", "suggested_end": "2026-08-05T09:00:00+05:30"})
    assert rejected.status_code == 200, rejected.text
    history = coordinator.get(f"/operations/cases/{case_id}/capacity-requests").json()
    assert history[0]["status"] == "REJECTED"
    assert history[0]["suggested_window"] == "05 Aug, 08:00–09:00 IST"
    assert coordinator.get("/operations/shipments/SHP1015/board").json()["fits"] == []

    # The coordinator can ask for the suggested time instead, and that one is approved.
    retry = ask(coordinator, case_id, key="cap-ask-000003",
                starts_at="2026-08-05T08:00:00+05:30", ends_at="2026-08-05T09:00:00+05:30").json()
    approved = planner().post(f'/warehouse/capacity-requests/{retry["request"]["request_id"]}/decision',
                              json={"decision": "approve", "reason": "08:00 crew confirmed"}).json()
    fits = coordinator.get("/operations/shipments/SHP1015/board").json()["fits"]
    assert [slot["slot_id"] for slot in fits] == [approved["slot_id"]]


def test_overdue_request_is_flagged_to_the_coordinator(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    request_id = ask(coordinator, case_id).json()["request"]["request_id"]
    with connect() as db:
        db.execute("UPDATE capacity_requests SET answer_by='2026-01-01T00:00:00+00:00' WHERE request_id=?",
                   (request_id,))
    assert coordinator.get("/operations/queue").json()[0]["planner_status"] == "OVERDUE"
    assert planner().get("/warehouse/capacity-requests").json()[0]["overdue"] is True


def test_planners_are_scoped_to_their_facility_and_answer_once(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    request_id = ask(coordinator, case_id).json()["request"]["request_id"]
    gurgaon = planner("FAC-GGN-01")
    assert gurgaon.get("/warehouse/capacity-requests").json() == []
    assert gurgaon.post(f"/warehouse/capacity-requests/{request_id}/decision",
                        json={"decision": "approve", "reason": "x"}).status_code == 403
    first = planner().post(f"/warehouse/capacity-requests/{request_id}/decision",
                           json={"decision": "approve", "reason": "ok"})
    assert first.status_code == 200
    assert planner().post(f"/warehouse/capacity-requests/{request_id}/decision",
                          json={"decision": "reject", "reason": "changed my mind"}).status_code == 409
    # Planners may also add capacity directly; overlapping windows are refused.
    assert planner().post(f"/operations/facilities/{JAIPUR}/slots", json=EARLY_D5).status_code == 409


def test_planner_rechecks_requested_window_when_approving(scheduling_db):
    _, coordinator, case_id = open_drv015_case()
    request_id = ask(coordinator, case_id).json()["request"]["request_id"]
    coordinator.put("/operations/shipments/SHP1015/eta", json={
        "eta": "2026-08-05T08:00:00+05:30", "source": "driver", "confidence": "MEDIUM", "note": "Later arrival"})

    result = planner().post(f"/warehouse/capacity-requests/{request_id}/decision", json={
        "decision": "approve", "reason": "Reefer crew available"})
    assert result.status_code == 422 and result.json()["detail"]["code"] == "WOULD_NOT_FIT"
    pending = planner().get("/warehouse/capacity-requests", params={"status": "PENDING"}).json()
    assert pending[0]["request_id"] == request_id and pending[0]["slot_id"] is None


def test_planner_signs_in_to_the_operations_app_and_approves(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    ask(coordinator, case_id)
    client = TestClient(app)

    def send(method, url, **kwargs):
        kwargs.pop("timeout", None)
        return client.request(method, httpx.URL(url).raw_path.decode(), **kwargs)

    with patch("httpx.request", send):
        ui = AppTest.from_file("../frontend/coordinator.py").run()
        next(r for r in ui.radio if r.label == "I am a").set_value("Warehouse planner")
        next(b for b in ui.button if b.label == "Sign in").click().run()
        assert not ui.exception and not ui.error
        assert ui.title[0].value == "Warehouse capacity"
        assert not any(b.label == "Claim case" for b in ui.button)
        next(t for t in ui.text_input if t.label == "Reason").set_value("Reefer crew in early")
        next(b for b in ui.button if b.label == "Approve as asked").click().run()
        assert not ui.exception and not ui.error
    assert ops().get("/operations/shipments/SHP1015/board").json()["fits"]


def test_request_for_a_slot_the_truck_cannot_use_is_refused_with_the_reason(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    coordinator.put("/operations/shipments/SHP1015/eta", json={
        "eta": "2026-08-05T18:30:00+05:30", "source": "driver", "confidence": "MEDIUM", "note": "24 h late"})
    too_early = ask(coordinator, case_id)  # 05 Aug 06:00, but the truck arrives 18:30
    assert too_early.status_code == 422
    assert "it starts before the truck can arrive" in too_early.json()["detail"]["reasons"]
    wrong_dock = ask(coordinator, case_id, key="cap-ask-wrong-dock", dock_id="DOCK-JAI-D1",
                     starts_at="2026-08-05T19:00:00+05:30", ends_at="2026-08-05T20:00:00+05:30")
    assert "the load needs a refrigerated dock" in wrong_dock.json()["detail"]["reasons"]
    workable = ask(coordinator, case_id, key="cap-ask-workable",
                   starts_at="2026-08-05T19:00:00+05:30", ends_at="2026-08-05T20:00:00+05:30")
    assert workable.status_code == 200, workable.text
    assert planner().get("/warehouse/capacity-requests").json()[0]["window"] == "05 Aug, 19:00–20:00 IST"


def test_planner_can_approve_a_different_time_in_one_step(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    request_id = ask(coordinator, case_id).json()["request"]["request_id"]  # asked for 05 Aug 06:00
    coordinator.put("/operations/shipments/SHP1015/eta", json={
        "eta": "2026-08-05T00:30:00+05:30", "source": "driver", "confidence": "MEDIUM", "note": "Driver estimate"})
    assert coordinator.get("/operations/shipments/SHP1015/board").json()["fits"] == []

    answered = planner().post(f"/warehouse/capacity-requests/{request_id}/decision", json={
        "decision": "approve_other_time", "reason": "Reefer crew starts at 08:00",
        "suggested_start": "2026-08-05T08:00:00+05:30", "suggested_end": "2026-08-05T09:00:00+05:30"})
    assert answered.status_code == 200, answered.text
    body = answered.json()
    assert body["code"] == "APPROVED" and body["slot_id"]
    assert body["request"]["approved_other_time"] is True
    assert body["request"]["approved_window"] == "05 Aug, 08:00–09:00 IST"
    assert body["request"]["window"] == "05 Aug, 06:00–07:00 IST"  # what was originally asked

    # The 08:00 slot exists now and is bookable; the 06:00 one was never created.
    fits = coordinator.get("/operations/shipments/SHP1015/board").json()["fits"]
    assert [slot["window"] for slot in fits] == ["05 Aug, 08:00–09:00 IST"]
    history = coordinator.get(f"/operations/cases/{case_id}/capacity-requests").json()
    assert history[0]["status"] == "APPROVED" and history[0]["approved_other_time"] is True
    with connect() as db:
        assert db.execute("SELECT count(*) FROM appointment_slots WHERE dock_id='DOCK-JAI-D5' "
                          "AND slot_start_ts='2026-08-05T06:00:00+05:30'").fetchone()[0] == 0
        assert db.execute("SELECT details_json FROM operations_audit WHERE action='CAPACITY_APPROVED'").fetchone()[0] \
            .count('"approved_other_time": true') == 1
    booked = coordinator.post(f"/operations/cases/{case_id}/book", json={
        "slot_id": body["slot_id"], "reason": "Planner's 08:00 window", "request_id": "book-other-time-01"})
    assert booked.status_code == 200, booked.text
    # Answering twice is refused; asking for exactly the same answer again replays it.
    assert planner().post(f"/warehouse/capacity-requests/{request_id}/decision",
                          json={"decision": "reject", "reason": "changed my mind"}).status_code == 409


def test_a_different_time_the_truck_cannot_use_is_refused_with_the_reason(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    coordinator.put("/operations/shipments/SHP1015/eta", json={
        "eta": "2026-08-05T10:00:00+05:30", "source": "driver", "confidence": "MEDIUM", "note": "Driver estimate"})
    request_id = ask(coordinator, case_id, starts_at="2026-08-05T11:00:00+05:30",
                     ends_at="2026-08-05T12:00:00+05:30").json()["request"]["request_id"]
    too_early = planner().post(f"/warehouse/capacity-requests/{request_id}/decision", json={
        "decision": "approve_other_time", "reason": "Crew is free at 08:00",
        "suggested_start": "2026-08-05T08:00:00+05:30", "suggested_end": "2026-08-05T09:00:00+05:30"})
    assert too_early.status_code == 422
    assert "it starts before the truck can arrive" in too_early.json()["detail"]["reasons"]
    missing = planner().post(f"/warehouse/capacity-requests/{request_id}/decision", json={
        "decision": "approve_other_time", "reason": "no time given"})
    assert missing.status_code == 422
    # Still pending, nothing was created, and a usable time then works.
    assert planner().get("/warehouse/capacity-requests").json()[0]["status"] == "PENDING"
    ok = planner().post(f"/warehouse/capacity-requests/{request_id}/decision", json={
        "decision": "approve_other_time", "reason": "Crew is free at 13:00",
        "suggested_start": "2026-08-05T13:00:00+05:30", "suggested_end": "2026-08-05T14:00:00+05:30"})
    assert ok.status_code == 200, ok.text


def test_planner_screen_has_an_approve_different_time_button(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    request_id = ask(coordinator, case_id).json()["request"]["request_id"]
    coordinator.put("/operations/shipments/SHP1015/eta", json={
        "eta": "2026-08-05T00:30:00+05:30", "source": "driver", "confidence": "MEDIUM", "note": "Driver estimate"})
    client = TestClient(app)

    def send(method, url, **kwargs):
        kwargs.pop("timeout", None)
        return client.request(method, httpx.URL(url).raw_path.decode(), **kwargs)

    from datetime import time

    with patch("httpx.request", send):
        ui = AppTest.from_file("../frontend/coordinator.py").run()
        next(r for r in ui.radio if r.label == "I am a").set_value("Warehouse planner")
        next(b for b in ui.button if b.label == "Sign in").click().run()
        assert {b.label for b in ui.button} >= {"Approve as asked", "Approve different time", "Reject"}
        next(t for t in ui.text_input if t.label == "Reason").set_value("Crew starts at 08:00")
        next(t for t in ui.time_input if t.label == "Other start").set_value(time(8, 0))
        next(t for t in ui.time_input if t.label == "Other end").set_value(time(9, 0))
        next(b for b in ui.button if b.label == "Approve different time").click().run()
        assert not ui.exception and not ui.error
        assert any("08:00–09:00" in s.value and "instead of the time asked" in s.value for s in ui.success)
    fits = ops().get("/operations/shipments/SHP1015/board").json()["fits"]
    assert [slot["window"] for slot in fits] == ["05 Aug, 08:00–09:00 IST"]
    answered = planner().get("/warehouse/capacity-requests").json()
    assert [(r["request_id"], r["status"], r["approved_other_time"]) for r in answered] == [(request_id, "APPROVED", True)]
    assert planner().get("/warehouse/capacity-requests", params={"status": "PENDING"}).json() == []

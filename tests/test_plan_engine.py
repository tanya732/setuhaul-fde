"""Suggest a plan: transparent re-sequencing with the 12 h / 24 h push limits."""
from datetime import timedelta

from backend.db import connect
from backend.plan_engine import PUSH_LIMIT, Truck, within_push_limit
from test_coordinator_tools import JAIPUR, open_drv015_case, ops, planner
from test_operations_cases import api


def set_eta(coordinator, shipment_id, eta):
    response = coordinator.put(f"/operations/shipments/{shipment_id}/eta", json={
        "eta": eta, "source": "driver", "confidence": "HIGH", "note": "test"})
    assert response.status_code == 200, response.text


def raise_priority(coordinator, shipment_id, urgency="emergency"):
    response = coordinator.put(f"/operations/shipments/{shipment_id}/policy", json={
        "urgency": urgency, "cargo_tags": ["perishable"], "reason": "Hospital canteen stock-out",
        "latest_unload_by": "2026-08-04T20:00:00+05:30", "deadline_source": "Hospital stores"})
    assert response.status_code == 200, response.text


def current(shipment_id):
    with connect() as db:
        return db.execute("SELECT slot_id FROM appointments WHERE shipment_id=? AND is_current=1",
                          (shipment_id,)).fetchone()[0]


def test_equal_priority_is_never_bumped(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    set_eta(coordinator, "SHP1015", "2026-08-04T10:30:00+05:30")
    plan = coordinator.get(f"/operations/cases/{case_id}/plan").json()
    kinds = [option["kind"] for option in plan["options"]]
    assert kinds and set(kinds) == {"free"}  # SHP1010 (High, frozen) holds 11:00 and isn't moved for an equal


def test_higher_priority_can_bump_a_lower_one_within_its_limit(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    set_eta(coordinator, "SHP1015", "2026-08-04T10:30:00+05:30")
    raise_priority(coordinator, "SHP1015")
    plan = coordinator.get(f"/operations/cases/{case_id}/plan").json()
    swap = next(option for option in plan["options"] if option["kind"] == "swap")
    displaced, requested = swap["moves"]
    assert (displaced["shipment_id"], displaced["role"], displaced["perishable"]) == ("SHP1010", "displaced", True)
    assert requested["shipment_id"] == "SHP1015" and requested["to_slot_id"] == displaced["from_slot_id"]
    assert "within its 12 h limit" in swap["explanation"][0]
    assert set(swap["parts"]) == {"waiting", "pushed", "changes"}
    # The free slot waits longer but changes nobody else's booking, so it scores better here.
    assert plan["options"][0]["kind"] == "free"

    applied = coordinator.post("/operations/plans/apply", json={
        "moves": [{k: m[k] for k in ("shipment_id", "appointment_id", "to_slot_id", "role")} for m in swap["moves"]],
        "reason": "Emergency dairy for the hospital", "request_id": "plan-apply-0001"})
    assert applied.status_code == 200, applied.text
    assert current("SHP1015") == displaced["from_slot_id"]
    assert current("SHP1010") == displaced["to_slot_id"]
    moved_driver = api("driver", "driver-drv010", driver_id="DRV010")
    note = moved_driver.get("/driver/conversation").json()[-2]["message"]
    assert note.startswith("Your appointment for SHP1010 has moved from 04 Aug, 11:00–12:00 IST")
    assert "Confirmed:" in note

    # Replaying the same request changes nothing; an old plan with a new request ID is stale.
    replay = coordinator.post("/operations/plans/apply", json={
        "moves": [{k: m[k] for k in ("shipment_id", "appointment_id", "to_slot_id", "role")} for m in swap["moves"]],
        "reason": "again", "request_id": "plan-apply-0001"})
    assert replay.json()["code"] == "IDEMPOTENT_REPLAY"
    stale = coordinator.post("/operations/plans/apply", json={
        "moves": [{k: m[k] for k in ("shipment_id", "appointment_id", "to_slot_id", "role")} for m in swap["moves"]],
        "reason": "again", "request_id": "plan-apply-0002"})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "PLAN_STALE"


def test_push_limit_is_12_hours_for_perishable_and_24_otherwise():
    assert PUSH_LIMIT == {True: timedelta(hours=12), False: timedelta(hours=24)}
    slot = {"slot_start_ts": "2026-08-04T10:00:00+05:30"}

    def truck(perishable):
        return Truck("SHP-X", None, None, slot, 1, perishable, "test")

    thirteen_later = {"slot_start_ts": "2026-08-04T23:00:00+05:30"}
    assert not within_push_limit(truck(True), thirteen_later)
    assert within_push_limit(truck(False), thirteen_later)
    assert not within_push_limit(truck(False), {"slot_start_ts": "2026-08-05T10:30:00+05:30"})


def test_published_day_gives_a_24_hour_late_truck_a_slot(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    set_eta(coordinator, "SHP1015", "2026-08-05T00:30:00+05:30")
    assert coordinator.get(f"/operations/cases/{case_id}/plan").json()["options"] == []
    assert coordinator.post(f"/warehouse/facilities/{JAIPUR}/days/2026-08-05/publish").status_code == 403
    published = planner().post(f"/warehouse/facilities/{JAIPUR}/days/2026-08-05/publish")
    assert published.status_code == 200, published.text
    assert published.json()["created"] == 14 * 5 + 9  # D1–D5 hourly 08–21, D6 its usual 9 windows
    again = planner().post(f"/warehouse/facilities/{JAIPUR}/days/2026-08-05/publish").json()
    assert (again["created"], again["skipped"]) == (0, 79)
    best = coordinator.get(f"/operations/cases/{case_id}/plan").json()["options"][0]
    assert best["kind"] == "free" and best["moves"][0]["to_window"] == "05 Aug, 08:00–09:00 IST"
    assert best["moves"][0]["to_dock"] == "D5"


def test_facility_plan_places_several_late_trucks_without_collisions(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    set_eta(coordinator, "SHP1015", "2026-08-05T00:30:00+05:30")
    late = api("driver", "driver-drv007", driver_id="DRV007")
    late.post("/chat", json={"message": "Breakdown, about 9 hours late", "request_id": "drv007-late-01",
                             "shipment_id": "SHP1007"})
    set_eta(coordinator, "SHP1007", "2026-08-05T07:00:00+05:30")
    planner().post(f"/warehouse/facilities/{JAIPUR}/days/2026-08-05/publish")
    plan = coordinator.get(f"/operations/facilities/{JAIPUR}/plan").json()
    assert {m["shipment_id"] for m in plan["moves"]} == {"SHP1015", "SHP1007"}
    assert len({m["to_slot_id"] for m in plan["moves"]}) == len(plan["moves"])
    applied = coordinator.post("/operations/plans/apply", json={
        "moves": [{k: m[k] for k in ("shipment_id", "appointment_id", "to_slot_id", "role")} for m in plan["moves"]],
        "reason": "Morning re-plan after the road closure", "request_id": "facility-plan-01"})
    assert applied.status_code == 200, applied.text
    assert coordinator.get("/operations/queue").json() == []


def test_planners_and_other_facilities_cannot_plan(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    assert planner().get(f"/operations/cases/{case_id}/plan").status_code == 403
    gurgaon = ops("FAC-GGN-01", "coordinator-fac-ggn-01")
    assert gurgaon.get(f"/operations/facilities/{JAIPUR}/plan").status_code == 403
    assert gurgaon.get(f"/operations/cases/{case_id}/plan").status_code == 403


def test_truck_waiting_in_the_yard_can_be_rescheduled_but_not_bumped(scheduling_db):
    late = api("driver", "driver-drv004", driver_id="DRV004")
    case_id = late.post("/chat", json={"message": "I missed my 09:00 slot, waiting at the gate, sorry I'm late",
                                       "request_id": "drv004-yard-01", "shipment_id": "SHP1004"}).json()["case_id"]
    coordinator = ops()
    plan = coordinator.get(f"/operations/cases/{case_id}/plan").json()
    assert plan["options"], plan["notes"]
    with connect() as db:
        from backend.plan_engine import load_truck
        from datetime import datetime, timezone
        truck = load_truck(db, "SHP1004", datetime.now(timezone.utc))
    assert truck.blocked_reason is None and truck.fixed_reason == "the truck is already at the facility"

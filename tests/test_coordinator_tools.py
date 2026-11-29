"""The DRV015 flow: road blocked, ~6 h late, no reefer slot, coordinator adds capacity and books."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from backend.db import connect
from test_operations_cases import api


JAIPUR = "FAC-JAI-01"
NEW_ETA = "2026-08-05T00:30:00+05:30"
EARLY_D5 = {"dock_id": "DOCK-JAI-D5", "starts_at": "2026-08-05T06:00:00+05:30",
            "ends_at": "2026-08-05T07:00:00+05:30", "reason": "Agreed with Neha Bansal (warehouse)"}


def ops(facility=JAIPUR, subject="coordinator-fac-jai-01"):
    return api("operations", subject, facility_id=facility)


def planner(facility=JAIPUR):
    return api("warehouse_planner", "planner-fac-jai-01", facility_id=facility)


def approved_d5_slot(coordinator, case_id, key="cap-request-0001"):
    """Coordinator asks the planner for the early D5 window; the planner approves it."""
    asked = coordinator.post(f"/operations/cases/{case_id}/capacity-requests", json={
        "dock_id": EARLY_D5["dock_id"], "starts_at": EARLY_D5["starts_at"], "ends_at": EARLY_D5["ends_at"],
        "note": "Reefer load SHP1015, driver ~6 h late", "request_id": key})
    assert asked.status_code == 200, asked.text
    decided = planner().post(f'/warehouse/capacity-requests/{asked.json()["request"]["request_id"]}/decision',
                             json={"decision": "approve", "reason": "Reefer crew in early"})
    assert decided.status_code == 200, decided.text
    return decided.json()["slot_id"]


def drv015():
    return api("driver", "driver-drv015", driver_id="DRV015")


def open_drv015_case():
    driver = drv015()
    chat = driver.post("/chat", json={"message": "Tree fell, road blocked, about 6 hours late",
                                      "request_id": "drv015-report-001", "shipment_id": "SHP1015"}).json()
    assert chat["case_id"]
    coordinator = ops()
    assert coordinator.post(f"/operations/cases/{chat['case_id']}/claim").status_code == 200
    return driver, coordinator, chat["case_id"]


def current(shipment_id):
    with connect() as db:
        return db.execute("SELECT slot_id,appointment_status,booking_source FROM appointments "
                          "WHERE shipment_id=? AND is_current=1", (shipment_id,)).fetchone()


def test_drv015_coordinator_updates_eta_adds_capacity_and_books(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()

    # Step 5: the coordinator records the driver's new arrival time.
    eta = coordinator.put("/operations/shipments/SHP1015/eta", json={
        "eta": NEW_ETA, "source": "driver", "confidence": "MEDIUM", "reason_code": "ROUTE_ISSUE",
        "note": "Driver: tree on the road, police estimate 5-6 hours"})
    assert eta.status_code == 200, eta.text

    # Step 6: the board shows every dock; only D5 suits a reefer load, and nothing fits.
    board = coordinator.get("/operations/shipments/SHP1015/board").json()
    assert board["shipment"]["eta"] == NEW_ETA and board["shipment"]["eta_confidence"] == "MEDIUM"
    compatible = {dock["dock_code"] for dock in board["docks"] if dock["compatible"]}
    assert compatible == {"D5"}
    assert board["fits"] == []
    assert any("No slots exist on a suitable dock after the truck arrives" in note for note in board["notes"])
    assert any(slot["is_current_booking"] for slot in board["slots"])
    assert {"Neha Bansal"} <= {contact["contact_name"] for contact in board["contacts"]}

    # Step 8: the coordinator can't create capacity; they ask the planner, who approves it.
    assert coordinator.post(f"/operations/facilities/{JAIPUR}/slots", json=EARLY_D5).status_code == 403
    slot_id = approved_d5_slot(coordinator, case_id)
    board = coordinator.get("/operations/shipments/SHP1015/board").json()
    assert [slot["slot_id"] for slot in board["fits"]] == [slot_id]

    # Step 9: book for the driver. The old 17:00 booking is cancelled in the same step.
    booking = coordinator.post(f"/operations/cases/{case_id}/book", json={
        "slot_id": slot_id, "reason": "Warehouse opened D5 early", "request_id": "book-drv015-001"})
    assert booking.status_code == 200, booking.text
    assert current("SHP1015")["slot_id"] == slot_id
    assert current("SHP1015")["booking_source"] == "MANUAL_OVERRIDE"
    replay = coordinator.post(f"/operations/cases/{case_id}/book", json={
        "slot_id": slot_id, "reason": "Warehouse opened D5 early", "request_id": "book-drv015-001"})
    assert replay.json()["code"] == "IDEMPOTENT_REPLAY"

    # Step 10: the driver hears it, and the case leaves the queue.
    timeline = [item["message"] for item in driver.get("/driver/conversation").json()]
    assert any(text.startswith("Operations updated your expected arrival to 05 Aug, 00:30") for text in timeline)
    assert any(text.startswith("Confirmed: 05 Aug, 06:00–07:00 IST · Dock D5") for text in timeline)
    assert coordinator.get("/operations/queue").json() == []
    with connect() as db:
        actions = [row[0] for row in db.execute(
            "SELECT action FROM operations_audit WHERE reference IN (?, 'SHP1015', ?) ORDER BY event_id",
            (case_id, slot_id))]
    assert actions[-6:] == ["ETA_UPDATED", "CAPACITY_REQUESTED", "SLOT_ADDED", "CAPACITY_APPROVED",
                            "SLOT_BOOKED", "CASE_RESOLVED"]


def test_offer_holds_the_slot_until_the_driver_accepts(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    coordinator.put("/operations/shipments/SHP1015/eta", json={
        "eta": NEW_ETA, "source": "driver", "confidence": "MEDIUM", "note": "Driver estimate"})
    slot_id = approved_d5_slot(coordinator, case_id)

    offer = coordinator.post(f"/operations/cases/{case_id}/offers",
                             json={"slot_id": slot_id, "request_id": "offer-drv015-001"})
    assert offer.status_code == 200, offer.text
    offers = driver.get("/driver/offers").json()
    assert [item["window"] for item in offers] == ["05 Aug, 06:00–07:00 IST"]
    # While it is offered, nobody else can take that slot.
    board = coordinator.get("/operations/shipments/SHP1015/board").json()
    assert next(s for s in board["slots"] if s["slot_id"] == slot_id)["state"] == "held"
    assert api("driver", "driver-drv010", driver_id="DRV010").post(
        f"/offers/{offers[0]['offer_id']}/accept", json={"request_id": "steal-offer-001"}).status_code == 403

    accepted = driver.post(f"/offers/{offers[0]['offer_id']}/accept", json={"request_id": "accept-001"})
    assert accepted.status_code == 200, accepted.text
    assert current("SHP1015")["slot_id"] == slot_id
    assert driver.get("/driver/offers").json() == []
    assert driver.post(f"/offers/{offers[0]['offer_id']}/accept",
                       json={"request_id": "accept-001"}).json()["code"] == "IDEMPOTENT_REPLAY"


def test_declined_offer_releases_the_slot_and_keeps_the_case_open(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    coordinator.put("/operations/shipments/SHP1015/eta", json={
        "eta": NEW_ETA, "source": "driver", "confidence": "MEDIUM", "note": "Driver estimate"})
    slot_id = approved_d5_slot(coordinator, case_id)
    offer_id = coordinator.post(f"/operations/cases/{case_id}/offers",
                                json={"slot_id": slot_id, "request_id": "offer-decline-01"}).json()["offer_id"]
    assert driver.post(f"/offers/{offer_id}/decline", json={"request_id": "decline-0001"}).json()["code"] == "DECLINED"
    board = coordinator.get("/operations/shipments/SHP1015/board").json()
    assert next(s for s in board["slots"] if s["slot_id"] == slot_id)["state"] == "free"
    assert [item["case_id"] for item in coordinator.get("/operations/queue").json()] == [case_id]


def test_two_coordinators_booking_the_same_slot_get_one_winner(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    coordinator.put("/operations/shipments/SHP1015/eta", json={
        "eta": NEW_ETA, "source": "driver", "confidence": "MEDIUM", "note": "Driver estimate"})
    slot_id = approved_d5_slot(coordinator, case_id)

    def book(index):
        return coordinator.post(f"/operations/cases/{case_id}/book", json={
            "slot_id": slot_id, "reason": "Race test", "request_id": f"race-book-{index:04d}"}).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        codes = list(pool.map(book, range(6)))
    assert codes.count(200) == 1 and codes.count(409) == 5
    with connect() as db:
        assert db.execute("SELECT count(*) FROM appointments WHERE slot_id=? AND appointment_status='CONFIRMED'",
                          (slot_id,)).fetchone()[0] == 1


def test_booking_needs_a_claimed_case_and_a_slot_that_fits(scheduling_db):
    driver = drv015()
    case_id = driver.post("/chat", json={"message": "Tree fell, road blocked, about 6 hours late",
                                         "request_id": "drv015-report-002", "shipment_id": "SHP1015"}).json()["case_id"]
    coordinator = ops()
    body = {"slot_id": "SLOT-JAI-001", "reason": "test", "request_id": "unclaimed-0001"}
    assert coordinator.post(f"/operations/cases/{case_id}/book", json=body).status_code == 409  # not claimed
    coordinator.post(f"/operations/cases/{case_id}/claim")
    refused = coordinator.post(f"/operations/cases/{case_id}/book", json={**body, "request_id": "standard-dock-01"})
    assert refused.status_code == 409
    assert "the load needs a refrigerated dock" in refused.json()["detail"]["reasons"]


def test_handoff_keeps_the_case_open_and_tells_the_driver(scheduling_db):
    driver, coordinator, case_id = open_drv015_case()
    later = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    result = coordinator.post(f"/operations/cases/{case_id}/handoff", json={
        "action": "COLD_STORAGE", "note": "Cold store at Sitapura has space.", "next_update_at": later})
    assert result.status_code == 200, result.text
    queue = coordinator.get("/operations/queue").json()
    assert queue[0]["next_update_at"] == later
    assert any(item["message"].startswith("Operations update: arranging temporary cold storage")
               for item in driver.get("/driver/conversation").json())
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    assert coordinator.post(f"/operations/cases/{case_id}/handoff", json={
        "action": "OTHER", "note": "x", "next_update_at": past}).status_code == 422


def test_coordinators_only_reach_their_own_facility(scheduling_db):
    gurgaon = ops("FAC-GGN-01", "coordinator-fac-ggn-01")
    assert gurgaon.get("/shipments/SHP1015/slots").status_code == 403
    assert gurgaon.get("/operations/shipments/SHP1015/board").status_code == 403
    assert gurgaon.put("/operations/shipments/SHP1015/eta", json={
        "eta": NEW_ETA, "source": "operations", "confidence": "HIGH", "note": "x"}).status_code == 403
    assert gurgaon.post(f"/operations/facilities/{JAIPUR}/slots", json=EARLY_D5).status_code == 403

from backend.auth import Principal
from backend.db import connect, migrate
from backend.tools import confirm_hold, find_feasible_slots, hold_slot


DRIVER = Principal("driver-13", "driver", driver_id="DRV013")


def test_legacy_migration_is_repeatable_and_uncertain_eta_is_not_bookable(scheduling_db):
    migrate()
    with connect() as db:
        assert db.execute("SELECT count(*) FROM shipments").fetchone()[0] == 21
    result = find_feasible_slots("SHP1013", DRIVER)
    assert result["code"] == "NO_FEASIBLE_SLOT"
    assert "ARRIVAL_UNVERIFIED" in result["reason_codes"]


def test_hold_is_revalidated_and_confirmed_booking_requires_approval(scheduling_db):
    with connect() as db:
        db.execute("UPDATE eta_updates SET confidence_code='HIGH' WHERE shipment_id='SHP1013'")
        original = db.execute(
            "SELECT appointment_id FROM appointments WHERE shipment_id='SHP1013' AND is_current=1"
        ).fetchone()[0]

    slot = find_feasible_slots("SHP1013", DRIVER)["options"][0]
    hold = hold_slot("SHP1013", slot["slot_id"], "test-hold-001", DRIVER)["hold"]
    result = confirm_hold(hold["hold_id"], "test-confirm-001", DRIVER)
    assert result["code"] == "APPROVAL_REQUIRED"

    with connect() as db:
        db.execute(
            "INSERT INTO receiving_closures (closure_id,facility_id,scope,dock_id,starts_at,reported_by,reason) "
            "VALUES ('TEST',?,'dock',?,?,'coordinator','Damage')",
            (slot["facility_id"], slot["dock_id"], slot["slot_start_ts"]),
        )
    result = confirm_hold(hold["hold_id"], "test-confirm-001", DRIVER)
    assert result["code"] == "SLOT_CONFLICT"
    assert "DOCK_CLOSED" in result["reason_codes"]
    with connect() as db:
        assert db.execute(
            "SELECT appointment_id FROM appointments WHERE shipment_id='SHP1013' AND is_current=1"
        ).fetchone()[0] == original


def test_direct_confirmation_only_when_no_existing_booking(scheduling_db):
    with connect() as db:
        db.execute("UPDATE eta_updates SET confidence_code='HIGH' WHERE shipment_id='SHP1013'")
        db.execute("UPDATE appointments SET is_current=0,appointment_status='CANCELLED' "
                   "WHERE shipment_id='SHP1013' AND is_current=1")
    slot = find_feasible_slots("SHP1013", DRIVER)["options"][0]
    hold = hold_slot("SHP1013", slot["slot_id"], "new-appt-hold-001", DRIVER)["hold"]
    result = confirm_hold(hold["hold_id"], "new-appt-confirm-001", DRIVER)
    assert result["code"] == "CONFIRMED"
    replay = confirm_hold(hold["hold_id"], "new-appt-confirm-001", DRIVER)
    assert replay["appointment"]["appointment_id"] == result["appointment"]["appointment_id"]


def test_failed_confirmation_releases_the_hold_so_the_driver_can_pick_again(scheduling_db):
    driver = Principal("driver-12", "driver", driver_id="DRV012")
    first, second = find_feasible_slots("SHP1012", driver)["options"][:2]
    hold = hold_slot("SHP1012", first["slot_id"], "stale-hold-0001", driver)["hold"]
    with connect() as db:
        db.execute(
            "INSERT INTO receiving_closures (closure_id,facility_id,scope,dock_id,starts_at,reported_by,reason) "
            "VALUES ('LEVELLER',?,'dock',?,?,'planner','Leveller broken')",
            (first["facility_id"], first["dock_id"], first["slot_start_ts"]),
        )
    assert confirm_hold(hold["hold_id"], "stale-confirm-01", driver)["code"] == "SLOT_CONFLICT"
    retry = hold_slot("SHP1012", second["slot_id"], "fresh-hold-00001", driver)
    assert retry["code"] == "HELD", retry

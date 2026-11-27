from dataclasses import replace
from datetime import datetime

from backend.scheduling import SchedulingSnapshot, evaluate_slot


def test_candidate_must_finish_by_verified_deadline():
    snapshot = SchedulingSnapshot(
        shipment={"destination_facility_id": "F", "current_status": "IN_TRANSIT",
                  "required_dock_type": "ANY", "temperature_control_required": 0,
                  "expected_unload_min": 45, "load_weight_kg": 500},
        facility={"timezone": "Asia/Kolkata", "active_flag": 1,
                  "open_time": "08:00", "close_time": "20:00"},
        arrival=datetime.fromisoformat("2026-08-04T12:30:00+05:30"),
        now=datetime.fromisoformat("2026-08-04T12:00:00+05:30"),
        policy={"latest_unload_by": "2026-08-04T13:30:00+05:30"},
    )
    slot = {"slot_id": "S", "facility_id": "F", "dock_id": "D", "slot_status": "OPEN",
            "dock_status": "ACTIVE", "dock_type": "STANDARD", "supports_refrigerated": 0,
            "max_vehicle_weight_kg": 1000, "slot_start_ts": "2026-08-04T13:00:00+05:30",
            "slot_end_ts": "2026-08-04T14:00:00+05:30"}
    assert evaluate_slot(snapshot, slot).reason_codes == ("MISSES_UNLOAD_DEADLINE",)
    assert evaluate_slot(replace(snapshot, policy={}), slot).eligible

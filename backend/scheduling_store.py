"""Load the rule engine inputs within the caller's database snapshot."""
import json
from datetime import datetime

from .db import row_dict
from .scheduling import SchedulingSnapshot, aware


def load_snapshot(db, shipment_id: str, now: datetime) -> SchedulingSnapshot | None:
    shipment = row_dict(db.execute(
        "SELECT s.*, c.gate_in_ts, e.effective_eta_ts, e.eta_source, e.eta_confidence "
        "FROM shipments s JOIN v_latest_eta e USING(shipment_id) "
        "LEFT JOIN facility_checkins c USING(shipment_id) WHERE s.shipment_id=?",
        (shipment_id,),
    ).fetchone())
    if shipment is None:
        return None
    facility_id = shipment["destination_facility_id"]
    facility = dict(db.execute("SELECT * FROM facilities WHERE facility_id=?", (facility_id,)).fetchone())
    policy = row_dict(db.execute(
        "SELECT * FROM shipment_scheduling_policy WHERE shipment_id=?", (shipment_id,)
    ).fetchone()) or {}
    policy["handling"] = json.loads(policy.get("handling_json", "[]"))
    policy["tags"] = [row["tag"] for row in db.execute(
        "SELECT tag FROM shipment_cargo_tags WHERE shipment_id=? ORDER BY tag", (shipment_id,)
    )]
    slots = tuple(dict(row) for row in db.execute(
        "SELECT v.*, sl.dock_id, sl.slot_status, d.dock_status, h.hold_id "
        "FROM v_slot_availability v JOIN appointment_slots sl USING(slot_id) "
        "JOIN docks d ON d.dock_id=sl.dock_id "
        "LEFT JOIN slot_holds h ON h.slot_id=sl.slot_id AND h.status='ACTIVE' "
        "AND julianday(h.expires_at)>julianday(?) WHERE v.facility_id=?",
        (now.isoformat(), facility_id),
    ))
    closures = tuple(dict(row) for row in db.execute(
        "SELECT scope,dock_id,starts_at,ends_at,cleared_at FROM receiving_closures WHERE facility_id=? "
        "UNION ALL SELECT 'dock',e.dock_id,e.event_start_ts,e.event_end_ts,NULL "
        "FROM dock_status_events e JOIN docks d ON d.dock_id=e.dock_id "
        "WHERE d.facility_id=? AND e.event_type<>'REOPENED'",
        (facility_id, facility_id),
    ))
    rules = tuple(dict(row) for row in db.execute(
        "SELECT * FROM facility_rules WHERE facility_id=? AND active_flag=1 "
        "ORDER BY effective_from,rule_id", (facility_id,)
    ))
    days = frozenset(row["local_date"] for row in db.execute(
        "SELECT local_date FROM facility_schedule_coverage WHERE facility_id=? "
        "AND julianday(published_at)<=julianday(?) AND julianday(valid_until)>julianday(?)",
        (facility_id, now.isoformat(), now.isoformat()),
    ))
    has_coverage = bool(db.execute(
        "SELECT 1 FROM facility_schedule_coverage WHERE facility_id=? LIMIT 1", (facility_id,)
    ).fetchone())
    arrival = shipment["gate_in_ts"] or shipment["effective_eta_ts"]
    confidence = "HIGH" if shipment["gate_in_ts"] else shipment["eta_confidence"]
    return SchedulingSnapshot(shipment, facility, aware(arrival) if arrival else None,
                              now, policy, slots, closures, rules, days, confidence, has_coverage)


# Bookings a driver may ask to replace. Either one needs coordinator approval to change;
# anything else (in progress, completed, cancelled) is protected.
REPLACEABLE_STATUSES = frozenset({"CONFIRMED", "PENDING_CONFIRMATION"})


def current_appointment(db, shipment_id: str) -> dict | None:
    return row_dict(db.execute(
        "SELECT a.*, l.appointment_id IS NOT NULL AS locked FROM appointments a "
        "LEFT JOIN appointment_locks l USING(appointment_id) "
        "WHERE a.shipment_id=? AND a.is_current=1 "
        "AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')",
        (shipment_id,),
    ).fetchone())


def replace_appointment(db, shipment_id: str, slot_id: str, predecessor: dict | None,
                        source: str, reference: str, now: str) -> dict:
    from uuid import uuid4

    if predecessor:
        db.execute(
            "UPDATE appointments SET is_current=0,appointment_status='CANCELLED',"
            "cancelled_at=?,cancellation_reason='RESCHEDULED',updated_at=? WHERE appointment_id=?",
            (now, now, predecessor["appointment_id"]),
        )
    appointment_id = "APT-" + uuid4().hex[:12].upper()
    db.execute("INSERT INTO appointments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (appointment_id, shipment_id, slot_id, "CONFIRMED", source, 1,
                now, now, None, None, predecessor["appointment_id"] if predecessor else None,
                reference, now))
    return dict(db.execute("SELECT * FROM appointments WHERE appointment_id=?", (appointment_id,)).fetchone())

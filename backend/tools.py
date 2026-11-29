import sqlite3
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from .auth import Principal, authorize_shipment
from .config import settings
from .db import connect, now_iso, row_dict, write_transaction


from .scheduling import aware, evaluate_slot, rank_slots
from .cases import resolve_case
from .scheduling_store import REPLACEABLE_STATUSES, current_appointment, load_snapshot, replace_appointment


def shipment_context(shipment_id: str, principal: Principal) -> dict:
    with connect() as db:
        row = db.execute(
            "SELECT s.*,d.driver_name,f.facility_name,f.timezone FROM shipments s "
            "JOIN drivers d ON d.driver_id=s.driver_id "
            "JOIN facilities f ON f.facility_id=s.destination_facility_id "
            "WHERE s.shipment_id=?", (shipment_id,)).fetchone()
    if not row:
        return {"code": "NOT_FOUND", "message": "Shipment not found"}
    authorize_shipment(principal, row["driver_id"], row["destination_facility_id"])
    return {"code": "OK", "shipment": row_dict(row)}


def active_shipments(principal: Principal) -> dict:
    if principal.role == "driver" and not principal.driver_id:
        return {"code": "MISSING_IDENTITY", "message": "Driver identity is missing"}
    where, args = "1=1", []
    if principal.role == "driver":
        where, args = "s.driver_id=?", [principal.driver_id]
    elif principal.role == "warehouse_planner":
        where, args = "s.destination_facility_id=?", [principal.facility_id]
    with connect() as db:
        rows = db.execute(
            "SELECT s.shipment_id,s.driver_id,s.destination_facility_id,s.latest_eta_ts,s.current_status,"
            "a.appointment_id,a.slot_id,a.appointment_status, "
            "sl.slot_start_ts,sl.slot_end_ts,sl.dock_id FROM shipments s "
            "LEFT JOIN appointments a ON a.shipment_id=s.shipment_id AND a.is_current=1 "
            "LEFT JOIN appointment_slots sl ON sl.slot_id=a.slot_id "
            f"WHERE {where} AND s.current_status NOT IN ('COMPLETED','CANCELLED') ORDER BY s.latest_eta_ts", args
        ).fetchall()
    return {"code": "OK", "shipments": [row_dict(r) for r in rows]}


def find_feasible_slots(shipment_id: str, principal: Principal, earliest_ts: str | None = None,
                        limit: int = 5) -> dict:
    try:
        preferred = aware(earliest_ts) if earliest_ts else None
    except ValueError as exc:
        raise HTTPException(422, "Earliest time must include a timezone offset") from exc
    with connect() as db:
        db.execute("BEGIN")
        snapshot = load_snapshot(db, shipment_id, datetime.now(timezone.utc))
        if not snapshot:
            return {"code": "NOT_FOUND", "message": "Shipment not found"}
        shipment = snapshot.shipment
        authorize_shipment(principal, shipment["driver_id"], shipment["destination_facility_id"])
        if preferred and snapshot.arrival:
            snapshot = replace(snapshot, arrival=max(preferred, snapshot.arrival))
        candidates = rank_slots(snapshot)
        options = [{key: value for key, value in slot.items() if key != "hold_id"}
                   for slot in candidates[:limit]]
        reasons = sorted({reason for slot in snapshot.slots
                          for reason in evaluate_slot(snapshot, slot).reason_codes})
    return {"code": "OK" if options else "NO_FEASIBLE_SLOT", "shipment_id": shipment_id,
            "evaluated_at": snapshot.now.isoformat(), "options": options,
            "reason_codes": [] if options else reasons or ["SCHEDULE_UNVERIFIED"]}


def _expire_holds(db) -> None:
    now = now_iso()
    db.execute("UPDATE slot_holds SET status='EXPIRED',updated_at=? "
               "WHERE status='ACTIVE' AND julianday(expires_at)<=julianday(?)", (now, now))


def hold_slot(shipment_id: str, slot_id: str, idempotency_key: str,
              principal: Principal) -> dict:
    try:
        with write_transaction() as db:
            now = datetime.now(timezone.utc)
            snapshot = load_snapshot(db, shipment_id, now)
            if not snapshot:
                return {"code": "NOT_FOUND", "message": "Shipment not found"}
            shipment = snapshot.shipment
            authorize_shipment(principal, shipment["driver_id"], shipment["destination_facility_id"])
            _expire_holds(db)
            prior = db.execute("SELECT * FROM slot_holds WHERE idempotency_key=?",
                               (idempotency_key,)).fetchone()
            if prior:
                if (prior["owner_subject"], prior["shipment_id"], prior["slot_id"]) != (
                    principal.subject, shipment_id, slot_id
                ):
                    return {"code": "SLOT_CONFLICT", "reason_codes": ["IDEMPOTENCY_KEY_REUSED"]}
                return {"code": "IDEMPOTENT_REPLAY", "hold": row_dict(prior)}
            slot = next((slot for slot in snapshot.slots if slot["slot_id"] == slot_id), None)
            reasons = evaluate_slot(snapshot, slot).reason_codes if slot else ("SLOT_UNAVAILABLE",)
            if reasons:
                return {"code": "SLOT_CONFLICT", "reason_codes": list(reasons),
                        "message": "Slot is no longer feasible or available"}
            hold_id = "HLD-" + uuid.uuid4().hex[:12].upper()
            expires = now + timedelta(seconds=settings().hold_ttl_seconds)
            db.execute("INSERT INTO slot_holds VALUES (?,?,?,?,?,?,?,?,?)",
                       (hold_id, slot_id, shipment_id, principal.subject, "ACTIVE",
                        expires.isoformat(), idempotency_key, now.isoformat(), now.isoformat()))
            row = db.execute("SELECT * FROM slot_holds WHERE hold_id=?", (hold_id,)).fetchone()
            return {"code": "HELD", "hold": row_dict(row)}
    except sqlite3.IntegrityError:
        return {"code": "SLOT_CONFLICT", "message": "Another request won this capacity"}


def confirm_hold(hold_id: str, idempotency_key: str, principal: Principal) -> dict:
    del idempotency_key  # confirmation is idempotent by hold status/appointment reference
    try:
        with write_transaction() as db:
            _expire_holds(db)
            hold = db.execute("SELECT * FROM slot_holds WHERE hold_id=?", (hold_id,)).fetchone()
            if not hold:
                return {"code": "NOT_FOUND", "message": "Hold not found"}
            context = db.execute("SELECT driver_id,destination_facility_id FROM shipments WHERE shipment_id=?",
                                 (hold["shipment_id"],)).fetchone()
            authorize_shipment(principal, context["driver_id"], context["destination_facility_id"])
            if hold["status"] == "CONFIRMED":
                appt = db.execute("SELECT * FROM appointments WHERE shipment_id=? AND slot_id=? "
                                  "AND warehouse_confirmation_ref=?",
                                  (hold["shipment_id"], hold["slot_id"], "AUTO-" + hold_id)).fetchone()
                return {"code": "IDEMPOTENT_REPLAY", "appointment": row_dict(appt)}
            if hold["status"] != "ACTIVE":
                return {"code": "HOLD_NOT_ACTIVE", "status": hold["status"]}
            snapshot = load_snapshot(db, hold["shipment_id"], datetime.now(timezone.utc))
            slot = next((slot for slot in snapshot.slots if slot["slot_id"] == hold["slot_id"]), None)
            reasons = (evaluate_slot(snapshot, slot, allow_hold_id=hold_id).reason_codes
                       if slot else ("SLOT_UNAVAILABLE",))
            if reasons:
                # The slot can't be used any more; let go of it so the driver can pick another.
                db.execute("UPDATE slot_holds SET status='RELEASED',updated_at=? WHERE hold_id=? AND status='ACTIVE'",
                           (now_iso(), hold_id))
                return {"code": "SLOT_CONFLICT", "reason_codes": list(reasons),
                        "message": "Slot is no longer feasible or available"}
            old = current_appointment(db, hold["shipment_id"])
            if old and (old["locked"] or old["appointment_status"] not in REPLACEABLE_STATUSES):
                return {"code": "SLOT_CONFLICT", "reason_codes": ["APPOINTMENT_PROTECTED"]}
            if old:
                return {"code": "APPROVAL_REQUIRED", "shipment_id": hold["shipment_id"],
                        "slot_id": hold["slot_id"],
                        "message": "A coordinator must approve a change to a confirmed appointment."}
            now = now_iso()
            appointment = replace_appointment(
                db, hold["shipment_id"], hold["slot_id"], old, "DRIVER_CHAT", "AUTO-" + hold_id, now,
            )
            db.execute("UPDATE slot_holds SET status='CONFIRMED',updated_at=? WHERE hold_id=?", (now, hold_id))
            case_id = resolve_case(db, hold["shipment_id"], principal.subject,
                                   f"The driver booked appointment {appointment['appointment_id']}. "
                                   "This case is resolved.", now)
            return {"code": "CONFIRMED", "appointment": appointment, "resolved_case_id": case_id}
    except sqlite3.IntegrityError:
        return {"code": "SLOT_CONFLICT", "message": "Another request won this capacity"}


def release_hold(hold_id: str, principal: Principal) -> dict:
    with write_transaction() as db:
        hold = db.execute("SELECT h.*,s.driver_id,s.destination_facility_id FROM slot_holds h "
                          "JOIN shipments s ON s.shipment_id=h.shipment_id WHERE h.hold_id=?",
                          (hold_id,)).fetchone()
        if not hold:
            return {"code": "NOT_FOUND"}
        authorize_shipment(principal, hold["driver_id"], hold["destination_facility_id"])
        if hold["status"] == "ACTIVE":
            db.execute("UPDATE slot_holds SET status='RELEASED',updated_at=? WHERE hold_id=?",
                       (now_iso(), hold_id))
        return {"code": "RELEASED", "hold_id": hold_id}


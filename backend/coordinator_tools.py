"""Coordinator tools: update an ETA, read the dock board, add capacity, book or offer a slot, hand off.

Every action runs the same rule engine the driver's chat uses. Bookings re-check the slot
inside a locked transaction and rely on the database's unique indexes, so two people
acting at once cannot double-book a slot.
"""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import AwareDatetime, BaseModel, Field

from .auth import PrincipalDep, require_coordinator
from .cases import add_message, audit, get_case, open_case_for, resolve_case
from .db import connect, row_dict, write_transaction
from .scheduling import DOCK_FIT_REASONS, aware, evaluate_slot, readable
from .scheduling_store import REPLACEABLE_STATUSES, current_appointment, load_snapshot, replace_appointment
from .tools import _expire_holds


router = APIRouter()
OFFER_MINUTES = 15
ETA_SOURCES = {"driver": "DRIVER_DECLARED", "warehouse": "WAREHOUSE_ESTIMATE",
               "operations": "OPERATIONS_OVERRIDE"}
HANDOFF_LABELS = {
    "WAITING_FOR_WAREHOUSE": "waiting for the warehouse to confirm capacity",
    "COLD_STORAGE": "arranging temporary cold storage",
    "ALTERNATE_RECEIVER": "arranging delivery to another receiver",
    "DISPATCH_REROUTE": "dispatch is rerouting the truck",
    "OTHER": "operations is working on it",
}


def _local(value: str, tz: str) -> datetime:
    return aware(value).astimezone(ZoneInfo(tz))


def window_text(slot: dict, tz: str) -> str:
    start, end = _local(slot["slot_start_ts"], tz), _local(slot["slot_end_ts"], tz)
    return f"{start:%d %b, %H:%M}–{end:%H:%M} {start:%Z}"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _snapshot(db, shipment_id: str, principal, now: datetime):
    snapshot = load_snapshot(db, shipment_id, now)
    if snapshot is None:
        raise HTTPException(404, "Shipment not found")
    require_coordinator(principal, snapshot.shipment["destination_facility_id"])
    return snapshot


def _claimed_case(db, case_id: str, principal) -> dict:
    case = get_case(db, case_id, principal, coordinator_only=True)
    if case["status"] != "OPEN":
        raise HTTPException(409, "Case is closed")
    if case["owner_subject"] != principal.subject:
        raise HTTPException(409, "Claim the case first")
    return case


def _conflict(reasons) -> HTTPException:
    return HTTPException(409, {"code": "SLOT_CONFLICT", "reasons": [readable(r) for r in reasons]})


# ---------------------------------------------------------------- Update ETA

class EtaUpdate(BaseModel):
    eta: AwareDatetime
    source: Literal["driver", "warehouse", "operations"]
    confidence: Literal["HIGH", "MEDIUM", "LOW"]
    reason_code: Literal["TRAFFIC", "BREAKDOWN", "WEATHER", "LATE_DEPARTURE", "LOADING_DELAY",
                         "ROUTE_ISSUE", "OTHER"] | None = None
    note: str = Field(min_length=1, max_length=500)


@router.put("/operations/shipments/{shipment_id}/eta")
def update_eta(shipment_id: str, body: EtaUpdate, principal: PrincipalDep):
    if not body.note.strip():
        raise HTTPException(422, "Say where the new ETA came from")
    with write_transaction() as db:
        now = _now()
        snapshot = _snapshot(db, shipment_id, principal, now)
        shipment, tz = snapshot.shipment, snapshot.facility["timezone"]
        eta, source = body.eta.isoformat(), ETA_SOURCES[body.source]
        db.execute(
            "INSERT INTO eta_updates (eta_update_id,shipment_id,source_type,reported_by_driver_id,"
            "declared_eta_ts,confidence_code,delay_reason_code,note,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (uuid4().hex, shipment_id, source, shipment["driver_id"] if body.source == "driver" else None,
             eta, body.confidence, body.reason_code, body.note.strip(), now.isoformat()),
        )
        db.execute("UPDATE shipments SET latest_eta_ts=?,updated_at=? WHERE shipment_id=?",
                   (eta, now.isoformat(), shipment_id))
        case = open_case_for(db, shipment_id)
        if case:
            evidence = json.loads(case["evidence_json"])
            evidence.update(eta=eta, eta_source=source, eta_confidence=body.confidence)
            db.execute("UPDATE operations_cases SET evidence_json=? WHERE case_id=?",
                       (json.dumps(evidence), case["case_id"]))
            add_message(db, case["case_id"], "setuhaul", "system", f"eta-{uuid4().hex}",
                        f"Operations updated your expected arrival to {_local(eta, tz):%d %b, %H:%M %Z}.",
                        now.isoformat())
        audit(db, shipment["destination_facility_id"], principal.subject, "ETA_UPDATED", shipment_id,
              body.model_dump(mode="json"), now.isoformat())
        return {"code": "OK", "shipment_id": shipment_id, "eta": eta, "confidence": body.confidence}


# ---------------------------------------------------------------- Dock board

@router.get("/operations/shipments/{shipment_id}/board")
def dock_board(shipment_id: str, principal: PrincipalDep):
    """Every slot at the shipment's facility, marked free/booked/held/blocked, with whether it fits."""
    with connect() as db:
        db.execute("BEGIN")
        now = _now()
        snapshot = _snapshot(db, shipment_id, principal, now)
        shipment, facility = snapshot.shipment, snapshot.facility
        tz = facility["timezone"]
        docks = [dict(row) for row in db.execute(
            "SELECT dock_id,dock_code,dock_type,supports_refrigerated,max_vehicle_weight_kg,dock_status "
            "FROM docks WHERE facility_id=? ORDER BY dock_code", (facility["facility_id"],))]
        current = current_appointment(db, shipment_id)
        driver = row_dict(db.execute("SELECT driver_name,phone FROM drivers WHERE driver_id=?",
                                     (snapshot.shipment["driver_id"],)).fetchone()) or {}
        contacts = [dict(row) for row in db.execute(
            "SELECT contact_role,contact_name,phone,email FROM facility_contacts "
            "WHERE facility_id=? AND active_flag=1 ORDER BY contact_id", (facility["facility_id"],))]
    dock_fit = {}
    slots = []
    for slot in sorted(snapshot.slots, key=lambda s: (s["slot_start_ts"], s["dock_code"])):
        reasons = evaluate_slot(snapshot, slot).reason_codes
        dock_fit.setdefault(slot["dock_id"], not DOCK_FIT_REASONS.intersection(reasons))
        if slot["hold_id"]:
            state = "held"
        elif slot["appointment_id"]:
            state = "booked"
        elif (slot["slot_status"] != "OPEN" or slot["dock_status"] != "ACTIVE"
              or {"DOCK_CLOSED", "FACILITY_CLOSED", "GATE_CLOSED"}.intersection(reasons)):
            state = "blocked"
        else:
            state = "free"
        start = _local(slot["slot_start_ts"], tz)
        slots.append({
            "slot_id": slot["slot_id"], "dock_id": slot["dock_id"], "dock_code": slot["dock_code"],
            "slot_start_ts": slot["slot_start_ts"], "slot_end_ts": slot["slot_end_ts"],
            "local_date": start.date().isoformat(), "local_start": f"{start:%H:%M}",
            "window": window_text(slot, tz), "state": state,
            "is_current_booking": slot.get("shipment_id") == shipment_id,
            "fits": not reasons, "reasons": [readable(code) for code in reasons],
        })
    for dock in docks:
        dock["compatible"] = dock_fit.get(dock["dock_id"])
    fits = [slot for slot in slots if slot["fits"]]
    notes = []
    arrival = snapshot.arrival
    if not fits:
        if arrival is None or snapshot.eta_confidence in {"LOW", "UNKNOWN"}:
            notes.append("The arrival time isn't confirmed. Update the ETA first.")
        compatible = {dock["dock_id"] for dock in docks if dock["compatible"]}
        later = [slot for slot in slots if slot["dock_id"] in compatible
                 and arrival and aware(slot["slot_start_ts"]) >= arrival]
        if arrival and not later:
            notes.append(f"No slots exist on a suitable dock after the truck arrives "
                         f"({arrival.astimezone(ZoneInfo(tz)):%d %b, %H:%M %Z}). "
                         "Agree extra capacity with the warehouse, then add a slot.")
        elif later:
            counted = {}
            for slot in later:
                for reason in slot["reasons"]:
                    counted[reason] = counted.get(reason, 0) + 1
            notes += [f"{count} later slot{'s' if count > 1 else ''}: {reason}"
                      for reason, count in sorted(counted.items(), key=lambda item: -item[1])]
    return {
        "shipment": {
            "shipment_id": shipment_id, "driver_id": shipment["driver_id"],
            "driver_name": driver.get("driver_name"), "driver_phone": driver.get("phone"),
            "facility_id": facility["facility_id"], "timezone": tz,
            "required_dock_type": shipment["required_dock_type"],
            "refrigerated": bool(shipment["temperature_control_required"]),
            "load_weight_kg": shipment["load_weight_kg"], "unload_minutes": shipment["expected_unload_min"],
            "eta": arrival.isoformat() if arrival else None, "eta_source": shipment["eta_source"],
            "eta_confidence": snapshot.eta_confidence,
            "urgency": snapshot.policy.get("urgency", "routine"), "cargo_tags": snapshot.policy.get("tags", []),
            "latest_unload_by": snapshot.policy.get("latest_unload_by"),
            "current_slot_id": current["slot_id"] if current else None,
        },
        "docks": docks, "slots": slots, "fits": fits, "notes": notes, "contacts": contacts,
        "evaluated_at": now.isoformat(),
    }


# ---------------------------------------------------------------- Add capacity

class NewSlot(BaseModel):
    dock_id: str
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    reason: str = Field(min_length=1, max_length=500)


@router.post("/operations/facilities/{facility_id}/slots")
def add_slot(facility_id: str, body: NewSlot, principal: PrincipalDep):
    require_coordinator(principal, facility_id)
    if body.ends_at <= body.starts_at or body.ends_at - body.starts_at > timedelta(hours=4):
        raise HTTPException(422, "A slot must end after it starts and last at most four hours")
    if not body.reason.strip():
        raise HTTPException(422, "Say who agreed this capacity")
    with write_transaction() as db:
        if not db.execute("SELECT 1 FROM docks WHERE dock_id=? AND facility_id=?",
                          (body.dock_id, facility_id)).fetchone():
            raise HTTPException(422, "Dock is outside the assigned facility")
        start, end = body.starts_at.isoformat(), body.ends_at.isoformat()
        overlap = db.execute(
            "SELECT slot_id FROM appointment_slots WHERE dock_id=? "
            "AND julianday(slot_start_ts)<julianday(?) AND julianday(slot_end_ts)>julianday(?) LIMIT 1",
            (body.dock_id, end, start),
        ).fetchone()
        if overlap:
            raise HTTPException(409, f"That time overlaps slot {overlap['slot_id']} on the same dock")
        now = _now().isoformat()
        slot_id = "SLOT-ADD-" + uuid4().hex[:10].upper()
        db.execute("INSERT INTO appointment_slots VALUES (?,?,?,?,?,'OPEN',NULL,?)",
                   (slot_id, facility_id, body.dock_id, start, end, now))
        audit(db, facility_id, principal.subject, "SLOT_ADDED", slot_id, body.model_dump(mode="json"), now)
        return {"code": "OK", "slot_id": slot_id, "dock_id": body.dock_id,
                "slot_start_ts": start, "slot_end_ts": end}


# ---------------------------------------------------------------- Book for driver

def book_for(db, case: dict, slot_id: str, actor: str, source: str, reference: str,
             now: datetime, allow_hold_id: str | None = None) -> dict:
    """Re-check the slot and swap the shipment's booking in the caller's transaction."""
    shipment_id = case["shipment_id"]
    _expire_holds(db)
    snapshot = load_snapshot(db, shipment_id, now)
    tz = snapshot.facility["timezone"]
    slot = next((item for item in snapshot.slots if item["slot_id"] == slot_id), None)
    if slot is None:
        raise _conflict(["SLOT_UNAVAILABLE"])
    old = current_appointment(db, shipment_id)
    if old and old["slot_id"] == slot_id:
        raise HTTPException(409, "The shipment is already booked in that slot")
    own_hold = allow_hold_id
    if not own_hold and slot["hold_id"]:
        owner = db.execute("SELECT shipment_id FROM slot_holds WHERE hold_id=?", (slot["hold_id"],)).fetchone()
        own_hold = slot["hold_id"] if owner and owner["shipment_id"] == shipment_id else None
    reasons = evaluate_slot(snapshot, slot, allow_hold_id=own_hold).reason_codes
    if reasons:
        raise _conflict(reasons)
    if old and (old["locked"] or old["appointment_status"] not in REPLACEABLE_STATUSES):
        raise _conflict(["APPOINTMENT_PROTECTED"])
    now_text = now.isoformat()
    appointment = replace_appointment(db, shipment_id, slot_id, old, source, reference, now_text)
    db.execute("UPDATE slot_holds SET status=CASE WHEN hold_id=? THEN 'CONFIRMED' ELSE 'RELEASED' END,"
               "updated_at=? WHERE shipment_id=? AND status='ACTIVE'", (own_hold, now_text, shipment_id))
    db.execute("UPDATE approval_requests SET status='STALE' WHERE case_id=? AND status='PENDING'",
               (case["case_id"],))
    message = f"Confirmed: {window_text(slot, tz)} · Dock {slot['dock_code']}."
    if old:
        message += " Your earlier booking is cancelled."
    add_message(db, case["case_id"], "setuhaul", "system", f"booked-{appointment['appointment_id']}",
                message, now_text)
    audit(db, case["facility_id"], actor, "SLOT_BOOKED", case["case_id"],
          {"slot_id": slot_id, "appointment_id": appointment["appointment_id"], "source": source}, now_text)
    resolve_case(db, shipment_id, actor, "This case is resolved.", now_text)
    return appointment


class Booking(BaseModel):
    slot_id: str
    reason: str = Field(min_length=1, max_length=1000)
    request_id: str = Field(min_length=8, max_length=128)


@router.post("/operations/cases/{case_id}/book")
def book_for_driver(case_id: str, body: Booking, principal: PrincipalDep):
    if not body.reason.strip():
        raise HTTPException(422, "Enter a reason for the booking")
    reference = f"OPS-{body.request_id}"
    try:
        with write_transaction() as db:
            case = get_case(db, case_id, principal, coordinator_only=True)
            replay = db.execute("SELECT * FROM appointments WHERE shipment_id=? AND warehouse_confirmation_ref=?",
                                (case["shipment_id"], reference)).fetchone()
            if replay:
                return {"code": "IDEMPOTENT_REPLAY", "appointment": dict(replay)}
            case = _claimed_case(db, case_id, principal)
            appointment = book_for(db, case, body.slot_id, principal.subject, "MANUAL_OVERRIDE",
                                   reference, _now())
            return {"code": "CONFIRMED", "appointment": appointment}
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, {"code": "SLOT_CONFLICT",
                                  "reasons": ["another booking took this slot first"]}) from exc


# ---------------------------------------------------------------- Offer to driver

class Offer(BaseModel):
    slot_id: str
    request_id: str = Field(min_length=8, max_length=128)


@router.post("/operations/cases/{case_id}/offers")
def offer_slot(case_id: str, body: Offer, principal: PrincipalDep):
    """Hold a slot for the driver and ask them to accept it in the app."""
    try:
        with write_transaction() as db:
            replay = db.execute("SELECT * FROM slot_offers WHERE request_id=?", (body.request_id,)).fetchone()
            if replay:
                return {"code": "IDEMPOTENT_REPLAY", "offer": dict(replay)}
            case = _claimed_case(db, case_id, principal)
            now = _now()
            _expire_holds(db)
            snapshot = load_snapshot(db, case["shipment_id"], now)
            tz = snapshot.facility["timezone"]
            slot = next((item for item in snapshot.slots if item["slot_id"] == body.slot_id), None)
            reasons = evaluate_slot(snapshot, slot).reason_codes if slot else ("SLOT_UNAVAILABLE",)
            if reasons:
                raise _conflict(reasons)
            now_text = now.isoformat()
            # One open offer and one active hold per shipment: replace any earlier ones.
            db.execute("UPDATE slot_offers SET status='WITHDRAWN',decided_at=? "
                       "WHERE shipment_id=? AND status='OFFERED'", (now_text, case["shipment_id"]))
            db.execute("UPDATE slot_holds SET status='RELEASED',updated_at=? "
                       "WHERE shipment_id=? AND status='ACTIVE'", (now_text, case["shipment_id"]))
            expires = now + timedelta(minutes=OFFER_MINUTES)
            hold_id, offer_id = "HLD-" + uuid4().hex[:12].upper(), "OFR-" + uuid4().hex[:12].upper()
            db.execute("INSERT INTO slot_holds VALUES (?,?,?,?,'ACTIVE',?,?,?,?)",
                       (hold_id, body.slot_id, case["shipment_id"], principal.subject, expires.isoformat(),
                        f"offer-{body.request_id}", now_text, now_text))
            db.execute("INSERT INTO slot_offers (offer_id,case_id,shipment_id,slot_id,hold_id,status,offered_by,"
                       "request_id,created_at,expires_at) VALUES (?,?,?,?,?,'OFFERED',?,?,?,?)",
                       (offer_id, case_id, case["shipment_id"], body.slot_id, hold_id, principal.subject,
                        body.request_id, now_text, expires.isoformat()))
            add_message(db, case_id, "setuhaul", "system", f"offer-{offer_id}",
                        f"Operations is holding {window_text(slot, tz)} · Dock {slot['dock_code']} for you "
                        f"until {expires.astimezone(ZoneInfo(tz)):%H:%M %Z}. Accept it in the app to book it.",
                        now_text)
            audit(db, case["facility_id"], principal.subject, "SLOT_OFFERED", case_id,
                  {"offer_id": offer_id, "slot_id": body.slot_id}, now_text)
            return {"code": "OFFERED", "offer_id": offer_id, "expires_at": expires.isoformat()}
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, {"code": "SLOT_CONFLICT",
                                  "reasons": ["another request took this slot first"]}) from exc


def _expire_offers(db, now: str) -> None:
    db.execute("UPDATE slot_offers SET status='EXPIRED',decided_at=? "
               "WHERE status='OFFERED' AND julianday(expires_at)<=julianday(?)", (now, now))


@router.get("/driver/offers")
def driver_offers(principal: PrincipalDep):
    if principal.role != "driver" or not principal.driver_id:
        raise HTTPException(403, "Only drivers receive slot offers")
    with write_transaction() as db:
        _expire_offers(db, _now().isoformat())
        _expire_holds(db)
        rows = db.execute(
            "SELECT o.offer_id,o.shipment_id,o.case_id,o.expires_at,sl.slot_start_ts,sl.slot_end_ts,"
            "d.dock_code,f.timezone FROM slot_offers o JOIN shipments s USING(shipment_id) "
            "JOIN appointment_slots sl ON sl.slot_id=o.slot_id JOIN docks d ON d.dock_id=sl.dock_id "
            "JOIN facilities f ON f.facility_id=sl.facility_id "
            "WHERE s.driver_id=? AND o.status='OFFERED' ORDER BY o.created_at", (principal.driver_id,),
        ).fetchall()
    return [{**dict(row), "window": window_text(dict(row), row["timezone"])} for row in rows]


def _driver_offer(db, offer_id: str, principal) -> dict:
    offer = row_dict(db.execute(
        "SELECT o.*,s.driver_id FROM slot_offers o JOIN shipments s USING(shipment_id) WHERE offer_id=?",
        (offer_id,),
    ).fetchone())
    if not offer:
        raise HTTPException(404, "Offer not found")
    if principal.role != "driver" or principal.driver_id != offer["driver_id"]:
        raise HTTPException(403, "Offer belongs to another driver")
    return offer


class OfferReply(BaseModel):
    request_id: str = Field(min_length=8, max_length=128)


@router.post("/offers/{offer_id}/accept")
def accept_offer(offer_id: str, body: OfferReply, principal: PrincipalDep):
    try:
        with write_transaction() as db:
            now = _now()
            _expire_offers(db, now.isoformat())
            offer = _driver_offer(db, offer_id, principal)
            if offer["status"] == "ACCEPTED":
                appointment = db.execute("SELECT * FROM appointments WHERE warehouse_confirmation_ref=?",
                                         (f"OFFER-{offer_id}",)).fetchone()
                return {"code": "IDEMPOTENT_REPLAY", "appointment": row_dict(appointment)}
            if offer["status"] != "OFFERED":
                raise HTTPException(409, {"code": "OFFER_" + offer["status"],
                                          "reasons": ["this offer is no longer open"]})
            case = get_case(db, offer["case_id"], principal)
            db.execute("UPDATE slot_offers SET status='ACCEPTED',decided_at=? WHERE offer_id=?",
                       (now.isoformat(), offer_id))
            appointment = book_for(db, case, offer["slot_id"], principal.subject, "DRIVER_CHAT",
                                   f"OFFER-{offer_id}", now, allow_hold_id=offer["hold_id"])
            return {"code": "CONFIRMED", "appointment": appointment}
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, {"code": "SLOT_CONFLICT",
                                  "reasons": ["another booking took this slot first"]}) from exc


@router.post("/offers/{offer_id}/decline")
def decline_offer(offer_id: str, body: OfferReply, principal: PrincipalDep):
    with write_transaction() as db:
        now = _now().isoformat()
        offer = _driver_offer(db, offer_id, principal)
        if offer["status"] != "OFFERED":
            return {"code": offer["status"]}
        db.execute("UPDATE slot_offers SET status='DECLINED',decided_at=? WHERE offer_id=?", (now, offer_id))
        db.execute("UPDATE slot_holds SET status='RELEASED',updated_at=? WHERE hold_id=? AND status='ACTIVE'",
                   (now, offer["hold_id"]))
        add_message(db, offer["case_id"], "setuhaul", "system", f"declined-{offer_id}",
                    "The driver declined the offered slot.", now)
        return {"code": "DECLINED"}


# ---------------------------------------------------------------- Hand-off

class Handoff(BaseModel):
    action: Literal[tuple(HANDOFF_LABELS)]
    note: str = Field(min_length=1, max_length=1000)
    next_update_at: AwareDatetime


@router.post("/operations/cases/{case_id}/handoff")
def record_handoff(case_id: str, body: Handoff, principal: PrincipalDep):
    """No slot can be booked yet: record what happens instead and when the driver hears next."""
    now = _now()
    if body.next_update_at <= now:
        raise HTTPException(422, "The next update must be in the future")
    if not body.note.strip():
        raise HTTPException(422, "Describe the hand-off")
    with write_transaction() as db:
        case = _claimed_case(db, case_id, principal)
        tz = db.execute("SELECT timezone FROM facilities WHERE facility_id=?",
                        (case["facility_id"],)).fetchone()["timezone"]
        due = body.next_update_at
        db.execute("UPDATE operations_cases SET next_update_at=? WHERE case_id=?", (due.isoformat(), case_id))
        add_message(db, case_id, "setuhaul", "system", f"handoff-{uuid4().hex}",
                    f"Operations update: {HANDOFF_LABELS[body.action]}. {body.note.strip()} "
                    f"Next update by {due.astimezone(ZoneInfo(tz)):%d %b, %H:%M %Z}.", now.isoformat())
        audit(db, case["facility_id"], principal.subject, "HANDOFF_RECORDED", case_id,
              body.model_dump(mode="json"), now.isoformat())
        return {"code": "OK", "case_id": case_id, "next_update_at": due.isoformat()}

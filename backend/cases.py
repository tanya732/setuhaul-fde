"""Durable handoffs and case conversations."""
import json
from datetime import timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from .auth import Principal, require_coordinator
from .clock import operating_now
from .db import driver_session_id, row_dict, write_transaction
from .scheduling import SchedulingSnapshot, aware, evaluate_slot
from .scheduling_store import current_appointment, load_snapshot


PRIORITY_URGENCY = {"CRITICAL": "urgent", "HIGH": "time_sensitive", "NORMAL": "routine", "LOW": "routine"}


def audit(db, facility_id: str, actor: str, action: str, reference: str, details: dict, now: str) -> None:
    db.execute(
        "INSERT INTO operations_audit (facility_id,actor_subject,action,reference,details_json,created_at) "
        "VALUES (?,?,?,?,?,?)", (facility_id, actor, action, reference, json.dumps(details), now),
    )


def add_message(db, case_id: str, author: str, author_type: str, request_id: str,
                message: str, now: str) -> dict:
    db.execute(
        "INSERT INTO case_messages (case_id,author_subject,author_type,request_id,message,created_at) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT(case_id,author_subject,request_id) DO NOTHING",
        (case_id, author, author_type, request_id, message, now),
    )
    result = dict(db.execute(
        "SELECT sequence,author_type,message,created_at FROM case_messages "
        "WHERE case_id=? AND author_subject=? AND request_id=?", (case_id, author, request_id),
    ).fetchone())
    if result["message"] != message:
        raise HTTPException(409, "Message request ID already used")
    return result


def bind_conversation(db, session_id: str, principal: Principal) -> None:
    identity = (principal.subject, principal.driver_id, principal.role)
    if (not db.execute("SELECT 1 FROM conversation_owners WHERE session_id=?", (session_id,)).fetchone()
            and db.execute("SELECT 1 FROM conversation_history WHERE session_id=?", (session_id,)).fetchone()):
        raise HTTPException(409, "Start a new conversation to continue")
    db.execute("INSERT INTO conversation_owners VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
               (session_id, *identity))
    owner = db.execute(
        "SELECT actor_subject,driver_id,role FROM conversation_owners WHERE session_id=?", (session_id,)
    ).fetchone()
    if principal.role == "driver":
        # A driver's conversation belongs to the driver ID, whichever sign-in they used.
        if (owner["role"], owner["driver_id"]) != ("driver", principal.driver_id):
            raise HTTPException(403, "Conversation belongs to another user")
    elif tuple(owner) != identity:
        raise HTTPException(403, "Conversation belongs to another user")


def open_case_for(db, shipment_id: str) -> dict | None:
    return row_dict(db.execute(
        "SELECT * FROM operations_cases WHERE shipment_id=? AND status='OPEN'", (shipment_id,)
    ).fetchone())


def resolve_case(db, shipment_id: str, actor: str, note: str, now: str) -> str | None:
    """Close the shipment's open case, if any, and tell the driver why."""
    case = open_case_for(db, shipment_id)
    if not case:
        return None
    db.execute("UPDATE operations_cases SET status='RESOLVED' WHERE case_id=?", (case["case_id"],))
    # An offer only makes sense while the case is open.
    for offer in db.execute("SELECT offer_id,hold_id FROM slot_offers WHERE case_id=? AND status='OFFERED'",
                            (case["case_id"],)).fetchall():
        db.execute("UPDATE slot_offers SET status='WITHDRAWN',decided_at=? WHERE offer_id=?", (now, offer["offer_id"]))
        db.execute("UPDATE slot_holds SET status='RELEASED',updated_at=? WHERE hold_id=? AND status='ACTIVE'",
                   (now, offer["hold_id"]))
    add_message(db, case["case_id"], "setuhaul", "system", f"resolved-{case['case_id']}", note, now)
    audit(db, case["facility_id"], actor, "CASE_RESOLVED", case["case_id"], {"note": note}, now)
    return case["case_id"]


def get_case(db, case_id: str, principal: Principal, *, coordinator_only: bool = False) -> dict:
    row = row_dict(db.execute(
        "SELECT c.*,s.driver_id FROM operations_cases c JOIN shipments s USING(shipment_id) WHERE case_id=?",
        (case_id,),
    ).fetchone())
    if not row:
        raise HTTPException(404, "Case not found")
    if coordinator_only or principal.role != "driver":
        require_coordinator(principal, row["facility_id"])
    elif not principal.driver_id or principal.driver_id != row["driver_id"]:
        raise HTTPException(403, "Case belongs to another driver")
    return row


def case_summary(case: dict) -> dict:
    return {key: case[key] for key in
            ("case_id", "shipment_id", "status", "next_update_at", "created_at")}


def get_or_create_case(db, shipment_id: str, principal: Principal, snapshot: SchedulingSnapshot,
                       reason_codes: list[str]) -> dict:
    shipment = snapshot.shipment
    facility_id = shipment["destination_facility_id"]
    if principal.role == "driver":
        if principal.driver_id != shipment["driver_id"]:
            raise HTTPException(403, "Shipment belongs to another driver")
    else:
        require_coordinator(principal, facility_id)
    case = row_dict(db.execute(
        "SELECT * FROM operations_cases WHERE shipment_id=? AND status='OPEN'", (shipment_id,)
    ).fetchone())
    if case:
        return case
    now = snapshot.now.isoformat()
    timezone = ZoneInfo(snapshot.facility["timezone"])
    first = (snapshot.arrival or snapshot.now).astimezone(timezone).date()
    verified_days = snapshot.published_dates
    deadline = snapshot.policy.get("latest_unload_by")
    last = aware(deadline).astimezone(timezone).date() if deadline else first + timedelta(days=1)
    span = max((last - first).days + 1, 1)
    verified_in_range = sorted(day for day in verified_days if first.isoformat() <= day <= last.isoformat())
    all_days_published = len(verified_in_range) == span
    capacity_exhausted = (all_days_published and not any(
        evaluate_slot(snapshot, slot).eligible for slot in snapshot.slots
    ))
    evidence = {
        "appointment": current_appointment(db, shipment_id),
        # Verified urgency if operations set one; otherwise a display default from the priority code.
        "urgency": snapshot.policy.get("urgency") or PRIORITY_URGENCY.get(shipment.get("priority_code"), "routine"),
        "priority": shipment.get("priority_code"),
        "product_category": shipment.get("product_category"),
        "refrigerated": bool(shipment.get("temperature_control_required")),
        "cargo_tags": snapshot.policy.get("tags", []),
        "handling": snapshot.policy.get("handling", []),
        "latest_unload_by": deadline,
        "deadline_source": snapshot.policy.get("deadline_source"),
        "eta": snapshot.arrival.isoformat() if snapshot.arrival else None,
        "eta_source": "GATE_CHECKIN" if shipment["gate_in_ts"] else shipment["eta_source"],
        "eta_confidence": snapshot.eta_confidence,
        "published_dates": verified_in_range,
        "schedule_coverage": ("NO_FEASIBLE_PUBLISHED_CAPACITY" if capacity_exhausted
                              else "PUBLISHED" if all_days_published else "SCHEDULE_UNVERIFIED"),
        "reason_codes": reason_codes,
    }
    closure = db.execute(
        "SELECT closure_id FROM receiving_closures WHERE facility_id=? AND scope IN ('facility','gate') "
        "AND cleared_at IS NULL AND (ends_at IS NULL OR julianday(ends_at)>julianday(?)) "
        "AND julianday(starts_at)<=julianday(?) ORDER BY starts_at,closure_id LIMIT 1",
        (facility_id, evidence["eta"] or now, evidence["eta"] or now),
    ).fetchone()
    incident_id = closure["closure_id"] if closure else None
    if incident_id:
        db.execute("INSERT OR IGNORE INTO scheduling_incidents VALUES (?)", (incident_id,))
    case_id = "CASE-" + uuid4().hex[:12].upper()
    due = snapshot.now + timedelta(minutes=15 if evidence["urgency"] in {"urgent","emergency"} else 60)
    db.execute(
        "INSERT INTO operations_cases "
        "(case_id,shipment_id,facility_id,incident_id,evidence_json,next_update_at,created_at) VALUES (?,?,?,?,?,?,?)",
        (case_id, shipment_id, facility_id, incident_id, json.dumps(evidence), due.isoformat(), now),
    )
    add_message(db, case_id, "setuhaul", "system", "created",
                f"Case {case_id} is open with operations. No replacement appointment has been confirmed. "
                f"Next update due {due.astimezone(timezone):%d %b, %H:%M %Z}.", now)
    audit(db, facility_id, principal.subject, "CASE_OPENED", case_id, {"reason_codes": reason_codes}, now)
    return dict(db.execute("SELECT * FROM operations_cases WHERE case_id=?", (case_id,)).fetchone())


def report_driver_problem(shipment_id: str, principal: Principal, summary: str) -> dict:
    """Open (or reuse) the shipment's operations case when a driver reports a problem.

    The driver's own words are mirrored into the case by /chat; the summary gives the
    coordinator a one-line version of what happened.
    """
    with write_transaction() as db:
        now = operating_now()
        snapshot = load_snapshot(db, shipment_id, now)
        if snapshot is None:
            return {"code": "NOT_FOUND", "message": "Shipment not found"}
        existing = open_case_for(db, shipment_id)
        case = get_or_create_case(db, shipment_id, principal, snapshot, ["DRIVER_REPORTED_PROBLEM"])
        if principal.role == "driver":
            session_id = driver_session_id(principal.driver_id)
            bind_conversation(db, session_id, principal)
            db.execute("INSERT OR IGNORE INTO case_conversations VALUES (?,?)", (case["case_id"], session_id))
        summary = " ".join(summary.split())[:500]
        if summary:
            add_message(db, case["case_id"], "setuhaul", "system", f"chat:summary:{uuid4().hex}",
                        f"Driver report: {summary}", now.isoformat())
        return {"code": "CASE_OPEN", "case_id": case["case_id"], "new_case": existing is None}

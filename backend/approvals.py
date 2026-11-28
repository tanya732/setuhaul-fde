"""Persist, review and atomically apply one direct change or one displacement."""
import hashlib
import json
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from .auth import Principal, require_coordinator
from .cases import add_message, audit, get_or_create_case, resolve_case
from .config import settings
from .db import row_dict
from .scheduling import URGENCIES, aware, evaluate_slot, rank_slots
from .scheduling_store import REPLACEABLE_STATUSES, current_appointment, load_snapshot, replace_appointment


def slot_by_id(snapshot, slot_id):
    return next((slot for slot in snapshot.slots if slot["slot_id"] == slot_id), None)


def protected(snapshot, appointment):
    return bool(appointment and (
        appointment["locked"] or appointment["appointment_status"] not in REPLACEABLE_STATUSES
        or snapshot.shipment["current_status"] in {"IN_DOCK", "COMPLETED", "CANCELLED"}
    ))


def move_details(snapshot, appointment, target):
    original = slot_by_id(snapshot, appointment["slot_id"]) if appointment else None
    return {
        "shipment_id": snapshot.shipment["shipment_id"], "from_slot": original,
        "to_slot": target, "appointment_id": appointment["appointment_id"] if appointment else None,
        "appointment_version": appointment["updated_at"] if appointment else None,
        "policy_version": snapshot.policy.get("version"),
        "latest_unload_by": snapshot.policy.get("latest_unload_by"),
        "urgency": snapshot.policy.get("urgency", "routine"),
        "eta": snapshot.arrival.isoformat() if snapshot.arrival else None,
        "eta_confidence": snapshot.eta_confidence,
    }


def published(snapshot, slot):
    day = aware(slot["slot_start_ts"]).astimezone(ZoneInfo(snapshot.facility["timezone"])).date()
    return day.isoformat() in snapshot.published_dates


def choose_moves(db, snapshot, requested_slot_id, now):
    shipment_id = snapshot.shipment["shipment_id"]
    original = current_appointment(db, shipment_id)
    if protected(snapshot, original):
        return []
    direct = rank_slots(snapshot)
    eligible_open = bool(direct)
    if requested_slot_id:
        direct = [slot for slot in direct if slot["slot_id"] == requested_slot_id]
    if direct:
        return ([move_details(snapshot, original, direct[0])]
                if original and snapshot.policy.get("latest_unload_by") else [])
    if eligible_open:
        return []
    urgency = URGENCIES.index(snapshot.policy.get("urgency", "routine"))
    if urgency == 0 or not snapshot.policy.get("latest_unload_by"):
        return []
    options = []
    for target in snapshot.slots:
        if ((requested_slot_id and requested_slot_id != target["slot_id"])
                or not target["appointment_id"] or target["shipment_id"] == shipment_id
                or not published(snapshot, target)):
            continue
        if not evaluate_slot(snapshot, target, allow_occupied_by=target["appointment_id"]).eligible:
            continue
        displaced = load_snapshot(db, target["shipment_id"], now)
        occupied = current_appointment(db, target["shipment_id"])
        if (not occupied or protected(displaced, occupied)
                or occupied["appointment_id"] != target["appointment_id"]
                or not displaced.policy.get("latest_unload_by")):
            continue
        displaced_urgency = URGENCIES.index(displaced.policy.get("urgency", "routine"))
        if displaced_urgency >= urgency:
            continue
        replacements = [slot for slot in rank_slots(displaced)
                        if published(displaced, slot)
                        and aware(slot["slot_start_ts"]) > aware(target["slot_start_ts"])]
        if not replacements:
            continue
        replacement = replacements[0]
        options.append((
            (displaced_urgency, aware(replacement["slot_start_ts"]), occupied["appointment_id"],
             replacement["slot_id"], target["slot_id"]),
            [move_details(displaced, occupied, replacement), move_details(snapshot, original, target)],
        ))
    return min(options, key=lambda option: option[0])[1] if options else []


def queue_alert(db, proposal_id, facility_id, now):
    config = settings()
    try:
        recipients = json.loads(config.notification_recipients)
    except ValueError:
        recipients = {}
    recipient = recipients.get(facility_id) if isinstance(recipients, dict) else None
    if not isinstance(recipient, str) or not recipient.strip():
        recipient = None
    if config.notification_mode == "simulated":
        recipient = recipient or f"demo:{facility_id}"
    if not recipient or config.notification_mode not in {"simulated", "email"}:
        return
    db.execute(
        "INSERT INTO approval_notifications (job_id,proposal_id,channel,recipient,status,due_at) "
        "VALUES (?,?,?,?,'QUEUED',?) ON CONFLICT(proposal_id,channel,recipient) DO NOTHING",
        (uuid4().hex, proposal_id, config.notification_mode, recipient, now),
    )


def propose_move(db, case, requested_slot_id, principal, now):
    snapshot = load_snapshot(db, case["shipment_id"], now)
    if requested_slot_id:
        # An approval request leaves capacity unlocked while it waits for review.
        selected = slot_by_id(snapshot, requested_slot_id)
        if selected and selected["hold_id"]:
            db.execute(
                "UPDATE slot_holds SET status='RELEASED',updated_at=? WHERE hold_id=? AND "
                "shipment_id=? AND owner_subject=? AND status='ACTIVE'",
                (now.isoformat(), selected["hold_id"], case["shipment_id"], principal.subject),
            )
            snapshot = load_snapshot(db, case["shipment_id"], now)
    moves = choose_moves(db, snapshot, requested_slot_id, now)
    if not moves:
        return None
    moves_json = json.dumps(moves, sort_keys=True)
    digest = hashlib.sha256(moves_json.encode()).hexdigest()
    now_text = now.isoformat()
    db.execute(
        "UPDATE approval_requests SET status='EXPIRED' "
        "WHERE case_id=? AND status='PENDING' AND julianday(expires_at)<=julianday(?)",
        (case["case_id"], now_text),
    )
    prior = db.execute(
        "SELECT * FROM approval_requests WHERE case_id=? AND signature=? AND status='PENDING'",
        (case["case_id"], digest),
    ).fetchone()
    if prior:
        return serialize(dict(prior))
    proposal_id = "APR-" + uuid4().hex[:12].upper()
    urgency = moves[-1]["urgency"]
    expiry = now + timedelta(minutes=15 if urgency in {"urgent", "emergency"} else 60)
    reason = ("Move one lower-urgency booking to a feasible later window." if len(moves) == 2
              else "Replace a confirmed appointment with an open compatible window.")
    db.execute(
        "INSERT INTO approval_requests (proposal_id,case_id,facility_id,status,moves_json,signature,"
        "urgency,reason,requested_by,created_at,expires_at) VALUES (?,?,?,'PENDING',?,?,?,?,?,?,?)",
        (proposal_id, case["case_id"], case["facility_id"], moves_json, digest,
         urgency, reason, principal.subject, now_text, expiry.isoformat()),
    )
    queue_alert(db, proposal_id, case["facility_id"], now_text)
    add_message(db, case["case_id"], "setuhaul", "system", proposal_id,
                f"Request {proposal_id} is awaiting coordinator approval. Your existing booking is unchanged.",
                now_text)
    audit(db, case["facility_id"], principal.subject, "APPROVAL_REQUESTED", proposal_id,
          {"case_id": case["case_id"], "urgency": urgency}, now_text)
    return serialize(dict(db.execute("SELECT * FROM approval_requests WHERE proposal_id=?",
                                     (proposal_id,)).fetchone()))


def serialize(proposal):
    proposal["moves"] = json.loads(proposal.pop("moves_json"))
    proposal.pop("signature")
    return proposal


def load_proposal(db, proposal_id, principal):
    proposal = row_dict(db.execute(
        "SELECT * FROM approval_requests WHERE proposal_id=?", (proposal_id,)
    ).fetchone())
    if not proposal:
        raise HTTPException(404, "Approval request not found")
    require_coordinator(principal, proposal["facility_id"])
    return serialize(proposal)


def validate_moves(db, proposal, now):
    validated = []
    for move in proposal["moves"]:
        snapshot = load_snapshot(db, move["shipment_id"], now)
        old = current_appointment(db, move["shipment_id"])
        target = slot_by_id(snapshot, move["to_slot"]["slot_id"])
        if not target or protected(snapshot, old):
            return []
        expected_occupant = (proposal["moves"][0]["appointment_id"]
                             if len(proposal["moves"]) == 2 and len(validated) == 1 else None)
        if (target["appointment_id"] != expected_occupant or
                not evaluate_slot(snapshot, target, allow_occupied_by=expected_occupant).eligible):
            return []
        if len(proposal["moves"]) == 2 and not published(snapshot, target):
            return []
        if move_details(snapshot, old, target) != move:
            return []
        validated.append((snapshot, old, target))
    return validated


def decide(db, proposal_id, principal: Principal, action, reason, request_id, trace_id, now):
    proposal = load_proposal(db, proposal_id, principal)
    if proposal["status"] != "PENDING":
        if (proposal["decision_key"], proposal["decided_by"], proposal["decision_action"],
                proposal["decision_reason"]) == (request_id, principal.subject, action, reason):
            return proposal
        raise HTTPException(409, "Approval has already been decided")
    now_text = now.isoformat()
    if now >= aware(proposal["expires_at"]):
        status = "EXPIRED"
    elif action == "reject":
        status = "REJECTED"
    else:
        validated = validate_moves(db, proposal, now)
        status = "COMMITTED" if validated else "STALE"
        if validated:
            commit_moves(db, proposal, principal, validated, now_text)
    db.execute(
        "UPDATE approval_requests SET status=?,decided_by=?,decision_reason=?,decision_key=?,"
        "decision_action=?,decided_at=?,trace_id=? WHERE proposal_id=?",
        (status, principal.subject, reason, request_id, action, now_text, trace_id, proposal_id),
    )
    details = {"case_id": proposal["case_id"], "reason": reason, "trace_id": trace_id}
    audit(db, proposal["facility_id"], principal.subject, status, proposal_id, details, now_text)
    if status != "COMMITTED":
        add_message(db, proposal["case_id"], "setuhaul", "system", f"{proposal_id}-result",
                    f"Request {proposal_id} was {status.lower()}. Your existing appointment was not changed.",
                    now_text)
    return load_proposal(db, proposal_id, principal)


def commit_moves(db, proposal, principal, validated, now):
    # Insert the displaced shipment's new appointment first to free the urgent slot.
    proposal_id = proposal["proposal_id"]
    for snapshot, old, slot in validated:
        shipment_id = snapshot.shipment["shipment_id"]
        case = get_or_create_case(db, shipment_id, principal, snapshot, ["APPROVED_RESCHEDULE"])
        appointment = replace_appointment(db, shipment_id, slot["slot_id"], old,
                                          "SCHEDULING_TOOL", proposal_id, now)
        local = aware(slot["slot_start_ts"]).astimezone(ZoneInfo(snapshot.facility["timezone"]))
        add_message(db, case["case_id"], "setuhaul", "system", f"{proposal_id}-booking",
                    f"Appointment {appointment['appointment_id']} is confirmed for "
                    f"{local:%d %b %Y, %H:%M %Z} at dock {slot['dock_code']}.", now)
        resolve_case(db, shipment_id, principal.subject,
                     "Your new appointment is confirmed and this case is resolved.", now)

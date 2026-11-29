"""Case and scheduling controls exposed to authenticated users."""
import json
from datetime import date
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, Field

from .auth import PrincipalDep, require_coordinator
from .cases import (add_message, audit, bind_conversation, case_summary, get_case,
                    get_or_create_case, resolve_case)
from .clock import operating_now
from .db import connect, now_iso, write_transaction
from .scheduling import aware, evaluate_slot, rank_slots
from .scheduling_store import load_snapshot


router = APIRouter()


class OpenCase(BaseModel):
    session_id: str | None = Field(default=None, min_length=8, max_length=128)


class CaseMessage(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    request_id: str = Field(min_length=8, max_length=128)


class ShipmentPolicy(BaseModel):
    urgency: Literal["routine", "time_sensitive", "urgent", "emergency"]
    cargo_tags: list[str] = Field(default_factory=list, max_length=20)
    handling: list[str] = Field(default_factory=list, max_length=20)
    latest_unload_by: AwareDatetime | None = None
    deadline_source: str | None = None
    reason: str = Field(min_length=1, max_length=500)
    verified_eta: AwareDatetime | None = None


class SchedulePublication(BaseModel):
    valid_until: AwareDatetime


class Closure(BaseModel):
    scope: Literal["facility", "gate", "dock"]
    dock_id: str | None = None
    starts_at: AwareDatetime
    ends_at: AwareDatetime | None = None
    reason: str = Field(min_length=1, max_length=500)


def load_shipment(db, shipment_id):
    snapshot = load_snapshot(db, shipment_id, operating_now())
    if snapshot is None:
        raise HTTPException(404, "Shipment not found")
    return snapshot


def link_case(db, case_id, session_id, principal):
    if session_id:
        bind_conversation(db, session_id, principal)
        db.execute("INSERT OR IGNORE INTO case_conversations VALUES (?,?)", (case_id, session_id))


@router.post("/shipments/{shipment_id}/cases")
def open_case(shipment_id: str, principal: PrincipalDep, body: OpenCase | None = None):
    with write_transaction() as db:
        snapshot = load_shipment(db, shipment_id)
        reasons = (["DRIVER_REQUESTED_REVIEW"] if rank_slots(snapshot) else
                   sorted({r for slot in snapshot.slots for r in evaluate_slot(snapshot, slot).reason_codes})
                   or ["SCHEDULE_UNVERIFIED"])
        case = get_or_create_case(db, shipment_id, principal, snapshot, reasons)
        if body:
            link_case(db, case["case_id"], body.session_id, principal)
        return case_summary(case)


@router.get("/shipments/{shipment_id}/cases")
def driver_cases(shipment_id: str, principal: PrincipalDep):
    with connect() as db:
        snapshot = load_shipment(db, shipment_id)
        if principal.role != "driver" or principal.driver_id != snapshot.shipment["driver_id"]:
            raise HTTPException(403, "Driver case list is limited to the assigned shipment")
        return [case_summary(dict(row)) for row in db.execute(
            "SELECT * FROM operations_cases WHERE shipment_id=? ORDER BY created_at DESC", (shipment_id,),
        )]


@router.get("/operations/cases")
def list_cases(principal: PrincipalDep):
    require_coordinator(principal, principal.facility_id)
    with connect() as db:
        return [dict(row) for row in db.execute(
            "SELECT case_id,shipment_id,status,owner_subject,next_update_at,created_at "
            "FROM operations_cases WHERE facility_id=? ORDER BY status,next_update_at,case_id",
            (principal.facility_id,),
        )]


URGENCY_RANK = {"emergency": 0, "urgent": 1, "time_sensitive": 2, "routine": 3}


@router.get("/operations/queue")
def attention_queue(principal: PrincipalDep):
    """Everything waiting on this facility's coordinator: open cases, with any pending approval."""
    require_coordinator(principal, principal.facility_id)
    with write_transaction() as db:
        db.execute(
            "UPDATE approval_requests SET status='EXPIRED' WHERE facility_id=? "
            "AND status='PENDING' AND julianday(expires_at)<=julianday(?)",
            (principal.facility_id, now_iso()),
        )
        items = []
        for row in db.execute(
            "SELECT c.*,s.driver_id FROM operations_cases c JOIN shipments s USING(shipment_id) "
            "WHERE c.facility_id=? AND c.status='OPEN'", (principal.facility_id,),
        ).fetchall():
            evidence = json.loads(row["evidence_json"])
            last = db.execute(
                "SELECT message,created_at FROM case_messages WHERE case_id=? AND author_type='driver' "
                "ORDER BY sequence DESC LIMIT 1", (row["case_id"],),
            ).fetchone()
            approval = db.execute(
                "SELECT proposal_id,expires_at FROM approval_requests WHERE case_id=? AND status='PENDING' "
                "ORDER BY created_at DESC LIMIT 1", (row["case_id"],),
            ).fetchone()
            capacity = db.execute(
                "SELECT status,answer_by FROM capacity_requests WHERE case_id=? "
                "ORDER BY created_at DESC LIMIT 1", (row["case_id"],),
            ).fetchone()
            planner = None
            if capacity:
                planner = capacity["status"]
                if planner == "PENDING" and aware(capacity["answer_by"]) <= operating_now():
                    planner = "OVERDUE"
            items.append({
                "case_id": row["case_id"], "shipment_id": row["shipment_id"], "driver_id": row["driver_id"],
                "urgency": evidence.get("urgency", "routine"), "reason_codes": evidence.get("reason_codes", []),
                "owner_subject": row["owner_subject"], "next_update_at": row["next_update_at"],
                "created_at": row["created_at"],
                "last_driver_message": last["message"] if last else None,
                "last_driver_message_at": last["created_at"] if last else None,
                "pending_proposal_id": approval["proposal_id"] if approval else None,
                "proposal_expires_at": approval["expires_at"] if approval else None,
                "planner_status": planner,
            })
    # Surface cases with decisions to make or overdue planner answers.
    return sorted(items, key=lambda item: (item["pending_proposal_id"] is None and
                                           item["planner_status"] not in {"APPROVED", "REJECTED", "OVERDUE"},
                                           URGENCY_RANK.get(item["urgency"], 3), item["next_update_at"]))


class CaseResolution(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


@router.post("/operations/cases/{case_id}/resolve")
def resolve(case_id: str, body: CaseResolution, principal: PrincipalDep):
    require_coordinator(principal, principal.facility_id)
    if not body.reason.strip():
        raise HTTPException(422, "Enter a reason for closing the case")
    with write_transaction() as db:
        case = get_case(db, case_id, principal, coordinator_only=True)
        if case["status"] != "OPEN":
            raise HTTPException(409, "Case is already closed")
        if db.execute("SELECT 1 FROM approval_requests WHERE case_id=? AND status='PENDING'",
                      (case_id,)).fetchone():
            raise HTTPException(409, "Approve or reject the pending request first")
        resolve_case(db, case["shipment_id"], principal.subject,
                     f"Operations closed this case: {body.reason.strip()}", now_iso())
        return {"case_id": case_id, "status": "RESOLVED"}


@router.get("/operations/cases/{case_id}")
def case_detail(case_id: str, principal: PrincipalDep):
    require_coordinator(principal, principal.facility_id)
    with connect() as db:
        case = get_case(db, case_id, principal, coordinator_only=True)
        case["evidence"] = json.loads(case.pop("evidence_json"))
        # Case events, plus shipment events (such as ETA updates) since the case opened.
        case["timeline"] = [dict(row) for row in db.execute(
            "SELECT actor_subject,action,details_json,created_at FROM operations_audit "
            "WHERE facility_id=? AND (reference=? OR (reference=? AND created_at>=?)) ORDER BY event_id",
            (case["facility_id"], case_id, case["shipment_id"], case["created_at"]),
        )]
        return case


@router.post("/operations/cases/{case_id}/claim")
def claim_case(case_id: str, principal: PrincipalDep):
    require_coordinator(principal, principal.facility_id)
    with write_transaction() as db:
        case = get_case(db, case_id, principal, coordinator_only=True)
        if case["status"] != "OPEN" or case["owner_subject"] not in {None, principal.subject}:
            raise HTTPException(409, "Case cannot be claimed")
        if not case["owner_subject"]:
            now = now_iso()
            db.execute("UPDATE operations_cases SET owner_subject=? WHERE case_id=?",
                       (principal.subject, case_id))
            audit(db, case["facility_id"], principal.subject, "CASE_CLAIMED", case_id, {}, now)
            add_message(db, case_id, "setuhaul", "system", "claimed",
                        "A coordinator has picked up this case.", now)
        return {"case_id": case_id, "owner_subject": principal.subject}


@router.get("/cases/{case_id}/messages")
def case_messages(case_id: str, principal: PrincipalDep):
    with connect() as db:
        get_case(db, case_id, principal)
        return [dict(row) for row in db.execute(
            "SELECT sequence,author_type,message,created_at FROM case_messages "
            "WHERE case_id=? ORDER BY sequence", (case_id,),
        )]


@router.post("/cases/{case_id}/messages")
def post_case_message(case_id: str, principal: PrincipalDep, body: CaseMessage):
    with write_transaction() as db:
        case = get_case(db, case_id, principal)
        if case["status"] != "OPEN":
            raise HTTPException(409, "Case is closed")
        if principal.role == "operations" and case["owner_subject"] != principal.subject:
            raise HTTPException(409, "Claim the case before replying")
        if not body.message.strip():
            raise HTTPException(422, "Message cannot be blank")
        return add_message(db, case_id, principal.subject,
                           "driver" if principal.role == "driver" else "coordinator",
                           body.request_id, body.message.strip(), now_iso())


@router.put("/operations/shipments/{shipment_id}/policy")
def verify_policy(shipment_id: str, principal: PrincipalDep, body: ShipmentPolicy):
    require_coordinator(principal, principal.facility_id)
    if bool(body.latest_unload_by) != bool(body.deadline_source and body.deadline_source.strip()):
        raise HTTPException(422, "Provide a verified deadline and its source together")
    with write_transaction() as db:
        snapshot = load_shipment(db, shipment_id)
        facility_id = snapshot.shipment["destination_facility_id"]
        require_coordinator(principal, facility_id)
        deadline = body.latest_unload_by.isoformat() if body.latest_unload_by else None
        db.execute(
            "INSERT INTO shipment_scheduling_policy "
            "(shipment_id,urgency,latest_unload_by,deadline_source,handling_json,verified_by,verification_reason) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(shipment_id) DO UPDATE SET urgency=excluded.urgency,"
            "latest_unload_by=excluded.latest_unload_by,deadline_source=excluded.deadline_source,"
            "handling_json=excluded.handling_json,verified_by=excluded.verified_by,"
            "verification_reason=excluded.verification_reason,version=version+1",
            (shipment_id, body.urgency, deadline, body.deadline_source, json.dumps(sorted(set(body.handling))),
             principal.subject, body.reason),
        )
        db.execute("DELETE FROM shipment_cargo_tags WHERE shipment_id=?", (shipment_id,))
        db.executemany("INSERT INTO shipment_cargo_tags VALUES (?,?)",
                       [(shipment_id, tag) for tag in sorted(set(body.cargo_tags))])
        now = now_iso()
        if body.verified_eta:
            eta = body.verified_eta.isoformat()
            db.execute(
                "INSERT INTO eta_updates (eta_update_id,shipment_id,source_type,declared_eta_ts,"
                "confidence_code,note,created_at) VALUES (?,?,'OPERATIONS_OVERRIDE',?,'HIGH',?,?)",
                (uuid4().hex, shipment_id, eta, body.reason, now),
            )
            db.execute("UPDATE shipments SET latest_eta_ts=?,updated_at=? WHERE shipment_id=?",
                       (eta, now, shipment_id))
        audit(db, facility_id, principal.subject, "POLICY_VERIFIED", shipment_id,
              body.model_dump(mode="json"), now)
        return {"shipment_id": shipment_id, "code": "OK"}


def require_facility_staff(db, principal, facility_id):
    if principal.role not in {"operations", "warehouse_planner"} or principal.facility_id != facility_id:
        raise HTTPException(403, "Facility assignment required")
    if not db.execute("SELECT 1 FROM facilities WHERE facility_id=?", (facility_id,)).fetchone():
        raise HTTPException(404, "Facility not found")


@router.put("/operations/facilities/{facility_id}/schedule/{local_date}")
def publish_schedule(facility_id: str, local_date: date, principal: PrincipalDep, body: SchedulePublication):
    now = operating_now()
    if body.valid_until <= now:
        raise HTTPException(422, "Schedule coverage must expire in the future")
    with write_transaction() as db:
        require_facility_staff(db, principal, facility_id)
        db.execute(
            "INSERT INTO facility_schedule_coverage VALUES (?,?,?,?,?) "
            "ON CONFLICT(facility_id,local_date) DO UPDATE SET published_at=excluded.published_at,"
            "valid_until=excluded.valid_until,published_by=excluded.published_by",
            (facility_id, local_date.isoformat(), now.isoformat(), body.valid_until.isoformat(), principal.subject),
        )
        audit(db, facility_id, principal.subject, "SCHEDULE_PUBLISHED", local_date.isoformat(),
              body.model_dump(mode="json"), now.isoformat())
        return {"local_date": local_date, "code": "OK"}


@router.post("/operations/facilities/{facility_id}/closures")
def report_closure(facility_id: str, principal: PrincipalDep, body: Closure):
    if (body.scope == "dock") != bool(body.dock_id) or (body.ends_at and body.ends_at <= body.starts_at):
        raise HTTPException(422, "Check closure scope, dock and time range")
    with write_transaction() as db:
        require_facility_staff(db, principal, facility_id)
        if body.dock_id and not db.execute(
            "SELECT 1 FROM docks WHERE dock_id=? AND facility_id=?", (body.dock_id, facility_id)
        ).fetchone():
            raise HTTPException(422, "Dock is outside the assigned facility")
        closure_id = "CLS-" + uuid4().hex[:12].upper()
        db.execute(
            "INSERT INTO receiving_closures "
            "(closure_id,facility_id,scope,dock_id,starts_at,ends_at,reported_by,reason) VALUES (?,?,?,?,?,?,?,?)",
            (closure_id, facility_id, body.scope, body.dock_id, body.starts_at.isoformat(),
             body.ends_at.isoformat() if body.ends_at else None, principal.subject, body.reason),
        )
        audit(db, facility_id, principal.subject, "CLOSURE_REPORTED", closure_id,
              body.model_dump(mode="json"), now_iso())
        return {"closure_id": closure_id}


@router.post("/operations/facilities/{facility_id}/closures/{closure_id}/clear")
def clear_closure(facility_id: str, closure_id: str, principal: PrincipalDep):
    with write_transaction() as db:
        require_facility_staff(db, principal, facility_id)
        now = now_iso()
        changed = db.execute(
            "UPDATE receiving_closures SET cleared_at=?,cleared_by=? "
            "WHERE closure_id=? AND facility_id=? AND cleared_at IS NULL",
            (now, principal.subject, closure_id, facility_id),
        )
        if changed.rowcount:
            audit(db, facility_id, principal.subject, "CLOSURE_CLEARED", closure_id, {}, now)
        elif not db.execute("SELECT 1 FROM receiving_closures WHERE closure_id=? AND facility_id=?",
                            (closure_id, facility_id)).fetchone():
            raise HTTPException(404, "Closure not found")
        return {"code": "OK"}


class ProposedSlot(BaseModel):
    slot_id: str | None = None


class ApprovalDecision(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str = Field(min_length=1, max_length=1000)
    request_id: str = Field(min_length=8, max_length=128)


@router.post("/cases/{case_id}/proposals")
def request_approval(case_id: str, body: ProposedSlot, principal: PrincipalDep):
    from .approvals import propose_move

    with write_transaction() as db:
        case = get_case(db, case_id, principal)
        if case["status"] != "OPEN":
            raise HTTPException(409, "Case is closed")
        proposal = propose_move(db, case, body.slot_id, principal, operating_now())
        if proposal is None:
            return {"code": "NO_SAFE_MOVE", "case_id": case_id}
        if principal.role == "driver":
            return {"proposal_id": proposal["proposal_id"], "status": proposal["status"],
                    "case_id": case_id, "expires_at": proposal["expires_at"]}
        return proposal


@router.get("/operations/approvals")
def list_approvals(principal: PrincipalDep, status: str | None = None):
    require_coordinator(principal, principal.facility_id)
    with write_transaction() as db:
        db.execute(
            "UPDATE approval_requests SET status='EXPIRED' WHERE facility_id=? "
            "AND status='PENDING' AND julianday(expires_at)<=julianday(?)",
            (principal.facility_id, now_iso()),
        )
        return [dict(row) for row in db.execute(
            "SELECT a.proposal_id,a.case_id,a.status,a.urgency,a.expires_at,a.created_at,"
            "(SELECT n.status FROM approval_notifications n WHERE n.proposal_id=a.proposal_id "
            "ORDER BY n.job_id LIMIT 1) AS notification_status "
            "FROM approval_requests a WHERE a.facility_id=? AND (? IS NULL OR a.status=?) "
            "ORDER BY (a.status<>'PENDING'), CASE a.urgency WHEN 'emergency' THEN 0 "
            "WHEN 'urgent' THEN 1 WHEN 'time_sensitive' THEN 2 ELSE 3 END,a.expires_at,a.proposal_id",
            (principal.facility_id, status, status),
        )]


@router.get("/operations/approvals/{proposal_id}")
def approval_detail(proposal_id: str, principal: PrincipalDep):
    from .approvals import load_proposal

    require_coordinator(principal, principal.facility_id)
    with connect() as db:
        proposal = load_proposal(db, proposal_id, principal)
        proposal["notifications"] = [dict(row) for row in db.execute(
            "SELECT channel,status,attempts,last_error FROM approval_notifications WHERE proposal_id=?",
            (proposal_id,),
        )]
        proposal["timeline"] = [dict(row) for row in db.execute(
            "SELECT actor_subject,action,details_json,created_at FROM operations_audit "
            "WHERE reference=? ORDER BY event_id", (proposal_id,),
        )]
        return proposal


@router.post("/operations/approvals/{proposal_id}/decision")
def decide_approval(proposal_id: str, body: ApprovalDecision, principal: PrincipalDep, request: Request):
    import sqlite3
    from .approvals import decide

    require_coordinator(principal, principal.facility_id)
    if not body.reason.strip():
        raise HTTPException(422, "Decision reason cannot be blank")
    try:
        with write_transaction() as db:
            return decide(db, proposal_id, principal, body.decision, body.reason.strip(),
                          body.request_id, request.state.trace_id, operating_now())
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "Booking conflict. No appointment was changed.") from exc

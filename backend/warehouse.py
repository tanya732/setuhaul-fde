"""Warehouse planner workflow: capacity requests, slot creation, and the dock day view.

The planner owns dock capacity (staff, equipment, local rules). A new slot exists,
and can be booked, only after a planner approves it.
"""
import json
from datetime import datetime, timedelta
from math import ceil
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import AwareDatetime, BaseModel, Field

from .auth import Principal, PrincipalDep, require_coordinator
from .cases import add_message, audit, get_case
from .clock import operating_now
from .db import connect, row_dict, write_transaction
from .driver_times import SlotPreference
from .scheduling import SchedulingSnapshot, aware, evaluate_slot, readable
from .scheduling_store import load_snapshot


router = APIRouter()
MAX_SLOT = timedelta(hours=4)


def require_planner(principal: Principal, facility_id: str) -> None:
    if principal.role != "warehouse_planner" or not facility_id or principal.facility_id != facility_id:
        raise HTTPException(403, "Warehouse planner access is limited to the assigned facility")


def _check_window(db, facility_id: str, dock_id: str, starts: datetime, ends: datetime) -> None:
    if ends <= starts or ends - starts > MAX_SLOT:
        raise HTTPException(422, "A slot must end after it starts and last at most four hours")
    if not db.execute("SELECT 1 FROM docks WHERE dock_id=? AND facility_id=?", (dock_id, facility_id)).fetchone():
        raise HTTPException(422, "Dock is outside the assigned facility")
    overlap = db.execute(
        "SELECT slot_id FROM appointment_slots WHERE dock_id=? "
        "AND julianday(slot_start_ts)<julianday(?) AND julianday(slot_end_ts)>julianday(?) LIMIT 1",
        (dock_id, ends.isoformat(), starts.isoformat()),
    ).fetchone()
    if overlap:
        raise HTTPException(409, f"That time overlaps slot {overlap['slot_id']} on the same dock")


def create_slot(db, facility_id: str, dock_id: str, starts: datetime, ends: datetime,
                actor: str, reason: str, now: str) -> str:
    _check_window(db, facility_id, dock_id, starts, ends)
    slot_id = "SLOT-ADD-" + uuid4().hex[:10].upper()
    db.execute("INSERT INTO appointment_slots VALUES (?,?,?,?,?,'OPEN',NULL,?)",
               (slot_id, facility_id, dock_id, starts.isoformat(), ends.isoformat(), now))
    audit(db, facility_id, actor, "SLOT_ADDED", slot_id,
          {"dock_id": dock_id, "starts_at": starts.isoformat(), "ends_at": ends.isoformat(), "reason": reason}, now)
    return slot_id


# A brand-new slot can't already be booked or held, and the planner's approval verifies the day.
NOT_APPLICABLE_TO_NEW_SLOT = {"SLOT_OCCUPIED", "SLOT_HELD", "SCHEDULE_UNVERIFIED"}


def would_fit(db, shipment_id: str, dock_id: str, starts: datetime, ends: datetime, now: datetime) -> list[str]:
    """Run the rule engine on a slot that doesn't exist yet."""
    snapshot = load_snapshot(db, shipment_id, now)
    dock = dict(db.execute("SELECT * FROM docks WHERE dock_id=?", (dock_id,)).fetchone())
    return _capacity_reasons(snapshot, dock, starts, ends)


def _capacity_reasons(snapshot, dock, starts: datetime, ends: datetime) -> list[str]:
    candidate = {"slot_id": "PROPOSED", "facility_id": dock["facility_id"], "dock_id": dock["dock_id"],
                 "dock_code": dock["dock_code"], "dock_type": dock["dock_type"],
                 "supports_refrigerated": dock["supports_refrigerated"],
                 "max_vehicle_weight_kg": dock["max_vehicle_weight_kg"], "dock_status": dock["dock_status"],
                 "slot_start_ts": starts.isoformat(), "slot_end_ts": ends.isoformat(), "slot_status": "OPEN",
                 "appointment_id": None, "shipment_id": None, "hold_id": None}
    return [code for code in evaluate_slot(snapshot, candidate).reason_codes
            if code not in NOT_APPLICABLE_TO_NEW_SLOT]


def capacity_window_reasons(db, snapshot: SchedulingSnapshot, dock, start: datetime, end: datetime) -> list[str]:
    reasons = _capacity_reasons(snapshot, dock, start, end)
    if reasons:
        return reasons
    try:
        _check_window(db, snapshot.facility["facility_id"], dock["dock_id"], start, end)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return ["WINDOW_OVERLAPS_SLOT"]
    return []


def first_capacity_window(db, snapshot: SchedulingSnapshot, *, preference: SlotPreference | None = None,
                          not_before: datetime | None = None):
    """Check a requested start or search up to 48 hours for capacity the planner could open."""
    if snapshot.arrival is None or snapshot.eta_confidence in {"LOW", "UNKNOWN"}:
        return None
    arrival = snapshot.arrival.astimezone(ZoneInfo(snapshot.facility["timezone"]))
    unload = snapshot.shipment["expected_unload_min"]
    if preference and preference.exact:
        starts = (preference.start,)
        duration = timedelta(minutes=unload)
    else:
        earliest = max(t for t in (arrival, preference.start if preference else None, not_before) if t is not None)
        # The planner's time controls offer 15-minute starts. Keep the default whole-hour search.
        step = 15 if preference or not_before else 60
        first = earliest.replace(minute=earliest.minute // step * step, second=0, microsecond=0)
        if first < earliest:
            first += timedelta(minutes=step)
        starts = (first + timedelta(minutes=offset) for offset in range(0, 48 * 60, step))
        duration = timedelta(minutes=unload if step == 15 else max(60, 60 * ceil(unload / 60)))
    if duration > MAX_SLOT:
        return None
    facility_id = snapshot.facility["facility_id"]
    docks = db.execute("SELECT * FROM docks WHERE facility_id=? ORDER BY dock_code, dock_id",
                       (facility_id,)).fetchall()
    for begin in starts:
        if preference and not preference.allows(begin):
            continue
        end = begin + duration
        for dock in docks:
            if not capacity_window_reasons(db, snapshot, dock, begin, end):
                return dock, begin, end
    return None


def _public(row: dict, tz: str) -> dict:
    start, end = aware(row["starts_at"]).astimezone(ZoneInfo(tz)), aware(row["ends_at"]).astimezone(ZoneInfo(tz))
    row["window"] = f"{start:%d %b, %H:%M}–{end:%H:%M} {start:%Z}"
    row["overdue"] = row["status"] == "PENDING" and aware(row["answer_by"]) <= operating_now()
    if row.get("suggested_start") and row.get("suggested_end"):
        s, e = aware(row["suggested_start"]).astimezone(ZoneInfo(tz)), aware(row["suggested_end"]).astimezone(ZoneInfo(tz))
        row["suggested_window"] = f"{s:%d %b, %H:%M}–{e:%H:%M} {s:%Z}"
        # An approved request that carries another time means the planner approved that time, not the one asked for.
        row["approved_other_time"] = row["status"] == "APPROVED"
        if row["approved_other_time"]:
            row["approved_window"] = row["suggested_window"]
    return row


def _timezone(db, facility_id: str) -> str:
    return db.execute("SELECT timezone FROM facilities WHERE facility_id=?", (facility_id,)).fetchone()["timezone"]


def latest_driver_capacity_request(db, case_id: str, tz: str,
                                   preference: SlotPreference | None = None) -> dict | None:
    row = row_dict(db.execute(
        "SELECT r.*,d.dock_code FROM capacity_requests r JOIN docks d USING(dock_id) "
        "WHERE r.case_id=? ORDER BY r.created_at DESC, r.rowid DESC LIMIT 1", (case_id,),
    ).fetchone())
    if row is None:
        return None
    request = _public(row, tz)
    start = request.get("suggested_start") if request.get("approved_other_time") else request["starts_at"]
    result = {"request_id": request["request_id"], "status": request["status"],
              "window": request.get("approved_window") or request["window"], "dock_code": request["dock_code"]}
    if preference and not preference.allows(aware(start)):
        result["matches_preference"] = False
    return result


# ---------------------------------------------------------------- coordinator side

class CapacityRequest(BaseModel):
    dock_id: str
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    note: str = Field(min_length=1, max_length=500)
    request_id: str = Field(min_length=8, max_length=128)


@router.post("/operations/cases/{case_id}/capacity-requests")
def request_capacity(case_id: str, body: CapacityRequest, principal: PrincipalDep):
    if not body.note.strip():
        raise HTTPException(422, "Say why the slot is needed")
    with write_transaction() as db:
        case = get_case(db, case_id, principal, coordinator_only=True)
        replay = row_dict(db.execute("SELECT * FROM capacity_requests WHERE request_key=?",
                                     (body.request_id,)).fetchone())
        if replay:
            if replay["case_id"] != case_id or replay["requested_by"] != principal.subject:
                raise HTTPException(409, "Capacity request ID already used")
            return {"code": "IDEMPOTENT_REPLAY", "request": replay}
        if case["status"] != "OPEN":
            raise HTTPException(409, "Case is closed")
        if case["owner_subject"] != principal.subject:
            raise HTTPException(409, "Claim the case first")
        return {"code": "PENDING", "request": queue_capacity_request(db, case, body, principal.subject, operating_now())}


def queue_capacity_request(db, case: dict, body: CapacityRequest, actor: str, now: datetime) -> dict:
    """Validate and queue a request inside the caller's authorized write transaction."""
    case_id = case["case_id"]
    if db.execute("SELECT 1 FROM capacity_requests WHERE case_id=? AND status='PENDING'", (case_id,)).fetchone():
        raise HTTPException(409, "This case already has a request waiting for the planner")
    _check_window(db, case["facility_id"], body.dock_id, body.starts_at, body.ends_at)
    reasons = would_fit(db, case["shipment_id"], body.dock_id, body.starts_at, body.ends_at, now)
    if reasons:
        raise HTTPException(422, {"code": "WOULD_NOT_FIT", "reasons": [readable(r) for r in reasons]})
    urgency = json.loads(case["evidence_json"]).get("urgency", "routine")
    answer_by = now + timedelta(minutes=15 if urgency in {"urgent", "emergency"} else 30)
    request_id = "CAP-" + uuid4().hex[:10].upper()
    db.execute(
        "INSERT INTO capacity_requests (request_id,case_id,shipment_id,facility_id,dock_id,starts_at,ends_at,"
        "note,urgency,status,requested_by,request_key,created_at,answer_by) "
        "VALUES (?,?,?,?,?,?,?,?,?,'PENDING',?,?,?,?)",
        (request_id, case_id, case["shipment_id"], case["facility_id"], body.dock_id, body.starts_at.isoformat(),
         body.ends_at.isoformat(), body.note.strip(), urgency, actor, body.request_id, now.isoformat(),
         answer_by.isoformat()),
    )
    audit(db, case["facility_id"], actor, "CAPACITY_REQUESTED", case_id,
          {"request_id": request_id, "dock_id": body.dock_id, "starts_at": body.starts_at.isoformat()},
          now.isoformat())
    if actor == "setuhaul":
        message = "I’ve asked the warehouse for an extra slot for you. No replacement has been confirmed."
    else:
        message = ("Operations has asked the warehouse for an extra slot for you. "
                   "Your current booking stays in place until a new one is confirmed.")
    add_message(db, case_id, "setuhaul", "system", f"capacity-{request_id}", message, now.isoformat())
    row = dict(db.execute("SELECT * FROM capacity_requests WHERE request_id=?", (request_id,)).fetchone())
    return _public(row, _timezone(db, case["facility_id"]))


@router.get("/operations/cases/{case_id}/capacity-requests")
def case_capacity_requests(case_id: str, principal: PrincipalDep):
    with connect() as db:
        case = get_case(db, case_id, principal, coordinator_only=True)
        tz = _timezone(db, case["facility_id"])
        return [_public(dict(row), tz) for row in db.execute(
            "SELECT r.*,d.dock_code FROM capacity_requests r JOIN docks d USING(dock_id) "
            "WHERE case_id=? ORDER BY created_at DESC", (case_id,))]


# ---------------------------------------------------------------- planner side

@router.get("/warehouse/capacity-requests")
def planner_requests(principal: PrincipalDep, status: str | None = None):
    require_planner(principal, principal.facility_id)
    with connect() as db:
        tz = _timezone(db, principal.facility_id)
        rows = db.execute(
            "SELECT r.request_id,r.shipment_id,r.dock_id,d.dock_code,d.dock_type,r.starts_at,r.ends_at,r.note,"
            "r.urgency,r.status,r.requested_by,r.created_at,r.answer_by,r.decided_by,r.decided_at,"
            "r.decision_reason,r.suggested_start,r.suggested_end,r.slot_id,"
            "s.required_dock_type,s.temperature_control_required,s.load_weight_kg,s.expected_unload_min "
            "FROM capacity_requests r JOIN docks d USING(dock_id) JOIN shipments s USING(shipment_id) "
            "WHERE r.facility_id=? AND (? IS NULL OR r.status=?) "
            "ORDER BY (r.status<>'PENDING'), r.answer_by, r.created_at", (principal.facility_id, status, status),
        ).fetchall()
        # Planners deal in capacity, so no driver identity or conversation is returned.
        return [_public(dict(row), tz) for row in rows]


class PlannerDecision(BaseModel):
    # "approve_other_time" approves the time in suggested_start/suggested_end instead of the one asked for.
    decision: Literal["approve", "approve_other_time", "reject"]
    reason: str = Field(min_length=1, max_length=1000)
    suggested_start: AwareDatetime | None = None
    suggested_end: AwareDatetime | None = None


@router.post("/warehouse/capacity-requests/{request_id}/decision")
def decide_capacity(request_id: str, body: PlannerDecision, principal: PrincipalDep):
    if not body.reason.strip():
        raise HTTPException(422, "Enter a reason")
    if bool(body.suggested_start) != bool(body.suggested_end):
        raise HTTPException(422, "Give both the start and end of the suggested time")
    if body.decision == "approve_other_time" and not body.suggested_start:
        raise HTTPException(422, "Give the start and end of the time you are approving")
    if body.decision == "approve":
        body.suggested_start = body.suggested_end = None
    with write_transaction() as db:
        request = row_dict(db.execute("SELECT * FROM capacity_requests WHERE request_id=?", (request_id,)).fetchone())
        if not request:
            raise HTTPException(404, "Request not found")
        require_planner(principal, request["facility_id"])
        if request["status"] != "PENDING":
            if request["decided_by"] == principal.subject and request["decision_reason"] == body.reason.strip():
                return {"code": "IDEMPOTENT_REPLAY", "status": request["status"], "slot_id": request["slot_id"]}
            raise HTTPException(409, "This request has already been answered")
        decided_at = operating_now()
        now = decided_at.isoformat()
        tz = _timezone(db, request["facility_id"])
        case = db.execute("SELECT status FROM operations_cases WHERE case_id=?", (request["case_id"],)).fetchone()
        slot_id = None
        if body.decision in {"approve", "approve_other_time"}:
            if case["status"] != "OPEN":
                raise HTTPException(409, "The case was closed; no slot is needed any more")
            other = body.decision == "approve_other_time"
            starts, ends = ((body.suggested_start, body.suggested_end) if other
                            else (aware(request["starts_at"]), aware(request["ends_at"])))
            reasons = would_fit(db, request["shipment_id"], request["dock_id"], starts, ends, decided_at)
            if reasons:
                raise HTTPException(422, {"code": "WOULD_NOT_FIT", "reasons": [readable(r) for r in reasons]})
            slot_id = create_slot(db, request["facility_id"], request["dock_id"], starts, ends, principal.subject,
                                  f"Approved request {request_id}"
                                  + (" at a different time" if other else "") + f": {body.reason.strip()}", now)
            status = "APPROVED"
        else:
            if body.suggested_start and body.suggested_end and body.suggested_end <= body.suggested_start:
                raise HTTPException(422, "The suggested time must end after it starts")
            status = "REJECTED"
        db.execute(
            "UPDATE capacity_requests SET status=?,decided_by=?,decided_at=?,decision_reason=?,"
            "suggested_start=?,suggested_end=?,slot_id=? WHERE request_id=?",
            (status, principal.subject, now, body.reason.strip(),
             body.suggested_start.isoformat() if body.suggested_start else None,
             body.suggested_end.isoformat() if body.suggested_end else None, slot_id, request_id),
        )
        audit(db, request["facility_id"], principal.subject, "CAPACITY_" + status, request["case_id"],
              {"request_id": request_id, "reason": body.reason.strip(), "slot_id": slot_id,
               "approved_other_time": body.decision == "approve_other_time"}, now)
        row = dict(db.execute("SELECT * FROM capacity_requests WHERE request_id=?", (request_id,)).fetchone())
        return {"code": status, "slot_id": slot_id, "request": _public(row, tz)}


class PlannerSlot(BaseModel):
    dock_id: str
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    reason: str = Field(min_length=1, max_length=500)


@router.post("/operations/facilities/{facility_id}/slots")
def add_slot(facility_id: str, body: PlannerSlot, principal: PrincipalDep):
    """Only planners create capacity directly. Coordinators send a capacity request instead."""
    if principal.role == "operations":
        raise HTTPException(403, "Coordinators request capacity from the warehouse planner")
    require_planner(principal, facility_id)
    if not body.reason.strip():
        raise HTTPException(422, "Give a reason for the new slot")
    with write_transaction() as db:
        slot_id = create_slot(db, facility_id, body.dock_id, body.starts_at, body.ends_at,
                              principal.subject, body.reason.strip(), operating_now().isoformat())
        return {"code": "OK", "slot_id": slot_id}


@router.post("/warehouse/facilities/{facility_id}/days/{local_date}/publish")
def publish_day(facility_id: str, local_date: str, principal: PrincipalDep):
    """Open a whole day of standard slots in one approval: each dock gets its usual hourly windows."""
    require_planner(principal, facility_id)
    try:
        day = datetime.fromisoformat(local_date).date()
    except ValueError as exc:
        raise HTTPException(422, "Use a date like 2026-08-05") from exc
    with write_transaction() as db:
        facility = dict(db.execute("SELECT * FROM facilities WHERE facility_id=?", (facility_id,)).fetchone())
        tz = ZoneInfo(facility["timezone"])
        now = operating_now().isoformat()
        created, skipped = 0, 0
        for dock in db.execute("SELECT dock_id FROM docks WHERE facility_id=? AND dock_status='ACTIVE'",
                               (facility_id,)).fetchall():
            # Reuse the dock's existing pattern of start times; otherwise every hour the facility is open.
            starts = sorted({aware(row["slot_start_ts"]).astimezone(tz).strftime("%H:%M") for row in db.execute(
                "SELECT slot_start_ts FROM appointment_slots WHERE dock_id=?", (dock["dock_id"],))})
            if not starts:
                open_hour, close_hour = int(facility["open_time"][:2]), int(facility["close_time"][:2])
                starts = [f"{hour:02d}:00" for hour in range(open_hour, close_hour)]
            for start in starts:
                begin = datetime.combine(day, datetime.strptime(start, "%H:%M").time(), tz)
                try:
                    create_slot(db, facility_id, dock["dock_id"], begin, begin + timedelta(hours=1),
                                principal.subject, f"Published day {day.isoformat()}", now)
                    created += 1
                except HTTPException:
                    skipped += 1
        audit(db, facility_id, principal.subject, "DAY_PUBLISHED", day.isoformat(),
              {"created": created, "skipped": skipped}, now)
        return {"code": "OK", "date": day.isoformat(), "created": created, "skipped": skipped}


@router.get("/warehouse/facilities/{facility_id}/board")
def facility_board(facility_id: str, principal: PrincipalDep):
    """Every slot at the facility and its state; no load-specific fit."""
    if principal.role == "operations":
        require_coordinator(principal, facility_id)
    else:
        require_planner(principal, facility_id)
    now = operating_now().isoformat()
    with connect() as db:
        tz = _timezone(db, facility_id)
        docks = [dict(row, compatible=True) for row in db.execute(
            "SELECT dock_id,dock_code,dock_type,supports_refrigerated,max_vehicle_weight_kg,dock_status "
            "FROM docks WHERE facility_id=? ORDER BY dock_code", (facility_id,))]
        outages = [dict(row) for row in db.execute(
            "SELECT dock_id,starts_at,COALESCE(cleared_at,ends_at) AS ends_at,scope FROM receiving_closures "
            "WHERE facility_id=? UNION ALL SELECT e.dock_id,e.event_start_ts,e.event_end_ts,'dock' "
            "FROM dock_status_events e JOIN docks d USING(dock_id) WHERE d.facility_id=? AND e.event_type<>'REOPENED'",
            (facility_id, facility_id))]
        rows = db.execute(
            "SELECT v.*,sl.dock_id,d.dock_status,h.hold_id FROM v_slot_availability v "
            "JOIN appointment_slots sl USING(slot_id) JOIN docks d ON d.dock_id=sl.dock_id "
            "LEFT JOIN slot_holds h ON h.slot_id=sl.slot_id AND h.status='ACTIVE' "
            "AND julianday(h.expires_at)>julianday(?) WHERE v.facility_id=? ORDER BY v.slot_start_ts,v.dock_code",
            (now, facility_id)).fetchall()

    def blocked(row):
        start, end = aware(row["slot_start_ts"]), aware(row["slot_end_ts"])
        return any((o["scope"] != "dock" or o["dock_id"] == row["dock_id"]) and aware(o["starts_at"]) < end
                   and (o["ends_at"] is None or aware(o["ends_at"]) > start) for o in outages)

    slots = []
    for row in rows:
        start, end = aware(row["slot_start_ts"]).astimezone(ZoneInfo(tz)), aware(row["slot_end_ts"]).astimezone(ZoneInfo(tz))
        if row["appointment_id"]:
            state = "booked"
        elif row["hold_id"]:
            state = "held"
        elif row["availability_status"] != "AVAILABLE" or row["dock_status"] != "ACTIVE" or blocked(row):
            state = "blocked"
        else:
            state = "free"
        slots.append({"slot_id": row["slot_id"], "dock_id": row["dock_id"], "dock_code": row["dock_code"],
                      "local_date": start.date().isoformat(), "local_start": f"{start:%H:%M}",
                      "window": f"{start:%d %b, %H:%M}–{end:%H:%M} {start:%Z}", "state": state, "fits": False,
                      "reasons": [], "is_current_booking": False, "booked_shipment": row["shipment_id"]})
    return {"docks": docks, "slots": slots}


@router.get("/operations/facilities/{facility_id}/closures")
def list_closures(facility_id: str, principal: PrincipalDep):
    if principal.role not in {"operations", "warehouse_planner"} or principal.facility_id != facility_id:
        raise HTTPException(403, "Facility assignment required")
    with connect() as db:
        return [dict(row) for row in db.execute(
            "SELECT closure_id,scope,dock_id,starts_at,ends_at,cleared_at,reported_by,reason "
            "FROM receiving_closures WHERE facility_id=? ORDER BY cleared_at IS NOT NULL, starts_at DESC",
            (facility_id,))]

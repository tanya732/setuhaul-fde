"""Suggest a plan, and apply a coordinator-approved plan as one all-or-nothing change."""
import sqlite3
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .auth import PrincipalDep, require_coordinator
from .cases import add_message, audit, get_case, get_or_create_case, open_case_for, resolve_case
from .config import settings
from .db import connect, write_transaction
from .plan_engine import as_dict, load_truck, options_for, plan_facility, validate_plan, window


router = APIRouter()


def _now() -> datetime:
    return datetime.now(timezone.utc)


@router.get("/operations/cases/{case_id}/plan")
def suggest_for_case(case_id: str, principal: PrincipalDep):
    with connect() as db:
        db.execute("BEGIN")
        case = get_case(db, case_id, principal, coordinator_only=True)
        now = _now()
        truck = load_truck(db, case["shipment_id"], now)
        options, notes = options_for(db, truck, now)
        return {"shipment_id": case["shipment_id"], "options": [as_dict(o) for o in options], "notes": notes,
                "evaluated_at": now.isoformat()}


@router.get("/operations/facilities/{facility_id}/plan")
def suggest_for_facility(facility_id: str, principal: PrincipalDep):
    """One plan for every open case at the facility, highest priority first."""
    require_coordinator(principal, facility_id)
    with connect() as db:
        db.execute("BEGIN")
        targets = [row["shipment_id"] for row in db.execute(
            "SELECT shipment_id FROM operations_cases WHERE facility_id=? AND status='OPEN' ORDER BY created_at",
            (facility_id,))]
        plan = plan_facility(db, targets, _now())
        plan["evaluated_at"] = _now().isoformat()
        return plan


class PlanMove(BaseModel):
    shipment_id: str
    appointment_id: str | None = None
    to_slot_id: str
    role: str = "requested"


class ApplyPlan(BaseModel):
    moves: list[PlanMove] = Field(min_length=1, max_length=24)
    reason: str = Field(min_length=1, max_length=1000)
    request_id: str = Field(min_length=8, max_length=128)


def driver_note(shipment_id: str, old: str, new: str, dock: str) -> str:
    """Plain words for a driver whose booking was moved. The facts come from the database, never the model."""
    base = (f"Your appointment for {shipment_id} has moved from {old} to {new} "
            f"at dock {dock}, to make room for a higher-priority delivery.")
    if settings().agent_mode != "llm":
        return base
    try:
        from .agent import model

        reply = model().invoke(
            "Rewrite this message to a truck driver in one or two short, friendly sentences. "
            "Keep every time, date, dock and shipment ID exactly as written. Add no new facts.\n\n" + base)
        text = str(reply.content).strip()
        return text if new in text and shipment_id in text else base
    except Exception:
        return base


@router.post("/operations/plans/apply")
def apply_plan(body: ApplyPlan, principal: PrincipalDep):
    if not body.reason.strip():
        raise HTTPException(422, "Enter a reason for the plan")
    reference = f"PLAN-{body.request_id}"
    moves = [move.model_dump() for move in body.moves]
    try:
        with write_transaction() as db:
            replay = db.execute("SELECT appointment_id,shipment_id,slot_id FROM appointments "
                                "WHERE warehouse_confirmation_ref=?", (reference,)).fetchall()
            if replay:
                return {"code": "IDEMPOTENT_REPLAY", "appointments": [dict(row) for row in replay]}
            now = _now()
            checked, problems = validate_plan(db, moves, now)
            for truck, _ in checked:
                require_coordinator(principal, truck.snapshot.shipment["destination_facility_id"])
            if problems:
                raise HTTPException(409, {"code": "PLAN_STALE", "reasons": problems})
            now_text = now.isoformat()
            # Cancel every moving booking first, so a slot can pass from one load to another.
            for truck, _ in checked:
                if truck.appointment:
                    db.execute("UPDATE appointments SET is_current=0,appointment_status='CANCELLED',cancelled_at=?,"
                               "cancellation_reason='RESCHEDULED',updated_at=? WHERE appointment_id=?",
                               (now_text, now_text, truck.appointment["appointment_id"]))
            created = []
            for (truck, slot), move in zip(checked, body.moves):
                appointment_id = "APT-" + uuid4().hex[:12].upper()
                db.execute("INSERT INTO appointments VALUES (?,?,?,'CONFIRMED','SCHEDULING_TOOL',1,?,?,NULL,NULL,?,?,?)",
                           (appointment_id, truck.shipment_id, slot["slot_id"], now_text, now_text,
                            truck.appointment["appointment_id"] if truck.appointment else None, reference, now_text))
                db.execute("UPDATE slot_holds SET status='RELEASED',updated_at=? WHERE shipment_id=? AND status='ACTIVE'",
                           (now_text, truck.shipment_id))
                case = open_case_for(db, truck.shipment_id) or get_or_create_case(
                    db, truck.shipment_id, principal, truck.snapshot, ["RESCHEDULED_BY_PLAN"])
                db.execute("UPDATE approval_requests SET status='STALE' WHERE case_id=? AND status='PENDING'",
                           (case["case_id"],))
                new = window(slot, truck.tz)
                confirmed = f"Confirmed: {new} · Dock {slot['dock_code']}."
                old = window(truck.current_slot, truck.tz) if truck.current_slot else "no booking"
                text = (driver_note(truck.shipment_id, old, new, slot["dock_code"]) + " " + confirmed) \
                    if move.role == "displaced" else \
                    confirmed + (" Your earlier booking is cancelled." if truck.appointment else "")
                add_message(db, case["case_id"], "setuhaul", "system", f"plan-{appointment_id}", text, now_text)
                audit(db, case["facility_id"], principal.subject, "PLAN_APPLIED", case["case_id"],
                      {"request_id": body.request_id, "reason": body.reason.strip(), "slot_id": slot["slot_id"],
                       "role": move.role}, now_text)
                resolve_case(db, truck.shipment_id, principal.subject, "This case is resolved.", now_text)
                created.append({"shipment_id": truck.shipment_id, "appointment_id": appointment_id,
                                "slot_id": slot["slot_id"]})
            return {"code": "APPLIED", "appointments": created}
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, {"code": "PLAN_STALE",
                                  "reasons": ["another booking took one of these slots first"]}) from exc

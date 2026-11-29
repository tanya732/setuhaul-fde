"""Driver chat can request the first eligible slot from the warehouse."""
import re
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from .auth import Principal, authorize_shipment
from .cases import add_message, open_case_for
from .coordinator_tools import EtaUpdate, save_eta
from .clock import operating_now
from .db import write_transaction
from .scheduling import SCHEDULABLE_STATUSES, SchedulingSnapshot, aware, rank_slots
from .scheduling_store import REPLACEABLE_STATUSES, current_appointment, load_snapshot
from .tools import slot_search_result
from .warehouse import CapacityRequest, first_capacity_window, latest_driver_capacity_request, queue_capacity_request


ARRIVAL_QUESTION = ("What’s the earliest you can realistically arrive? "
                    "Reply with a time like “Earliest arrival 7:15 pm” or “Earliest arrival 19:15”.")
TOMORROW = re.compile(r"\b(?:tomorrow|(?:the )?next day)\b", re.IGNORECASE)
ARRIVAL_STATEMENT = re.compile(
    r"(?:^|[.!;]\s*)(?:earliest(?: arrival| i can (?:reach|arrive))?|"
    r"(?:i (?:can|will)|i['’]ll) (?:reach|arrive)|(?:my )?(?:new )?eta)"
    r"(?: (?:is|at))?(?: (?:around|about))?:?\s+"
    r"(?:(?P<day>\d{4}-\d{2}-\d{2})[ T])?(?P<hour>[01]?\d|2[0-3])"
    r"(?::(?P<minute>[0-5]\d))?(?:\s*(?P<meridiem>am|pm))?"
    r"(?: (?P<zone>IST))?(?:\s*[.!?])?$",
    re.IGNORECASE,
)


def declared_arrival(message: str, snapshot: SchedulingSnapshot) -> datetime | None:
    """Accept an explicit arrival statement, with the destination's clock as context."""
    match = ARRIVAL_STATEMENT.search(message)
    if not match or snapshot.arrival is None:
        return None
    base = snapshot.arrival.astimezone(ZoneInfo(snapshot.facility["timezone"]))
    hour = int(match["hour"])
    minute = int(match["minute"] or 0)
    meridiem = match["meridiem"]
    if meridiem:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridiem.lower() == "pm" else 0)
    elif match["minute"] is None:
        return None
    eta = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if match["day"]:
        try:
            day = datetime.fromisoformat(match["day"]).date()
        except ValueError:
            return None
        eta = eta.replace(year=day.year, month=day.month, day=day.day)
    elif eta < base:
        eta += timedelta(days=1)
    if match["zone"] and eta.tzname() != "IST":
        return None
    return eta if -timedelta(hours=2) <= eta - base <= timedelta(hours=72) else None


def search_driver_slots(shipment_id: str, principal: Principal, message: str,
                        request_id: str, earliest_ts: str | None = None) -> dict:
    with write_transaction() as db:
        now = operating_now()
        snapshot = load_snapshot(db, shipment_id, now)
        if snapshot is None:
            return {"code": "NOT_FOUND", "message": "Shipment not found"}
        shipment = snapshot.shipment
        authorize_shipment(principal, shipment["driver_id"], shipment["destination_facility_id"])
        # The supplied schedule is a dated snapshot. Interpret relative dates in the shipment's
        # operating calendar, even when the case activity itself uses the wall clock.
        local_date = None
        if TOMORROW.search(message):
            tz = ZoneInfo(snapshot.facility["timezone"])
            schedule_day = aware(shipment["original_eta_ts"]).astimezone(tz).date()
            local_date = schedule_day + timedelta(days=1)
        result = slot_search_result(snapshot, earliest_ts, local_date=local_date)
        if shipment["current_status"] not in SCHEDULABLE_STATUSES:
            return result
        case = open_case_for(db, shipment_id)
        if not case:
            if result["code"] == "NO_FEASIBLE_SLOT" and not shipment["gate_in_ts"]:
                result["needs_arrival"] = True
            return result
        case_id = case["case_id"]
        previous_request = latest_driver_capacity_request(db, case_id, snapshot.facility["timezone"])
        if previous_request:
            result["capacity_request"] = previous_request
            return result
        booking = current_appointment(db, shipment_id)
        if booking and (booking["locked"] or booking["appointment_status"] not in REPLACEABLE_STATUSES):
            return result

        eta = None if shipment["gate_in_ts"] else declared_arrival(message, snapshot)
        eta_on_case = snapshot.eta_confidence in {"HIGH", "MEDIUM"} and db.execute(
            "SELECT 1 FROM operations_audit WHERE action='ETA_UPDATED' AND reference=? "
            "AND created_at>=? LIMIT 1", (shipment_id, case["created_at"]),
        ).fetchone() is not None
        if eta is not None and (eta != snapshot.arrival or not eta_on_case):
            # Preserve the input alongside the ETA before a retried chat can change state again.
            prior = db.execute(
                "SELECT 1 FROM case_messages WHERE case_id=? AND author_subject=? AND request_id=?",
                (case_id, principal.subject, f"chat:{request_id}"),
            ).fetchone()
            add_message(db, case_id, principal.subject, "driver", f"chat:{request_id}", message, now.isoformat())
            if prior:
                return result
            saved = save_eta(db, snapshot, EtaUpdate(eta=eta, source="driver", confidence="MEDIUM",
                                                      note=message[:500]), "setuhaul")
            snapshot = load_snapshot(db, shipment_id, operating_now())
            result = slot_search_result(snapshot, earliest_ts, local_date=local_date)
            result["eta_saved"] = saved

        if result["code"] != "NO_FEASIBLE_SLOT":
            return result
        if not (eta or eta_on_case or shipment["gate_in_ts"]):
            result["needs_arrival"] = True
            return result
        if case["owner_subject"]:
            if local_date:
                result["coordinator_owns_case"] = True
            return result
        if (earliest_ts or local_date) and rank_slots(snapshot):
            return result
        candidate = first_capacity_window(db, snapshot)
        if candidate:
            dock, begin, end = candidate
            if local_date and begin.date() != local_date:
                return result
            request = queue_capacity_request(db, case, CapacityRequest(
                dock_id=dock["dock_id"], starts_at=begin, ends_at=end, request_id=uuid4().hex,
                note=f"Extra receiving capacity for {shipment_id} ({shipment['product_category']}).",
            ), "setuhaul", snapshot.now)
            result["capacity_request"] = {key: request[key] for key in ("request_id", "status", "window")}
            result["capacity_request"]["dock_code"] = dock["dock_code"]
        return result

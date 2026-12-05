"""Driver chat can request the first eligible slot from the warehouse."""
from itertools import chain
from uuid import uuid4
from zoneinfo import ZoneInfo

from .auth import Principal, authorize_shipment
from .cases import add_message, open_case_for
from .coordinator_tools import EtaUpdate, save_eta
from .clock import operating_now
from .db import write_transaction
from .driver_times import ARRIVAL_CLOCK, CLAUSES, declared_arrival, latest_slot_preference
from .language import normalise
from .scheduling import SCHEDULABLE_STATUSES, aware, rank_slots
from .scheduling_store import REPLACEABLE_STATUSES, current_appointment, load_snapshot
from .tools import slot_search_result
from .warehouse import CapacityRequest, first_capacity_window, latest_driver_capacity_request, queue_capacity_request


def unclear_am_pm(message: str) -> bool:
    """A conversational arrival with a 1-11 o'clock reading and no am/pm, such as "I will reach 10:15".

    The structured reply to our own question ("Earliest arrival 7:15 pm" / "19:15") is trusted as written."""
    for clause in CLAUSES.split(normalise(message)):
        match = ARRIVAL_CLOCK.search(clause)
        if match and not match["meridiem"] and not clause.strip().lower().startswith("earliest"):
            digits = match["hour"]
            if 1 <= int(digits) <= 11 and not digits.startswith("0") and ":" not in (match["date"] or ""):
                return True
    return False


ARRIVAL_QUESTION = ("What’s the earliest you can realistically arrive? "
                    "Reply with a time like “Earliest arrival 7:15 pm” or “Earliest arrival 19:15”.")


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
        tz = ZoneInfo(snapshot.facility["timezone"])
        case = open_case_for(db, shipment_id)
        history = db.execute(
            "SELECT message FROM case_messages WHERE case_id=? AND author_type='driver' ORDER BY sequence DESC",
            (case["case_id"],),
        ) if case else ()
        arrival = snapshot.arrival.astimezone(tz) if snapshot.arrival is not None else None
        reference = aware(shipment["original_eta_ts"]).astimezone(tz)
        preference = latest_slot_preference(chain((message,), (row["message"] for row in history)), reference, arrival)
        local_date = preference.start.date() if preference and preference.same_day and not preference.exact else None
        earliest = None if preference else earliest_ts
        result = slot_search_result(snapshot, earliest, local_date=local_date, preference=preference)
        if shipment["current_status"] not in SCHEDULABLE_STATUSES:
            return result
        if not case:
            if result["code"] == "NO_FEASIBLE_SLOT" and not shipment["gate_in_ts"]:
                result["needs_arrival"] = True
            return result
        case_id = case["case_id"]
        booking = current_appointment(db, shipment_id)
        if booking and (booking["locked"] or booking["appointment_status"] not in REPLACEABLE_STATUSES):
            return result

        eta = declared_arrival(normalise(message), arrival) if arrival and not shipment["gate_in_ts"] else None
        if eta is not None and unclear_am_pm(message):
            eta = None      # "I will reach 10:15" could be morning or evening: the coordinator's copilot asks the driver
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
            result = slot_search_result(snapshot, earliest, local_date=local_date, preference=preference)
            result["eta_saved"] = saved

        previous_request = latest_driver_capacity_request(db, case_id, tz.key, preference)
        if previous_request:
            result["capacity_request"] = previous_request
            return result
        if result["code"] != "NO_FEASIBLE_SLOT":
            return result
        if not (eta or eta_on_case or shipment["gate_in_ts"]):
            result["needs_arrival"] = True
            return result
        if case["owner_subject"]:
            if preference:
                result["coordinator_owns_case"] = True
            return result
        if (earliest or (preference and not preference.exact)) and rank_slots(snapshot):
            return result
        candidate = first_capacity_window(db, snapshot, preference=preference,
                                          not_before=aware(earliest) if earliest else None)
        if candidate:
            dock, begin, end = candidate
            eta_on_file = snapshot.arrival.astimezone(tz)
            note = (f"Extra receiving capacity for {shipment_id} ({shipment['product_category']}). "
                    f"ETA on file {eta_on_file:%d %b, %H:%M %Z}.")
            if preference:
                note += f" Driver requested {preference.label}."
            request = queue_capacity_request(db, case, CapacityRequest(
                dock_id=dock["dock_id"], starts_at=begin, ends_at=end, request_id=uuid4().hex,
                note=note,
            ), "setuhaul", snapshot.now)
            result["capacity_request"] = {key: request[key] for key in ("request_id", "status", "window")}
            result["capacity_request"]["dock_code"] = dock["dock_code"]
        return result

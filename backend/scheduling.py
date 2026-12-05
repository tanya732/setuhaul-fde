"""Deterministic decisions over an operational snapshot."""
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo


URGENCIES = ("routine", "time_sensitive", "urgent", "emergency")
SCHEDULABLE_STATUSES = frozenset({"PLANNED", "ASSIGNED", "IN_TRANSIT", "AT_GATE", "WAITING"})

# Plain-language reasons shown to drivers and coordinators.
REASON_TEXT = {
    "ARRIVAL_UNVERIFIED": "the arrival time isn't confirmed yet",
    "BEFORE_ARRIVAL": "it starts before the truck can arrive",
    "INCOMPATIBLE_DOCK": "the dock type doesn't suit this load",
    "REFRIGERATION_REQUIRED": "the load needs a refrigerated dock",
    "WEIGHT_EXCEEDS_DOCK_LIMIT": "the load is too heavy for this dock",
    "HEAVY_DOCK_REQUIRED": "the load needs a heavy dock",
    "SLOT_OCCUPIED": "it's already booked",
    "SLOT_HELD": "another driver is holding it",
    "NO_MATCHING_WINDOW": "no published window starts at the requested time",
    "WINDOW_OVERLAPS_SLOT": "it overlaps an existing receiving window",
    "DOCK_UNAVAILABLE": "the slot or dock is blocked",
    "DOCK_CLOSED": "the dock is closed or under maintenance",
    "GATE_CLOSED": "the gate is closed",
    "FACILITY_CLOSED": "the facility is closed",
    "FACILITY_UNAVAILABLE": "the facility isn't receiving",
    "OUTSIDE_OPERATING_HOURS": "it's outside receiving hours",
    "AFTER_LAST_START": "it starts after the last allowed start time",
    "UNLOAD_EXCEEDS_SLOT": "unloading takes longer than the window",
    "MISSES_UNLOAD_DEADLINE": "unloading would finish after the load's deadline",
    "DEADLINE_UNVERIFIED": "the load's unload deadline isn't verified",
    "SCHEDULE_UNVERIFIED": "the warehouse hasn't confirmed that day's schedule",
    "HANDLING_REQUIRES_REVIEW": "special handling needs a person to check",
    "SHIPMENT_NOT_SCHEDULABLE": "the shipment can't be scheduled in its current state",
    "SLOT_UNAVAILABLE": "the slot no longer exists",
    "APPOINTMENT_PROTECTED": "the current booking is in progress or locked and can't be moved",
}
# Reasons that rule out a whole dock for this load, whatever the time.
DOCK_FIT_REASONS = frozenset({"INCOMPATIBLE_DOCK", "REFRIGERATION_REQUIRED",
                              "WEIGHT_EXCEEDS_DOCK_LIMIT", "HEAVY_DOCK_REQUIRED"})


def readable(code: str) -> str:
    return REASON_TEXT.get(code, code.lower().replace("_", " "))


def aware(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("Timestamp must include a timezone offset")
    return result


@dataclass(frozen=True)
class SchedulingSnapshot:
    shipment: dict
    facility: dict
    arrival: datetime | None
    now: datetime
    policy: dict = field(default_factory=dict)
    slots: tuple[dict, ...] = ()
    closures: tuple[dict, ...] = ()
    rules: tuple[dict, ...] = ()
    published_dates: frozenset[str] = frozenset()
    eta_confidence: str = "HIGH"
    coverage_required: bool = False


@dataclass(frozen=True)
class SlotDecision:
    reason_codes: tuple[str, ...]

    @property
    def eligible(self) -> bool:
        return not self.reason_codes


def rules_on(snapshot: SchedulingSnapshot, local_day: str) -> dict[str, str]:
    return {rule["rule_type"]: rule["rule_value"] for rule in snapshot.rules
            if (not rule["effective_from"] or rule["effective_from"][:10] <= local_day)
            and (not rule["effective_to"] or rule["effective_to"][:10] >= local_day)}


def evaluate_slot(snapshot: SchedulingSnapshot, slot: dict, *,
                  allow_occupied_by: str | None = None,
                  allow_hold_id: str | None = None) -> SlotDecision:
    shipment, facility, policy = snapshot.shipment, snapshot.facility, snapshot.policy
    start, end = aware(slot["slot_start_ts"]), aware(slot["slot_end_ts"])
    finish = start + timedelta(minutes=shipment["expected_unload_min"])
    local = start.astimezone(ZoneInfo(facility["timezone"]))
    local_day = local.date().isoformat()
    rules = rules_on(snapshot, local_day)
    dock_type = shipment["required_dock_type"]
    handling = set(policy.get("handling", ()))
    chilled = shipment["temperature_control_required"] or "temperature_controlled" in handling
    critical = policy.get("urgency") in {"urgent", "emergency"} or "perishable" in policy.get("tags", ())
    deadline = policy.get("latest_unload_by")
    reasons = []

    if shipment["current_status"] not in SCHEDULABLE_STATUSES:
        reasons.append("SHIPMENT_NOT_SCHEDULABLE")
    if slot["facility_id"] != shipment["destination_facility_id"] or not facility["active_flag"]:
        reasons.append("FACILITY_UNAVAILABLE")
    if snapshot.coverage_required and local_day not in snapshot.published_dates:
        reasons.append("SCHEDULE_UNVERIFIED")
    if slot["slot_status"] != "OPEN" or slot["dock_status"] != "ACTIVE":
        reasons.append("DOCK_UNAVAILABLE")
    if slot.get("appointment_id") and slot["appointment_id"] != allow_occupied_by:
        reasons.append("SLOT_OCCUPIED")
    if slot.get("hold_id") and slot["hold_id"] != allow_hold_id:
        reasons.append("SLOT_HELD")
    if snapshot.arrival is None or snapshot.eta_confidence in {"LOW", "UNKNOWN"}:
        reasons.append("ARRIVAL_UNVERIFIED")
    elif start < snapshot.arrival:
        reasons.append("BEFORE_ARRIVAL")
    if finish > end:
        reasons.append("UNLOAD_EXCEEDS_SLOT")
    if critical and not deadline:
        reasons.append("DEADLINE_UNVERIFIED")
    if deadline and finish > aware(deadline):
        reasons.append("MISSES_UNLOAD_DEADLINE")
    if dock_type != "ANY" and dock_type != slot["dock_type"]:
        reasons.append("INCOMPATIBLE_DOCK")
    if chilled and (not slot["supports_refrigerated"] or
                    (rules.get("REEFER_DOCK_REQUIRED", "").upper() == "TRUE"
                     and slot["dock_type"] != "REEFER")):
        reasons.append("REFRIGERATION_REQUIRED")
    if shipment["load_weight_kg"] > slot["max_vehicle_weight_kg"]:
        reasons.append("WEIGHT_EXCEEDS_DOCK_LIMIT")
    if ("HEAVY_DOCK_REQUIRED_KG" in rules
            and shipment["load_weight_kg"] > int(rules["HEAVY_DOCK_REQUIRED_KG"])
            and slot["dock_type"] != "HEAVY"):
        reasons.append("HEAVY_DOCK_REQUIRED")
    if handling - {"temperature_controlled"}:
        reasons.append("HANDLING_REQUIRES_REVIEW")
    opened = datetime.combine(local.date(), time.fromisoformat(facility["open_time"]), local.tzinfo)
    closed = datetime.combine(local.date(), time.fromisoformat(facility["close_time"]), local.tzinfo)
    if closed <= opened:
        if local < opened:
            opened -= timedelta(days=1)
        else:
            closed += timedelta(days=1)
    if local < opened or finish > closed:
        reasons.append("OUTSIDE_OPERATING_HOURS")
    if "LAST_NEW_START_TIME" in rules and local.time() > time.fromisoformat(rules["LAST_NEW_START_TIME"]):
        reasons.append("AFTER_LAST_START")
    for closure in snapshot.closures:
        scope = closure["scope"]
        if scope == "dock" and closure["dock_id"] != slot["dock_id"]:
            continue
        closure_start = aware(closure["starts_at"])
        boundaries = [aware(closure[key]) for key in ("ends_at", "cleared_at") if closure.get(key)]
        closure_end = min(boundaries) if boundaries else None
        service_start = start
        if scope == "gate" and not shipment.get("gate_in_ts") and snapshot.arrival:
            service_start = min(start, snapshot.arrival)
        elif scope == "gate" and shipment.get("gate_in_ts"):
            continue
        if closure_start < finish and (closure_end is None or closure_end > service_start):
            reasons.append(f"{scope.upper()}_CLOSED")
    return SlotDecision(tuple(dict.fromkeys(reasons)))


def rank_slots(snapshot: SchedulingSnapshot) -> list[dict]:
    # All slots for this shipment have the same unload duration.
    return sorted((slot for slot in snapshot.slots if evaluate_slot(snapshot, slot).eligible),
                  key=lambda slot: (aware(slot["slot_start_ts"]), slot["slot_id"]))

"""Suggest a plan: transparent rules for re-sequencing dock bookings at one facility.

No language model decides anything here. Every option is built from the rule engine
(`evaluate_slot`) plus the business rules below, and comes with its score broken down.

Rules
- Priority: the shipment's priority code (CRITICAL > HIGH > NORMAL > LOW), raised by a
  verified urgency if operations set one.
- Never moved: loads at the gate or on the dock, locked bookings, bookings in progress.
- A booking may be pushed later only to make room for a *higher*-priority load, and by at
  most 12 hours for perishable goods or 24 hours for anything else. A verified unload
  deadline is a hard limit on top of that.
- Score (lower is better):
    waiting   = priority x minutes the requesting truck waits after it arrives
    pushed    = priority x minutes another booking is pushed later (x2 if perishable)
    changes   = 120 points for every other driver whose booking changes
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .scheduling import aware, evaluate_slot, readable
from .scheduling_store import REPLACEABLE_STATUSES, current_appointment, load_snapshot


PRIORITY_RANK = {"LOW": 1, "NORMAL": 2, "HIGH": 3, "CRITICAL": 4}
URGENCY_RANK = {"routine": 1, "time_sensitive": 2, "urgent": 3, "emergency": 4}
RANK_LABEL = {1: "Low", 2: "Normal", 3: "High", 4: "Critical"}
PERISHABLE_WORDS = ("dairy", "frozen", "food", "fruit", "vegetable", "meat", "fish", "flower")
PUSH_LIMIT = {True: timedelta(hours=12), False: timedelta(hours=24)}
CHANGE_PENALTY = 120
FIXED_STATUSES = {"AT_GATE", "WAITING", "IN_DOCK", "UNLOADING", "COMPLETED", "CANCELLED"}
OPTIONS = 4
BATCH_LIMIT = 12


@dataclass
class Truck:
    shipment_id: str
    snapshot: object
    appointment: dict | None
    current_slot: dict | None
    rank: int
    perishable: bool
    category: str
    fixed_reason: str | None = None     # can't be pushed aside for someone else
    blocked_reason: str | None = None   # can't be changed at all
    tz: str = "Asia/Kolkata"

    @property
    def label(self) -> str:
        goods = "perishable" if self.perishable else "non-perishable"
        return f"{self.shipment_id} ({RANK_LABEL[self.rank]} priority, {self.category.lower()}, {goods})"


@dataclass
class Option:
    kind: str
    moves: list[dict]
    score: int
    parts: dict = field(default_factory=dict)
    explanation: list[str] = field(default_factory=list)


def load_truck(db, shipment_id: str, now: datetime) -> Truck | None:
    snapshot = load_snapshot(db, shipment_id, now)
    if snapshot is None:
        return None
    shipment, policy = snapshot.shipment, snapshot.policy
    appointment = current_appointment(db, shipment_id)
    slot = next((s for s in snapshot.slots if appointment and s["slot_id"] == appointment["slot_id"]), None)
    rank = max(PRIORITY_RANK.get(shipment["priority_code"], 2), URGENCY_RANK.get(policy.get("urgency"), 0))
    category = shipment.get("product_category") or "general cargo"
    perishable = bool(shipment["temperature_control_required"]) or "perishable" in policy.get("tags", []) \
        or any(word in category.lower() for word in PERISHABLE_WORDS)
    blocked = None
    if shipment["current_status"] in {"IN_DOCK", "UNLOADING", "COMPLETED", "CANCELLED"}:
        blocked = "the load is already being unloaded, finished or cancelled"
    elif appointment and (appointment["locked"] or appointment["appointment_status"] not in REPLACEABLE_STATUSES):
        blocked = "the booking is locked or in progress"
    # A truck waiting in the yard can be given a new slot, but is never bumped for someone else.
    fixed = blocked or ("the truck is already at the facility"
                        if shipment.get("gate_in_ts") or shipment["current_status"] in FIXED_STATUSES else None)
    return Truck(shipment_id, snapshot, appointment, slot, rank, perishable, category, fixed, blocked,
                 snapshot.facility["timezone"])


def window(slot: dict, tz: str) -> str:
    start = aware(slot["slot_start_ts"]).astimezone(ZoneInfo(tz))
    end = aware(slot["slot_end_ts"]).astimezone(ZoneInfo(tz))
    return f"{start:%d %b, %H:%M}–{end:%H:%M} {start:%Z}"


def minutes(delta: timedelta) -> int:
    return max(0, int(delta.total_seconds() // 60))


def duration(mins: int) -> str:
    hours, rest = divmod(mins, 60)
    return (f"{hours} h " if hours else "") + (f"{rest} min" if rest or not hours else "").strip()


def reasons_for(truck: Truck, slot: dict, overlay: dict) -> tuple[str, ...]:
    """Evaluate `slot` for `truck`, with planned changes (`overlay`: slot_id -> new occupant or None)."""
    candidate = dict(slot)
    if slot["slot_id"] in overlay:
        occupant = overlay[slot["slot_id"]]
        candidate["shipment_id"] = occupant
        candidate["appointment_id"] = None if occupant in (None, truck.shipment_id) else f"PLAN-{occupant}"
    elif slot.get("shipment_id") == truck.shipment_id:
        candidate["appointment_id"] = None
    return evaluate_slot(truck.snapshot, candidate).reason_codes


def within_push_limit(truck: Truck, slot: dict) -> bool:
    if not truck.current_slot:
        return True
    pushed = aware(slot["slot_start_ts"]) - aware(truck.current_slot["slot_start_ts"])
    return pushed <= PUSH_LIMIT[truck.perishable]


def _move(truck: Truck, slot: dict, role: str) -> dict:
    current = truck.current_slot
    delay = minutes(aware(slot["slot_start_ts"]) - aware(current["slot_start_ts"])) if current else 0
    return {"shipment_id": truck.shipment_id, "role": role,
            "appointment_id": truck.appointment["appointment_id"] if truck.appointment else None,
            "from_slot_id": current["slot_id"] if current else None,
            "from_window": window(current, truck.tz) if current else None,
            "from_dock": current["dock_code"] if current else None,
            "to_slot_id": slot["slot_id"], "to_window": window(slot, truck.tz), "to_dock": slot["dock_code"],
            "priority": RANK_LABEL[truck.rank], "perishable": truck.perishable, "pushed_minutes": delay}


def options_for(db, target: Truck, now: datetime, overlay: dict | None = None,
                busy: set | None = None, cache: dict | None = None) -> tuple[list[Option], list[str]]:
    """Ranked ways to get `target` a slot. Returns (options, notes)."""
    overlay, busy, cache = dict(overlay or {}), set(busy or ()), cache if cache is not None else {}
    if target.blocked_reason:
        return [], [f"{target.shipment_id} can't be moved: {target.blocked_reason}."]
    arrival = target.snapshot.arrival
    if arrival is None or target.snapshot.eta_confidence in {"LOW", "UNKNOWN"}:
        return [], ["The arrival time isn't confirmed. Update the ETA first."]
    slots = sorted(target.snapshot.slots, key=lambda s: (s["slot_start_ts"], s["dock_code"]))
    own = target.current_slot["slot_id"] if target.current_slot else None
    found: list[Option] = []

    # 1. A free slot that already fits.
    for slot in slots:
        if slot["slot_id"] == own or reasons_for(target, slot, overlay):
            continue
        wait = minutes(aware(slot["slot_start_ts"]) - arrival)
        found.append(Option("free", [_move(target, slot, "requested")], target.rank * wait,
                            {"waiting": target.rank * wait},
                            [f"{target.shipment_id} takes {window(slot, target.tz)} at dock {slot['dock_code']}, "
                             f"waiting {duration(wait)} after it arrives. No other booking changes."]))
        if sum(o.kind == "free" for o in found) >= 2:
            break

    # 2. Swap: push one lower-priority booking later to free a slot for the target.
    for slot in slots:
        occupant_id = overlay[slot["slot_id"]] if slot["slot_id"] in overlay else slot.get("shipment_id")
        if not occupant_id or occupant_id == target.shipment_id or occupant_id in busy:
            continue
        if occupant_id not in cache:
            cache[occupant_id] = load_truck(db, occupant_id, now)
        other = cache[occupant_id]
        if not other or other.fixed_reason or other.rank >= target.rank:
            continue
        if reasons_for(target, slot, {**overlay, slot["slot_id"]: None}):
            continue
        after = {**overlay, slot["slot_id"]: target.shipment_id}
        if own:
            after[own] = None
        replacement = next((r for r in sorted(other.snapshot.slots, key=lambda s: s["slot_start_ts"])
                            if r["slot_id"] != slot["slot_id"] and within_push_limit(other, r)
                            and not reasons_for(other, r, after)), None)
        if not replacement:
            continue
        wait = minutes(aware(slot["slot_start_ts"]) - arrival)
        pushed = minutes(aware(replacement["slot_start_ts"]) - aware(slot["slot_start_ts"]))
        parts = {"waiting": target.rank * wait,
                 "pushed": other.rank * pushed * (2 if other.perishable else 1),
                 "changes": CHANGE_PENALTY}
        limit = 12 if other.perishable else 24
        found.append(Option("swap", [_move(other, replacement, "displaced"), _move(target, slot, "requested")],
                            sum(parts.values()), parts, [
            f"{other.label} moves from {window(slot, other.tz)} to {window(replacement, other.tz)} at dock "
            f"{replacement['dock_code']}: {duration(pushed)} later, within its {limit} h limit.",
            f"{target.label} takes {window(slot, target.tz)} at dock {slot['dock_code']}, "
            f"waiting {duration(wait)} after it arrives.",
        ]))
    found.sort(key=lambda option: option.score)
    notes = []
    if not found:
        compatible = [s for s in slots if not ({"INCOMPATIBLE_DOCK", "REFRIGERATION_REQUIRED",
                                                 "WEIGHT_EXCEEDS_DOCK_LIMIT", "HEAVY_DOCK_REQUIRED"}
                                                & set(reasons_for(target, s, overlay)))]
        later = [s for s in compatible if aware(s["slot_start_ts"]) >= arrival]
        if not later:
            notes.append("No slots exist on a suitable dock after the truck arrives. "
                         "Ask the warehouse planner to publish the next day or add a slot.")
        else:
            notes.append("Every later slot on a suitable dock is taken by loads of equal or higher priority, "
                         "or can't move within their 12 h / 24 h limit.")
    return found[:OPTIONS], notes


def as_dict(option: Option) -> dict:
    return {"kind": option.kind, "moves": option.moves, "score": option.score, "parts": option.parts,
            "explanation": option.explanation}


ORDERINGS = {
    # Our policy: highest priority first, then whoever arrives first.
    "priority": lambda t, now: (-t.rank, t.snapshot.arrival or now),
    # Simple dispatch rules, for comparison.
    "earliest_eta": lambda t, now: (t.snapshot.arrival or now,),
}


def plan_facility(db, targets: list[str], now: datetime, order: str = "priority") -> dict:
    """Greedy plan across several late trucks: each truck in turn takes its best option.

    `order` "priority" (the policy), "earliest_eta", or "as_given" (e.g. first-come, first-served).
    """
    trucks = [t for t in (load_truck(db, sid, now) for sid in targets[:BATCH_LIMIT]) if t]
    if order != "as_given":
        trucks.sort(key=lambda t: ORDERINGS[order](t, now))
    overlay, busy, cache, moves, unplaced, explanation = {}, set(), {}, [], [], []
    for truck in trucks:
        cache[truck.shipment_id] = truck
        options, notes = options_for(db, truck, now, overlay, busy, cache)
        if not options:
            unplaced.append({"shipment_id": truck.shipment_id, "reason": " ".join(notes)})
            continue
        best = options[0]
        for move in best.moves:
            if move["from_slot_id"] and overlay.get(move["from_slot_id"], "unset") in ("unset", move["shipment_id"]):
                overlay[move["from_slot_id"]] = None
            overlay[move["to_slot_id"]] = move["shipment_id"]
            busy.add(move["shipment_id"])
            moves.append(move)
        explanation += best.explanation
    return {"moves": moves, "unplaced": unplaced, "explanation": explanation,
            "trucks": [t.shipment_id for t in trucks]}


def validate_plan(db, moves: list[dict], now: datetime) -> tuple[list[tuple[Truck, dict]], list[str]]:
    """Re-check every move against fresh data, as if the whole plan were applied at once."""
    problems, checked, overlay = [], [], {}
    trucks = {}
    for move in moves:
        truck = load_truck(db, move["shipment_id"], now)
        if truck is None:
            problems.append(f"{move['shipment_id']} no longer exists")
            continue
        trucks[move["shipment_id"]] = truck
        current = truck.appointment["appointment_id"] if truck.appointment else None
        if current != move.get("appointment_id"):
            problems.append(f"{truck.shipment_id}'s booking changed since the plan was made")
        reason = truck.fixed_reason if move.get("role") == "displaced" else truck.blocked_reason
        if reason:
            problems.append(f"{truck.shipment_id} can't be moved: {reason}")
        if truck.current_slot:
            overlay.setdefault(truck.current_slot["slot_id"], None)
    for move in moves:
        overlay[move["to_slot_id"]] = move["shipment_id"]
    targets = [m["to_slot_id"] for m in moves]
    if len(set(targets)) != len(targets):
        problems.append("two moves use the same slot")
    for move in moves:
        truck = trucks.get(move["shipment_id"])
        if not truck:
            continue
        slot = next((s for s in truck.snapshot.slots if s["slot_id"] == move["to_slot_id"]), None)
        if slot is None:
            problems.append(f"slot {move['to_slot_id']} no longer exists")
            continue
        reasons = reasons_for(truck, slot, overlay)
        if reasons:
            problems.append(f"{truck.shipment_id}: " + "; ".join(readable(code) for code in reasons))
        if move.get("role") == "displaced" and not within_push_limit(truck, slot):
            problems.append(f"{truck.shipment_id} would move more than its {12 if truck.perishable else 24} h limit")
        checked.append((truck, slot))
    return checked, problems

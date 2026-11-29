"""Compare the plan policy with simple dispatch rules on the competing-trucks snapshot.

Runs `backend.plan_engine.plan_facility` on fresh temp copies of the supplied snapshot (the
snapshot itself is never written) with three orderings:

- policy: highest priority first, then earliest arrival (`order="priority"`)
- earliest ETA: earliest arrival first (`order="earliest_eta"`)
- first come, first served: by the first problem report in `driver_exceptions`
  (`order="as_given"`); trucks that never reported go last, earliest arrival first

and measures every plan the same way. Writes submit/07_scheduling_tool.md.

    python -m scripts.compare_dispatch
    python -m scripts.compare_dispatch --out other.md
"""
import argparse
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "data" / "setuhaul.db"
WORKDIR = Path(tempfile.mkdtemp(prefix="setuhaul-dispatch-"))
_first = WORKDIR / "base.db"
shutil.copy2(SNAPSHOT, _first)
os.environ["SETUHAUL_DB_PATH"] = str(_first)

from backend.db import connect, migrate  # noqa: E402
from backend.plan_engine import (  # noqa: E402
    CHANGE_PENALTY, RANK_LABEL, load_truck, options_for, plan_facility, reasons_for, window,
)
from backend.scheduling import DOCK_FIT_REASONS, aware, readable  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
# The engine compares slots with each truck's arrival, not with the clock; `now` only decides
# which slot holds have expired. 09:56 IST is just after the last ETA update in the snapshot.
NOW = datetime(2026, 8, 4, 9, 56, tzinfo=IST)
COMPETING = ["SHP1006", "SHP1012", "SHP1013", "SHP1014", "SHP1009", "SHP1004", "SHP1017"]
TRIO = ["SHP1002", "SHP1004", "SHP1003"]
RULES = [("Policy (priority, then arrival)", "priority"),
         ("Earliest ETA", "earliest_eta"),
         ("First come, first served", "fcfs")]

# What-if edits, applied only to their own temp copy. Each is a fact a coordinator or the client
# could supply; none changes the rules.
WHAT_IF = [
    ("SHP1013's ETA confirmed by phone: 11:00, HIGH confidence",
     "INSERT INTO eta_updates (eta_update_id,shipment_id,source_type,declared_eta_ts,confidence_code,note,"
     "created_at) VALUES ('WHATIF-1013','SHP1013','OPERATIONS_OVERRIDE','2026-08-04T11:00:00+05:30','HIGH',"
     "'what-if','2026-08-04T09:55:30+05:30')"),
    ("SHP1017's ETA confirmed: 12:45, HIGH confidence",
     "INSERT INTO eta_updates (eta_update_id,shipment_id,source_type,declared_eta_ts,confidence_code,note,"
     "created_at) VALUES ('WHATIF-1017','SHP1017','OPERATIONS_OVERRIDE','2026-08-04T12:45:00+05:30','HIGH',"
     "'what-if','2026-08-04T09:55:30+05:30')"),
    ("SHP1009 and SHP1014 (75 min) entered as 60 min, a stand-in for \"a slot is a start window\"",
     "UPDATE shipments SET expected_unload_min=60 WHERE shipment_id IN ('SHP1009','SHP1014')"),
]


def fresh_copy(name: str, edits=()) -> Path:
    path = WORKDIR / f"{name}.db"
    shutil.copy2(SNAPSHOT, path)
    migrate(path)
    with connect(path) as db:
        for _, sql in edits:
            db.execute(sql)
    return path


def hm(ts: datetime | None) -> str:
    return ts.astimezone(IST).strftime("%H:%M") if ts else "—"


def mins(delta) -> int:
    return int(delta.total_seconds() // 60)


def fcfs_order(db, targets: list[str]) -> list[str]:
    first = {row["shipment_id"]: row["first"] for row in db.execute(
        "SELECT shipment_id, MIN(reported_at) AS first FROM driver_exceptions "
        "WHERE shipment_id IS NOT NULL GROUP BY shipment_id")}
    trucks = {sid: load_truck(db, sid, NOW) for sid in targets}

    def key(sid):
        arrival = trucks[sid].snapshot.arrival if trucks[sid] else None
        reported = aware(first[sid]) if sid in first else None
        return (reported is None, reported or NOW, arrival or NOW)
    return sorted(targets, key=key), first


def blocking_reasons(truck) -> str:
    """Rule codes that rule out every slot on a suitable dock after the truck arrives."""
    if truck.blocked_reason:
        return truck.blocked_reason
    if truck.snapshot.arrival is None or truck.snapshot.eta_confidence in {"LOW", "UNKNOWN"}:
        return readable("ARRIVAL_UNVERIFIED")
    per_slot = []
    for slot in truck.snapshot.slots:
        codes = set(reasons_for(truck, slot, {}))
        if codes & DOCK_FIT_REASONS or aware(slot["slot_start_ts"]) < truck.snapshot.arrival:
            continue
        per_slot.append(codes - {"SLOT_OCCUPIED", "SLOT_HELD"})
    common = set.intersection(*per_slot) if per_slot else set()
    return "; ".join(readable(c) for c in sorted(common)) if common else "no free or swappable slot"


def run_rule(db, targets: list[str], rule: str) -> dict:
    if rule == "fcfs":
        ordered, _ = fcfs_order(db, targets)
        plan = plan_facility(db, ordered, NOW, order="as_given")
    else:
        plan = plan_facility(db, targets, NOW, order=rule)
    trucks = {sid: load_truck(db, sid, NOW) for sid in set(targets) | {m["shipment_id"] for m in plan["moves"]}}
    starts = {}
    slot_start = {s["slot_id"]: aware(s["slot_start_ts"]) for t in trucks.values() for s in t.snapshot.slots}
    for move in plan["moves"]:
        starts[move["shipment_id"]] = slot_start[move["to_slot_id"]]
    rows, weighted, plain = [], 0, 0
    for sid in plan["trucks"]:
        t = trucks[sid]
        move = next((m for m in plan["moves"] if m["shipment_id"] == sid and m["role"] == "requested"), None)
        before = f"{hm(aware(t.current_slot['slot_start_ts']))} {t.current_slot['dock_code']}" \
            if t.current_slot else "none"
        if move:
            wait = mins(starts[sid] - t.snapshot.arrival)
            weighted += t.rank * wait
            plain += wait
            swapped = [m["shipment_id"] for m in plan["moves"]
                       if m["role"] == "displaced" and m["from_slot_id"] == move["to_slot_id"]]
            rows.append([sid, RANK_LABEL[t.rank], hm(t.snapshot.arrival), before,
                         f"{hm(starts[sid])} {move['to_dock']}", str(wait),
                         ", ".join(swapped) if swapped else "no", ""])
        else:
            reason = blocking_reasons(t)
            rows.append([sid, RANK_LABEL[t.rank], hm(t.snapshot.arrival), before, "not placed", "—", "—", reason])
    displaced = [m for m in plan["moves"] if m["role"] == "displaced"]
    pushed_points = sum(trucks[m["shipment_id"]].rank * m["pushed_minutes"]
                        * (2 if trucks[m["shipment_id"]].perishable else 1) for m in displaced)
    # Priority inversions among placed trucks: a lower-priority truck starts earlier than a
    # higher-priority truck that had already arrived by that start.
    inversions = []
    placed = [sid for sid in plan["trucks"] if sid in starts]
    for low in placed:
        for high in placed:
            tl, th = trucks[low], trucks[high]
            if tl.rank < th.rank and starts[low] < starts[high] and th.snapshot.arrival <= starts[low]:
                inversions.append(f"{low} before {high}")
    for move in plan["moves"]:
        assert move["shipment_id"] != "SHP1002", "SHP1002 is in dock and must never move"
    return {"plan": plan, "rows": rows, "weighted": weighted, "plain": plain, "placed": len(placed),
            "unplaced": len(plan["unplaced"]), "inversions": inversions, "displaced": displaced,
            "score": weighted + pushed_points + CHANGE_PENALTY * len(displaced),
            "rebooked": sum(1 for r in rows if r[3] != "none" and r[4] != "not placed")}


def table(header, rows):
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return out + [""]


TRUCK_HEADER = ["Truck", "Priority", "Arrives", "Booked before", "Plan", "Waits (min)",
                "Moves another booking", "Why not placed"]
TOTAL_HEADER = ["Rule", "Order tried", "Placed", "Not placed", "Waiting (min)",
                "Priority-weighted waiting", "Priority inversions", "Other drivers moved",
                "Requesting drivers rebooked", "Engine score"]


def compare(db, targets, title, lines):
    results = [(label, run_rule(db, targets, rule)) for label, rule in RULES]
    lines += [f"### {title}: totals", ""]
    lines += table(TOTAL_HEADER, [[label, " → ".join(r["plan"]["trucks"]), r["placed"], r["unplaced"],
                                   r["plain"], r["weighted"],
                                   "; ".join(r["inversions"]) or "0", len(r["displaced"]),
                                   r["rebooked"], r["score"]] for label, r in results])
    for label, r in results:
        lines += [f"#### {title}: {label}", ""]
        lines += table(TRUCK_HEADER, r["rows"])
        if r["displaced"]:
            lines += [f"- Moved for someone else: {m['shipment_id']} {m['from_window']} {m['from_dock']} → "
                      f"{m['to_window']} {m['to_dock']} ({m['pushed_minutes']} min later)" for m in r["displaced"]]
            lines.append("")
    return results


def trio_section(db, lines):
    lines += ["## Early, late and in-progress trucks at one facility", "",
              "SHP1002 is unloading on D2 (status IN_DOCK). SHP1004 arrived at 09:25 for a 09:00 slot it "
              "missed. SHP1003 arrived at 08:20 for a 09:00 slot. All three are fed to the planner together.", ""]
    rows = []
    for sid in TRIO:
        t = load_truck(db, sid, NOW)
        options, notes = options_for(db, t, NOW)
        kinds = ", ".join(f"{o.kind} (score {o.score}): {o.explanation[-1]}" for o in options) or " ".join(notes)
        rows.append([sid, RANK_LABEL[t.rank], t.snapshot.shipment["current_status"],
                     hm(t.snapshot.arrival),
                     f"{hm(aware(t.current_slot['slot_start_ts']))} {t.current_slot['dock_code']}"
                     if t.current_slot else "none",
                     t.blocked_reason or "—", t.fixed_reason or "—", kinds])
    lines += table(["Truck", "Priority", "Status", "Arrived", "Booking", "Can't be changed because",
                    "Can't be pushed aside because", "Options the tool offers (best first)"], rows)
    lines += ["Plan for the three together, under each rule:", ""]
    plan_rows = []
    for label, rule in RULES:
        if rule == "fcfs":
            ordered, _ = fcfs_order(db, TRIO)
            plan = plan_facility(db, ordered, NOW, order="as_given")
        else:
            plan = plan_facility(db, TRIO, NOW, order=rule)
        moved = "; ".join(f"{m['shipment_id']} {m['from_window'] or 'none'} {m['from_dock'] or ''} → "
                          f"{m['to_window']} {m['to_dock']} ({m['role']})" for m in plan["moves"])
        held = "; ".join(f"{u['shipment_id']}: {u['reason']}" for u in plan["unplaced"])
        plan_rows.append([label, " → ".join(plan["trucks"]), moved, held])
        assert all(m["shipment_id"] != "SHP1002" for m in plan["moves"])
        assert not any(m["role"] == "displaced" for m in plan["moves"])
    lines += table(["Rule", "Order", "Moves", "Not placed"], plan_rows)
    # Can anyone push the in-dock or in-yard trucks aside? Ask on behalf of the highest-priority truck.
    swaps = []
    for label, rule in RULES:
        swaps += [m for m in run_rule(db, COMPETING, rule)["plan"]["moves"]
                  if m["role"] == "displaced" and m["shipment_id"] in TRIO]
    lines += [f"Across every plan in this document, bookings of SHP1002, SHP1003 or SHP1004 moved for "
              f"another truck: **{len(swaps)}**. The script asserts SHP1002 never appears in any move.", ""]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "submit" / "07_scheduling_tool.md"))
    args = parser.parse_args()
    lines = [HEADER, "## Results", "",
             f"Generated by `python -m scripts.compare_dispatch` on fresh copies of the supplied snapshot, "
             f"evaluated as of {NOW:%d %b %Y %H:%M} IST. Times are IST.", ""]
    base = fresh_copy("snapshot")
    with connect(base) as db:
        ordered, first = fcfs_order(db, COMPETING)
        lines += ["First come, first served uses each truck's first problem report: "
                  + ", ".join(f"{sid} {hm(aware(first[sid])) if sid in first else 'no report'}" for sid in ordered)
                  + ".", ""]
        lines += ["## Competing trucks, snapshot as supplied", ""]
        compare(db, COMPETING, "As supplied", lines)
        trio_section(db, lines)
    whatif = fresh_copy("whatif", WHAT_IF)
    lines += ["## Competing trucks, what-if: open facts resolved", "",
              "Same trucks and rules, on a separate copy with these facts changed:", ""]
    lines += [f"- {text}" for text, _ in WHAT_IF] + [""]
    with connect(whatif) as db:
        compare(db, COMPETING, "What-if", lines)
    lines.append(FOOTER)
    Path(args.out).write_text("\n".join(lines))
    print(f"Wrote {args.out}")


HEADER = """# Facility scheduling tool: policy vs simple dispatch rules
"""
FOOTER = ""

if __name__ == "__main__":
    main()

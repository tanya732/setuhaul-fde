"""Integrity proof: competing requests never double-book a slot.

Fires simultaneous driver holds, driver confirmations and coordinator bookings on a fresh copy of the snapshot, then
counts active bookings per slot straight from the database.

    python -m scripts.integrity_proof               # writes submit/05_integrity_proof.md
"""
import argparse
import os
import shutil
import tempfile
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = Path(tempfile.mkdtemp(prefix="setuhaul-integrity-")) / "integrity.db"
shutil.copy2(ROOT / "data" / "setuhaul.db", WORK)
os.environ.update(SETUHAUL_DB_PATH=str(WORK), SETUHAUL_AGENT_MODE="deterministic", SETUHAUL_AUTH_MODE="demo")

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from fastapi.testclient import TestClient  # noqa: E402

from backend.app import app  # noqa: E402
from backend.auth import Principal, issue_demo_token  # noqa: E402
from backend.db import connect, migrate  # noqa: E402
from backend.tools import find_feasible_slots  # noqa: E402

JAIPUR = "FAC-JAI-01"
ACTIVE = "('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')"


def client(role, subject, **ids):
    return TestClient(app, headers={"Authorization": "Bearer " + issue_demo_token(subject, role, **ids)})


def driver_of(shipment_id):
    with connect() as db:
        return db.execute("SELECT driver_id FROM shipments WHERE shipment_id=?", (shipment_id,)).fetchone()[0]


def double_bookings():
    with connect() as db:
        slots = db.execute(f"SELECT COUNT(*) FROM (SELECT slot_id FROM appointments WHERE appointment_status IN {ACTIVE} "
                           "GROUP BY slot_id HAVING COUNT(*)>1)").fetchone()[0]
        shipments = db.execute(f"SELECT COUNT(*) FROM (SELECT shipment_id FROM appointments WHERE is_current=1 AND "
                               f"appointment_status IN {ACTIVE} GROUP BY shipment_id HAVING COUNT(*)>1)").fetchone()[0]
        holds = db.execute("SELECT COUNT(*) FROM (SELECT slot_id FROM slot_holds WHERE status='ACTIVE' "
                           "GROUP BY slot_id HAVING COUNT(*)>1)").fetchone()[0]
    return slots, shipments, holds


def contested_slots(candidates):
    """Slots that several different trucks could each legitimately take."""
    fits = {}
    for shipment_id in candidates:
        principal = Principal("probe", "driver", driver_id=driver_of(shipment_id))
        for option in find_feasible_slots(shipment_id, principal, limit=60)["options"]:
            fits.setdefault(option["slot_id"], []).append(shipment_id)
    return sorted(((slot, trucks) for slot, trucks in fits.items() if len(trucks) >= 3),
                  key=lambda item: (-len(item[1]), item[0]))


def race_holds(rounds):
    """Per round: every compatible truck (and a retry of each) holds the same slot at once, then the
    winner taps Confirm four times at once. Holds that need coordinator approval are released."""
    sent = held = refused = replays = taps = 0
    confirms, rows = Counter(), []
    for slot_id, trucks in rounds:
        requests = []
        for shipment_id in trucks:
            driver_id = driver_of(shipment_id)
            same_key = uuid.uuid4().hex
            # Each truck sends its request twice with the same idempotency key (a chat retry).
            requests += [(driver_id, shipment_id, same_key), (driver_id, shipment_id, same_key)]

        def send(item):
            driver_id, shipment_id, key = item
            response = client("driver", f"driver-{driver_id.lower()}", driver_id=driver_id).post(
                "/holds", json={"shipment_id": shipment_id, "slot_id": slot_id, "idempotency_key": key})
            body = response.json()
            return body.get("code") or body["detail"]["code"], body.get("hold"), driver_id

        with ThreadPoolExecutor(max_workers=len(requests)) as pool:
            results = list(pool.map(send, requests))
        codes = Counter(code for code, _, _ in results)
        sent += len(requests)
        held += codes["HELD"]
        replays += codes["IDEMPOTENT_REPLAY"]
        refused += codes["SLOT_CONFLICT"]
        winner = next(((hold, driver_id) for code, hold, driver_id in results if code == "HELD"), None)
        outcome = "—"
        if winner:
            hold, driver_id = winner
            driver = client("driver", f"driver-{driver_id.lower()}", driver_id=driver_id)

            def tap(_):
                response = driver.post("/confirmations", json={"hold_id": hold["hold_id"],
                                                               "idempotency_key": uuid.uuid4().hex})
                body = response.json()
                return body.get("code") or body["detail"]["code"]

            with ThreadPoolExecutor(max_workers=4) as pool:
                tapped = Counter(pool.map(tap, range(4)))
            taps += 4
            confirms.update(tapped)
            outcome = ", ".join(f"{n}× {c}" for c, n in tapped.items())
            if "APPROVAL_REQUIRED" in tapped:
                driver.delete(f"/holds/{hold['hold_id']}")
        rows.append((slot_id, len(trucks), len(requests), codes["HELD"], codes["IDEMPOTENT_REPLAY"],
                     codes["SLOT_CONFLICT"], outcome))
    return sent, held, replays, refused, rows, taps, confirms


def race_coordinator_bookings():
    """Two coordinators book two different delayed trucks into the same slot at the same instant."""
    coordinator = client("operations", "coordinator-a", facility_id=JAIPUR)
    other = client("operations", "coordinator-b", facility_id=JAIPUR)
    cases = []
    for shipment_id, who in (("SHP1006", coordinator), ("SHP1012", other)):
        driver_id = driver_of(shipment_id)
        chat = client("driver", f"driver-{driver_id.lower()}", driver_id=driver_id).post("/chat", json={
            "message": "Running late, please help", "request_id": uuid.uuid4().hex, "shipment_id": shipment_id}).json()
        who.post(f"/operations/cases/{chat['case_id']}/claim")
        cases.append((chat["case_id"], who, shipment_id))
    shared = set.intersection(*[{s["slot_id"] for s in who.get(f"/operations/shipments/{sid}/board").json()["fits"]}
                                for _, who, sid in cases])
    slot_id = sorted(shared)[0]

    def book(item):
        case_id, who, _ = item
        response = who.post(f"/operations/cases/{case_id}/book", json={
            "slot_id": slot_id, "reason": "race", "request_id": uuid.uuid4().hex})
        return response.status_code

    attempts = cases * 3
    with ThreadPoolExecutor(max_workers=len(attempts)) as pool:
        codes = Counter(pool.map(book, attempts))
    return len(attempts), codes, slot_id


def raw_database_attack():
    """Bypass the application entirely: a second active booking for one slot is refused by the database."""
    with connect() as db:
        slot_id, = db.execute(f"SELECT slot_id FROM appointments WHERE appointment_status IN {ACTIVE} LIMIT 1").fetchone()
        try:
            db.execute("INSERT INTO appointments VALUES ('APT-ATTACK','SHP1021',?, 'CONFIRMED','MANUAL_OVERRIDE',0,"
                       "'2026-08-04T10:00:00+05:30',NULL,NULL,NULL,NULL,NULL,'2026-08-04T10:00:00+05:30')", (slot_id,))
            return False, slot_id
        except Exception as exc:  # sqlite3.IntegrityError
            return "UNIQUE constraint failed" in str(exc), slot_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "submit" / "05_integrity_proof.md")
    args = parser.parse_args()
    migrate()
    count_bookings = "SELECT COUNT(*) FROM appointments WHERE booking_source IN ('DRIVER_CHAT','MANUAL_OVERRIDE')"
    with connect() as db:
        before = db.execute(count_bookings).fetchone()[0]
    candidates = ["SHP1004", "SHP1006", "SHP1007", "SHP1012", "SHP1020", "SHP1021", "SHP1003"]
    rounds = contested_slots(candidates)[:8]
    sent, held, replays, refused, rows, taps, confirms = race_holds(rounds)
    booking_attempts, booking_codes, booked_slot = race_coordinator_bookings()
    refused_by_db, attacked_slot = raw_database_attack()
    slots, shipments, holds = double_bookings()
    assert rows and all((h, r, c) == (1, 1, count - 2) for _, _, count, h, r, c, _ in rows), rows
    assert booking_codes == Counter({200: 1, 409: booking_attempts - 1}), booking_codes
    assert (slots, shipments, holds, refused_by_db) == (0, 0, 0, True)
    with connect() as db:
        # Every booking created during the run, including any later replaced by another booking.
        made = db.execute(count_bookings).fetchone()[0] - before
    total_sent = sent + taps + booking_attempts
    text = f"""# Integrity proof

Generated by `python -m scripts.integrity_proof` on a fresh copy of the supplied snapshot. Requests go
through the real API from parallel threads; the counts at the end are read straight from the database.

## Result

| Requests sent | Bookings made | Double bookings |
|---|---|---|
| **{total_sent}** | **{made}** | **{slots}** |

- Slots with more than one active booking: **{slots}**
- Shipments with more than one current active booking: **{shipments}**
- Slots with more than one active hold: **{holds}**
- Direct database insert of a second active booking for slot `{attacked_slot}`, bypassing the app:
  **{'refused by the unique index' if refused_by_db else 'NOT refused'}**

## 1. Simultaneous holds and confirmations ({sent} hold requests)

For each slot below, every truck that could legitimately use it sends a hold request at the same moment,
**twice** (the second copy reuses the idempotency key, like a chat retry).

| Slot | Trucks competing | Hold requests | Held | Retry replayed | Refused | Winner's 4 simultaneous confirm taps |
|---|---|---|---|---|---|---|
""" + "\n".join(f"| `{slot}` | {trucks} | {reqs} | {h} | {r} | {c} | {o} |" for slot, trucks, reqs, h, r, c, o in rows) + f"""

Exactly one hold per slot wins. The winner's retry gets its own hold back (`IDEMPOTENT_REPLAY`); every other
truck gets `SLOT_CONFLICT` and is told the slot was not promised.

## 2. Simultaneous confirmations ({taps} requests)

Totals across rounds: {dict(confirms)}. A truck with no current booking is `CONFIRMED` once; its other taps
replay the same appointment. A truck that already has a booking gets `APPROVAL_REQUIRED` (only a coordinator
can change a confirmed booking), and its hold is then released for the next round.

## 3. Two coordinators, one slot ({booking_attempts} requests)

Two coordinators each book a different delayed truck (SHP1006, SHP1012) into slot `{booked_slot}` at the
same instant, three times each: HTTP {dict(booking_codes)}. One booking wins; the rest get HTTP 409.

## How it holds

1. **`BEGIN IMMEDIATE`** takes the write lock before reading, so two writers can't both read "free".
2. **The rule engine re-checks** the slot inside that transaction.
3. **Partial unique indexes** are the final guard: one active hold per slot (`ux_active_hold_per_slot`),
   one active booking per slot (`ux_active_appointment_per_slot`), one current booking per shipment
   (`ux_current_active_appointment_per_shipment`). A losing insert raises `IntegrityError`, which becomes
   `SLOT_CONFLICT` / HTTP 409, never a success message.

Automated tests covering the same guarantee: `tests/test_core.py::test_concurrent_holds_create_exactly_one_winner`,
`tests/test_coordinator_tools.py::test_two_coordinators_booking_the_same_slot_get_one_winner`,
`tests/test_disruption_demo.py::test_two_proposals_competing_for_one_slot_commit_only_once`.
"""
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text)
    print(f"Wrote {args.out}: {total_sent} requests, {made} bookings, {slots} double bookings")


if __name__ == "__main__":
    main()

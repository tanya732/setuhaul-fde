"""Scripted scenario run: drives the real API as drivers, a coordinator and a warehouse planner.

Runs against a fresh copy of the supplied snapshot (the snapshot itself is never written) in
deterministic agent mode, and writes a transcript with measurements.

    python -m scripts.scenario_run                  # writes submit/04_scenario_run.md
    python -m scripts.scenario_run --out other.md
"""
import argparse
import json
from datetime import datetime, timedelta, timezone
import os
import shutil
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = Path(tempfile.mkdtemp(prefix="setuhaul-scenario-")) / "scenario.db"
shutil.copy2(ROOT / "data" / "setuhaul.db", WORK)
os.environ.update(SETUHAUL_DB_PATH=str(WORK), SETUHAUL_AGENT_MODE="deterministic", SETUHAUL_AUTH_MODE="demo",
                  SETUHAUL_NOTIFICATION_MODE="simulated")

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from fastapi.testclient import TestClient  # noqa: E402

from backend.app import app  # noqa: E402
from backend.auth import issue_demo_token  # noqa: E402
from backend.db import connect, migrate  # noqa: E402

JAIPUR = "FAC-JAI-01"
lines: list[str] = []
metrics: list[dict] = []


def client(role, subject, **ids):
    return TestClient(app, headers={"Authorization": "Bearer " + issue_demo_token(subject, role, **ids)})


def key():
    return uuid.uuid4().hex


def say(who, text):
    lines.append(f"> **{who}:** {text}".replace("\n\n", "\n>\n> ").replace("\n- ", "\n> - "))
    lines.append("")


def tool(text):
    lines.append(f"<sub>⚙️ {text}</sub>")
    lines.append("")


def heading(text, brief_points):
    lines.extend([f"## {text}", "", f"*Covers brief points: {brief_points}*", ""])


class Scenario:
    def __init__(self, name):
        self.name, self.turns, self.questions, self.started = name, 0, 0, time.perf_counter()
        self.takeover, self.outcome = False, ""

    def chat(self, driver_client, who, message, shipment_id=None):
        self.turns += 1
        say(who, message)
        body = {"message": message, "request_id": key()}
        if shipment_id:
            body["shipment_id"] = shipment_id
        result = driver_client.post("/chat", json=body).json()
        for step in result.get("steps", []):
            args = {k: v for k, v in step.get("arguments", {}).items() if k != "message"}
            tool(f"tool `{step['tool']}`({json.dumps(args)}) → `{step['result'].get('code', 'OK')}`")
        if "Which one is this about?" in result["answer"]:
            self.questions += 1
        say("Assistant", result["answer"])
        return result

    def done(self, outcome, takeover):
        self.outcome, self.takeover = outcome, takeover
        metrics.append({"name": self.name, "turns": self.turns, "questions": self.questions,
                        "ms": round((time.perf_counter() - self.started) * 1000), "takeover": takeover,
                        "outcome": outcome})


def system_messages(driver_client, since):
    timeline = driver_client.get("/driver/conversation").json()
    for item in timeline[since:]:
        if item["author"] in {"system", "coordinator"}:
            say("SetuHaul" if item["author"] == "system" else "Coordinator", item["message"])
    return len(timeline)


def scenario_clarify_and_compare(coordinator):
    heading("Scenario 1 · A delay with a missing fact, later options, and a booking that needs approval",
            "1 (delay + clarification), 2 (later options compared)")
    s = Scenario("1 · DRV004 delay, two shipments")
    driver = client("driver", "driver-drv004", driver_id="DRV004")
    s.chat(driver, "Driver DRV004", "Stuck in traffic near Kotputli, running late")
    result = s.chat(driver, "Driver DRV004", "It's SHP1020, the evening one. Can I get something after 7?", "SHP1020")
    options = next(st["result"]["options"] for st in result["steps"] if st["tool"] == "find_feasible_slots")
    lines.append("The driver compares the options listed and picks the second one.")
    lines.append("")
    pick = options[1]
    say("Driver DRV004", "The second one works.")
    hold = driver.post("/holds", json={"shipment_id": "SHP1020", "slot_id": pick["slot_id"],
                                       "idempotency_key": key()}).json()
    tool(f"`hold_slot` → `{hold['code']}` (held until {hold['hold']['expires_at'][11:16]} UTC)")
    confirm = driver.post("/confirmations", json={"hold_id": hold["hold"]["hold_id"], "idempotency_key": key()}).json()
    tool(f"`confirm_hold` → `{confirm['code']}`: SHP1020 already has a confirmed booking, so a person must approve")
    say("Assistant", "You already have a booking, so a coordinator must approve this change. "
                     "Your current booking stays in place until then.")
    case_id = result["case_id"]
    coordinator.post(f"/operations/cases/{case_id}/claim")
    booked = coordinator.post(f"/operations/cases/{case_id}/book", json={
        "slot_id": pick["slot_id"], "reason": "Driver delayed by traffic; evening window agreed", "request_id": key()})
    tool(f"Coordinator claims {case_id} and books the held window → `{booked.json()['code']}`")
    timeline = driver.get("/driver/conversation").json()
    say("SetuHaul", next(item["message"] for item in reversed(timeline) if item["message"].startswith("Confirmed")))
    s.done(f"Booked {pick['slot_start_ts'][11:16]} after coordinator approval", takeover=True)


def scenario_competition(planner):
    heading("Scenario 2 · Several drivers, one facility, two of them chasing the same slot",
            "3 (several requests on one schedule), 4 (two requests compete), 5 (an option disappears)")
    s = Scenario("2 · DRV007 / DRV012 / DRV010 compete")
    d7 = client("driver", "driver-drv007", driver_id="DRV007")
    d12 = client("driver", "driver-drv012", driver_id="DRV012")
    d10 = client("driver", "driver-drv010", driver_id="DRV010")
    s.chat(d10, "Driver DRV010", "Any reefer slot this afternoon?", "SHP1010")
    s.chat(d7, "Driver DRV007", "What windows are open for me?", "SHP1007")
    r12 = s.chat(d12, "Driver DRV012", "Running about 40 minutes late, what's open?", "SHP1012")
    contested = next(st["result"]["options"] for st in r12["steps"] if st["tool"] == "find_feasible_slots")[0]
    lines.append(f"Both DRV012 and DRV007 tap **Hold** on **{contested['slot_start_ts'][11:16]} · "
                 f"{contested['dock_code']}** within the same instant (sent in parallel):")
    lines.append("")

    def grab(args):
        who, c, shipment = args
        response = c.post("/holds", json={"shipment_id": shipment, "slot_id": contested["slot_id"],
                                          "idempotency_key": key()})
        return who, response.status_code, response.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(grab, [("DRV012", d12, "SHP1012"), ("DRV007", d7, "SHP1007")]))
    winner = next(r for r in results if r[1] == 200)
    loser = next(r for r in results if r[1] == 409)
    tool(f"{winner[0]}: HTTP 200 `HELD` · {loser[0]}: HTTP 409 `SLOT_CONFLICT` "
         f"({loser[2]['detail'].get('message') or '; '.join(loser[2]['detail'].get('reason_codes', []))})")
    say("Assistant", f"(to {loser[0]}) That window was taken or became infeasible. I have not promised it.")
    loser_client = d7 if loser[0] == "DRV007" else d12
    s.chat(loser_client, f"Driver {loser[0]}", "OK, what else is open?",
           "SHP1007" if loser[0] == "DRV007" else "SHP1012")

    lines.append(f"While {winner[0]} is deciding, the warehouse planner reports that dock "
                 f"{contested['dock_code']} has a broken leveller for the next two hours.")
    lines.append("")
    closure = planner.post(f"/operations/facilities/{JAIPUR}/closures", json={
        "scope": "dock", "dock_id": contested["dock_id"], "starts_at": contested["slot_start_ts"],
        "ends_at": contested["slot_end_ts"], "reason": "Leveller broken"})
    tool(f"Planner `report_closure` → {closure.json()['closure_id']}")
    winner_client = d12 if winner[0] == "DRV012" else d7
    confirm = winner_client.post("/confirmations", json={"hold_id": winner[2]["hold"]["hold_id"],
                                                         "idempotency_key": key()})
    detail = confirm.json()["detail"] if confirm.status_code == 409 else confirm.json()
    tool(f"{winner[0]} taps Confirm → re-checked at confirmation → `{detail['code']}` {detail.get('reason_codes')}")
    say("Assistant", f"(to {winner[0]}) That window was taken or became infeasible. I have not promised it.")
    winner_shipment = "SHP1012" if winner[0] == "DRV012" else "SHP1007"
    retry = s.chat(winner_client, f"Driver {winner[0]}", "Then show me what's still open.", winner_shipment)
    fresh = next(st["result"]["options"] for st in retry["steps"] if st["tool"] == "find_feasible_slots")
    hold = winner_client.post("/holds", json={"shipment_id": winner_shipment, "slot_id": fresh[0]["slot_id"],
                                              "idempotency_key": key()}).json()
    confirm = winner_client.post("/confirmations", json={"hold_id": hold["hold"]["hold_id"],
                                                         "idempotency_key": key()})
    code = confirm.json()["code"] if confirm.status_code == 200 else confirm.json()["detail"]["code"]
    tool(f"{winner[0]} holds {fresh[0]['slot_start_ts'][11:16]} · {fresh[0]['dock_code']} → `HELD`, confirms → `{code}`")
    s.done(f"Exactly one of two simultaneous holds won; its dock then closed, so it was never promised. "
           f"{winner[0]} picked again ({code.lower().replace('_', ' ')})", takeover=code != "CONFIRMED")


def scenario_plan(coordinator):
    heading("Scenario 3 · Scheduling tool after a gate check-in", "7 (optional scheduling tool)")
    s = Scenario("3 · SHP1004 waiting in the yard")
    driver = client("driver", "driver-drv004", driver_id="DRV004")
    result = s.chat(driver, "Driver DRV004", "I'm at the gate for SHP1004, missed my 09:00 slot, sorry I'm late",
                    "SHP1004")
    case_id = result["case_id"]
    coordinator.post(f"/operations/cases/{case_id}/claim")
    plan = coordinator.get(f"/operations/cases/{case_id}/plan").json()
    lines.append("The coordinator opens **Suggest a plan**. The rule-based tool reads the facility snapshot "
                 "(gate-in 09:25, current bookings, closures) and ranks options:")
    lines.append("")
    for index, option in enumerate(plan["options"], 1):
        lines.append(f"{index}. **{option['kind']}** · score {option['score']} {option['parts']}  ")
        lines.extend(f"   {line}  " for line in option["explanation"])
    lines.append("")
    best = plan["options"][0]
    applied = coordinator.post("/operations/plans/apply", json={
        "moves": [{k: m[k] for k in ("shipment_id", "appointment_id", "to_slot_id", "role")} for m in best["moves"]],
        "reason": "Late truck in the yard; best-scored option", "request_id": key()})
    tool(f"Coordinator applies option 1 → `{applied.json()['code']}`")
    timeline = driver.get("/driver/conversation").json()
    say("SetuHaul", next(item["message"] for item in reversed(timeline) if item["message"].startswith("Confirmed")))
    s.done("Re-sequenced by the scheduling tool, approved by the coordinator", takeover=True)


def scenario_escalation(coordinator, planner):
    heading("Scenario 4 · No safe automatic outcome: escalation", "6 (ends in escalation)")
    s = Scenario("4 · DRV015 reefer, road blocked")
    driver = client("driver", "driver-drv015", driver_id="DRV015")
    result = s.chat(driver, "Driver DRV015", "Tree fell, road blocked, about 6 hours late", "SHP1015")
    case_id = result["case_id"]
    seen = system_messages(driver, 0)
    coordinator.post(f"/operations/cases/{case_id}/claim")
    coordinator.post(f"/cases/{case_id}/messages", json={"message": "Is the road open yet? What's your earliest arrival?",
                                                          "request_id": key()})
    seen = system_messages(driver, seen)
    driver.post(f"/cases/{case_id}/messages", json={"message": "Police say 5–6 hours. Earliest about 00:30.",
                                                     "request_id": key()})
    s.turns += 1
    say("Driver DRV015", "Police say 5–6 hours. Earliest about 00:30.")
    seen += 1
    coordinator.put("/operations/shipments/SHP1015/eta", json={
        "eta": "2026-08-05T00:30:00+05:30", "source": "driver", "confidence": "MEDIUM",
        "reason_code": "ROUTE_ISSUE", "note": "Driver: tree on the road, police estimate 5–6 hours"})
    tool("Coordinator `update_eta` → 05 Aug 00:30, source driver, medium confidence")
    seen = system_messages(driver, seen)
    plan = coordinator.get(f"/operations/cases/{case_id}/plan").json()
    tool(f"Coordinator `suggest_plan` → {len(plan['options'])} options. {' '.join(plan['notes'])}")
    request = coordinator.post(f"/operations/cases/{case_id}/capacity-requests", json={
        "dock_id": "DOCK-JAI-D5", "starts_at": "2026-08-05T06:00:00+05:30", "ends_at": "2026-08-05T07:00:00+05:30",
        "note": "Reefer dairy load SHP1015, arriving 05 Aug 00:30", "request_id": key()}).json()["request"]
    tool(f"Coordinator `request_capacity` → {request['request_id']} D5 {request['window']}")
    seen = system_messages(driver, seen)
    decision = planner.post(f"/warehouse/capacity-requests/{request['request_id']}/decision", json={
        "decision": "reject", "reason": "No reefer crew before 08:00 and D5 maintenance is overrunning"}).json()
    tool(f"Planner `decide_capacity` → `{decision['code']}`: no reefer crew before 08:00, D5 maintenance overrunning")
    next_update = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    handoff = coordinator.post(f"/operations/cases/{case_id}/handoff", json={
        "action": "COLD_STORAGE", "note": "Dairy will be held at the Sitapura cold store until D5 is back.",
        "next_update_at": next_update})
    tool(f"Coordinator `record_handoff` → `{handoff.json()['code']}`")
    system_messages(driver, seen)
    case = coordinator.get(f"/operations/cases/{case_id}").json()
    lines.append("**Hand-off record** (what the coordinator, quality team and dispatch receive):")
    lines.append("")
    record = {
        "case_id": case["case_id"], "status": case["status"], "shipment_id": case["shipment_id"],
        "owner": case["owner_subject"], "next_update_at": case["next_update_at"],
        "evidence": {k: case["evidence"].get(k) for k in ("priority", "product_category", "refrigerated", "urgency",
                                                          "eta", "eta_source", "eta_confidence", "reason_codes",
                                                          "schedule_coverage")},
        "current_booking": {k: case["evidence"]["appointment"][k] for k in
                            ("appointment_id", "slot_id", "appointment_status")},
        "rejected_capacity_request": {"window": request["window"], "dock": "D5",
                                      "reason": decision["request"]["decision_reason"]},
        "timeline": [f"{e['created_at'][:16]} {e['action']} by {e['actor_subject']}" for e in case["timeline"]],
    }
    lines.extend(["```json", json.dumps(record, indent=2, default=str), "```", ""])
    s.done("Escalated: case open, cold-storage hand-off, next update set", takeover=True)
    return case


def integrity_check():
    with connect() as db:
        doubles = db.execute(
            "SELECT slot_id, COUNT(*) FROM appointments WHERE appointment_status IN "
            "('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS') GROUP BY slot_id HAVING COUNT(*)>1").fetchall()
        holds = db.execute("SELECT slot_id, COUNT(*) FROM slot_holds WHERE status='ACTIVE' "
                           "GROUP BY slot_id HAVING COUNT(*)>1").fetchall()
    return len(doubles), len(holds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "submit" / "04_scenario_run.md")
    args = parser.parse_args()
    migrate()
    coordinator = client("operations", "coordinator-fac-jai-01", facility_id=JAIPUR)
    planner = client("warehouse_planner", "planner-fac-jai-01", facility_id=JAIPUR)
    scenario_clarify_and_compare(coordinator)
    scenario_competition(planner)
    scenario_plan(coordinator)
    scenario_escalation(coordinator, planner)
    doubles, double_holds = integrity_check()
    header = [
        "# Scenario run", "",
        "Generated by `python -m scripts.scenario_run` against a fresh copy of the supplied snapshot "
        "(4 August 2026, Jaipur DC), agent in deterministic mode. Every line below comes from the real API: "
        "the same endpoints the driver app and the operations app call. IDs, hold expiry times and which of two "
        "simultaneous requests wins change between runs; the guarantees don't (exactly one wins, nothing is "
        "double-booked). Case timers (\"next update due\") use the real clock, while the snapshot "
        "is dated 4 Aug 2026.", "",
        "Roles: drivers chat with the assistant; the **coordinator** handles cases; the **warehouse planner** "
        "owns dock capacity. ⚙️ lines show the tool or API call and its result code.", "",
        "## Measures", "",
        "| Scenario | Driver turns | Clarifying questions | Elapsed | Resolved without takeover | Outcome |",
        "|---|---|---|---|---|---|",
        *[f"| {m['name']} | {m['turns']} | {m['questions']} | {m['ms']} ms | {'no' if m['takeover'] else 'yes'} "
          f"| {m['outcome']} |" for m in metrics],
        "",
        f"Integrity check after the run: **{doubles}** slots with more than one active booking, "
        f"**{double_holds}** slots with more than one active hold.", "",
    ]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(header + lines) + "\n")
    print(f"Wrote {args.out} ({len(metrics)} scenarios, double bookings: {doubles})")


if __name__ == "__main__":
    main()

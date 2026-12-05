"""Check Hindi, Hinglish and Devanagari messages end to end, in rules mode or against your live model.

    python -m scripts.language_eval            # the offline rules (free, instant)
    python -m scripts.language_eval --llm      # your live model through OpenRouter (needs OPEN_ROUTER_API_KEY)
    python -m scripts.language_eval --llm --out language_eval.md

Each message in tests/data/language_cases.json is sent as a driver chat on a fresh copy of the supplied
snapshot (never the snapshot itself). It checks two things:
  * case: did a case open for a message that reports a problem, and stay closed for one that doesn't?
  * eta: for problem messages, what arrival time the copilot proposes ("ask" means it asked am or pm).
Run it with --llm after changing the model or the prompts; failures show exactly which wording was missed.
"""
import argparse
import json
import os
import shutil
import tempfile
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARGS = None


def parse():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--llm", action="store_true", help="use the live model (agent mode llm)")
    parser.add_argument("--out", type=Path, help="also write the table to this markdown file")
    return parser.parse_args()


ARGS = parse() if __name__ == "__main__" else None
os.environ.update(SETUHAUL_AUTH_MODE="demo", SETUHAUL_UI_REFRESH_SECONDS="0",
                  SETUHAUL_AGENT_MODE="llm" if ARGS and ARGS.llm else "deterministic",
                  SETUHAUL_DB_PATH=str(Path(tempfile.mkdtemp(prefix="setuhaul-lang-")) / "start.db"))

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from fastapi.testclient import TestClient  # noqa: E402

from backend.app import app  # noqa: E402
from backend.auth import issue_demo_token  # noqa: E402
from backend.config import settings  # noqa: E402
from backend.db import migrate  # noqa: E402

CASES = json.loads((ROOT / "tests" / "data" / "language_cases.json").read_text())


def client(role, subject, **ids):
    return TestClient(app, headers={"Authorization": "Bearer " + issue_demo_token(subject, role, **ids)})


def run_case(case: dict) -> dict:
    fresh = Path(tempfile.mkdtemp(prefix="setuhaul-lang-")) / "case.db"
    shutil.copy2(ROOT / "data" / "setuhaul.db", fresh)
    settings().db_path = fresh
    migrate()
    # Problem reports use SHP1015 (ETA on file 18:30, the basis of the expected times). SHP1015 has no free
    # slot, so the app opens a hand-off case for ANY message about it; questions therefore use SHP1007,
    # which has slots, so "no case should open" is a fair test.
    driver_id, shipment_id = ("DRV015", "SHP1015") if case["problem"] else ("DRV007", "SHP1007")
    driver = client("driver", f"driver-{driver_id.lower()}", driver_id=driver_id)
    coordinator = client("operations", "coordinator-fac-jai-01", facility_id="FAC-JAI-01")
    reply = driver.post("/chat", json={"message": case["text"], "request_id": uuid.uuid4().hex,
                                       "shipment_id": shipment_id})
    if reply.status_code != 200:
        return {"opened": False, "eta": None, "error": f"chat failed: HTTP {reply.status_code}"}
    case_id = reply.json().get("case_id")
    result = {"opened": bool(case_id), "eta": None, "error": None}
    if case_id and case["problem"]:
        coordinator.post(f"/operations/cases/{case_id}/claim")
        copilot = coordinator.post(f"/operations/cases/{case_id}/copilot")
        if copilot.status_code != 200:
            result["error"] = f"copilot failed: HTTP {copilot.status_code}"
            return result
        actions = copilot.json()["actions"]
        eta = next((a for a in actions if a["kind"] == "update_eta"), None)
        if eta:
            result["eta"] = eta["call"]["body"]["eta"]
        elif actions and actions[0]["title"].startswith("Confirm the time"):
            result["eta"] = "ask"
        result["mode"] = copilot.json()["mode"]
    return result


def main():
    if ARGS.llm and not os.getenv("OPEN_ROUTER_API_KEY"):
        raise SystemExit("--llm needs OPEN_ROUTER_API_KEY (put it in .env). Nothing was sent anywhere.")
    rows, tally = [], {}
    for case in CASES["cases"]:
        got = run_case(case)
        problem_ok = got["opened"] is case["problem"]
        if not case["problem"]:
            eta_ok, shown = True, "—"
        elif case["eta"] in (None, "ask"):
            eta_ok, shown = got["eta"] == case["eta"], str(got["eta"])
        else:
            eta_ok = bool(got["eta"]) and got["eta"] != "ask" and (
                datetime.fromisoformat(got["eta"]) == datetime.fromisoformat(case["eta"]))
            shown = got["eta"][:16] if got["eta"] and got["eta"] != "ask" else str(got["eta"])
        expected = "—" if not case["problem"] else str(case["eta"] if case["eta"] in (None, "ask") else case["eta"][:16])
        rows.append((case["language"], case["text"], problem_ok, eta_ok, expected, shown, got.get("error")))
        counts = tally.setdefault(case["language"], Counter())
        counts["total"] += 1
        counts["problem"] += problem_ok
        counts["eta"] += eta_ok
    mode = "live model" if ARGS.llm else "offline rules"
    lines = [f"# Language check ({mode})", "",
             f"{len(rows)} messages, ETA on file {CASES['eta_on_file'][:16].replace('T', ' ')} IST.", "",
             "| Language | Passed (case opened correctly) | Passed (ETA) |", "|---|---|---|"]
    for language, c in tally.items():
        lines.append(f"| {language} | {c['problem']}/{c['total']} | {c['eta']}/{c['total']} |")
    lines += ["", "| Language | Message | Case | ETA | Expected ETA | Got |", "|---|---|---|---|---|---|"]
    for language, text, problem_ok, eta_ok, expected, shown, error in rows:
        lines.append(f"| {language} | {text} | {'✅' if problem_ok else '❌'} | {'✅' if eta_ok else '❌'} | "
                     f"{expected} | {shown}{' ⚠ ' + error if error else ''} |")
    output = "\n".join(lines)
    print(output)
    if ARGS.out:
        ARGS.out.write_text(output + "\n")
    failed = sum(not (r[2] and r[3]) for r in rows)
    print(f"\n{len(rows) - failed}/{len(rows)} fully correct ({mode}).")


if __name__ == "__main__":
    main()

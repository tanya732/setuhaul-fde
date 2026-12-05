"""Driver concerns reach the coordinator, and each driver keeps one persistent conversation."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from langchain_core.messages import AIMessage

from backend import agent
from backend.config import SNAPSHOT_DB, settings
from backend.db import ProtectedDatabaseError, connect
from test_operations_cases import api


def coordinator():
    return api("operations", "coordinator-fac-jai-01", facility_id="FAC-JAI-01")


def say(client, message, shipment_id=None, request_id=None):
    body = {"message": message, "request_id": request_id or f"req-{abs(hash(message)) % 10**10:010d}"}
    if shipment_id:
        body["shipment_id"] = shipment_id
    response = client.post("/chat", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_reported_problem_reaches_the_coordinator_queue(scheduling_db):
    driver = api("driver", "driver-drv007", driver_id="DRV007")
    result = say(driver, "Tyre burst near Neemrana, around 2 hours late", "SHP1007")
    assert result["case_id"]
    assert "operations team" in result["answer"]
    assert "options, not bookings" in result["answer"]

    queue = coordinator().get("/operations/queue").json()
    item = next(item for item in queue if item["shipment_id"] == "SHP1007")
    assert item["case_id"] == result["case_id"]
    assert item["last_driver_message"] == "Tyre burst near Neemrana, around 2 hours late"

    # Later turns keep going to the assistant and are copied to the same case.
    follow_up = say(driver, "Which of those is the earliest?", "SHP1007")
    assert follow_up["case_id"] == result["case_id"]
    messages = coordinator().get(f"/cases/{result['case_id']}/messages").json()
    assert [m["message"] for m in messages if m["author_type"] == "driver"] == [
        "Tyre burst near Neemrana, around 2 hours late", "Which of those is the earliest?"]


def test_a_question_without_a_problem_opens_no_case(scheduling_db):
    driver = api("driver", "driver-drv010", driver_id="DRV010")
    result = say(driver, "What windows are open this evening?")
    assert "case_id" not in result or result["case_id"] is None
    assert "SHP1010" in result["answer"]
    assert coordinator().get("/operations/queue").json() == []


def test_driver_with_two_shipments_is_asked_which_one(scheduling_db):
    driver = api("driver", "driver-drv004", driver_id="DRV004")
    result = say(driver, "I'm running late")
    assert "Which one is this about?" in result["answer"]
    assert "SHP1004" in result["answer"] and "SHP1020" in result["answer"]
    assert result.get("case_id") is None


def test_history_is_kept_per_driver_across_sign_ins(scheduling_db):
    first = api("driver", "driver-drv007", driver_id="DRV007")
    say(first, "Stuck in traffic at Behror", "SHP1007")
    # A later sign-in with a different token subject still sees the same conversation.
    later = api("driver", "phone-otp-7", driver_id="DRV007")
    timeline = later.get("/driver/conversation").json()
    assert timeline[0] == {**timeline[0], "author": "driver", "message": "Stuck in traffic at Behror"}
    assert any(item["author"] == "assistant" for item in timeline)
    # Mirrored copies of chat turns are not shown twice.
    assert [item["message"] for item in timeline].count("Stuck in traffic at Behror") == 1

    other = api("driver", "driver-drv010", driver_id="DRV010")
    assert other.get("/driver/conversation").json() == []
    assert coordinator().get("/driver/conversation").status_code == 403


def test_coordinator_reply_and_resolution_reach_the_driver(scheduling_db):
    driver = api("driver", "driver-drv007", driver_id="DRV007")
    case_id = say(driver, "Engine breakdown, waiting for a mechanic", "SHP1007")["case_id"]
    ops = coordinator()
    assert ops.post(f"/operations/cases/{case_id}/claim").status_code == 200
    assert ops.post(f"/cases/{case_id}/messages",
                    json={"message": "Call me when it's fixed.", "request_id": "ops-reply-001"}).status_code == 200
    assert ops.post(f"/operations/cases/{case_id}/resolve", json={"reason": " "}).status_code == 422
    assert ops.post(f"/operations/cases/{case_id}/resolve",
                    json={"reason": "Driver will rebook after repair"}).json()["status"] == "RESOLVED"
    assert ops.post(f"/operations/cases/{case_id}/resolve", json={"reason": "again"}).status_code == 409

    timeline = driver.get("/driver/conversation").json()
    authors = [item["author"] for item in timeline]
    assert "coordinator" in authors
    assert timeline[-1]["message"].startswith("Operations closed this case")
    assert ops.get("/operations/queue").json() == []


def test_driver_self_booking_resolves_the_case(scheduling_db):
    driver = api("driver", "driver-drv007", driver_id="DRV007")
    case_id = say(driver, "Running late after a puncture", "SHP1016")["case_id"]
    slot = driver.get("/shipments/SHP1016/slots").json()["options"][0]["slot_id"]
    hold = driver.post("/holds", json={"shipment_id": "SHP1016", "slot_id": slot,
                                       "idempotency_key": "self-book-hold-001"}).json()["hold"]
    confirmed = driver.post("/confirmations", json={"hold_id": hold["hold_id"],
                                                    "idempotency_key": "self-book-confirm-001"}).json()
    assert confirmed["code"] == "CONFIRMED"
    assert confirmed["resolved_case_id"] == case_id
    assert coordinator().get("/operations/queue").json() == []


def test_llm_mode_reports_the_problem_through_a_tool(scheduling_db, monkeypatch):
    replies = iter([
        AIMessage(content="", tool_calls=[{"name": "report_problem", "id": "call-1", "args": {
            "shipment_id": "SHP1007", "summary": "Tyre burst near Neemrana, about 90 minutes late"}}]),
        AIMessage(content="I've told operations. How long until the tyre is fixed?"),
    ])

    class FakeModel:
        def bind_tools(self, tools):
            assert "report_problem" in {t.name for t in tools}
            return self

        def invoke(self, messages):
            assert "SHP1007 selected" in messages[0].content
            return next(replies)

    monkeypatch.setattr(settings(), "agent_mode", "llm")
    monkeypatch.setattr(agent, "model", lambda: FakeModel())
    driver = api("driver", "driver-drv007", driver_id="DRV007")
    result = say(driver, "tyre gone near neemrana, 90 min late", "SHP1007")
    assert result["case_id"]
    messages = coordinator().get(f"/cases/{result['case_id']}/messages").json()
    assert any(m["message"] == "Driver report: Tyre burst near Neemrana, about 90 minutes late" for m in messages)


def test_driver_chat_requests_capacity_once_and_leaves_a_declined_case_for_operations(scheduling_db):
    driver = api("driver", "driver-drv015", driver_id="DRV015")
    planner = api("warehouse_planner", "planner-fac-jai-01", facility_id="FAC-JAI-01")
    ops = coordinator()
    reported = say(driver, "Road blocked, about 6 hours late", "SHP1015")
    case_id = reported["case_id"]
    pending_url = "/warehouse/capacity-requests"
    assert "earliest you can realistically arrive" in reported["answer"]
    assert planner.get(pending_url).json() == []

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(say, driver, "Earliest arrival 00:30", "SHP1015", f"arrival-tap-{i}")
                   for i in range(2)]
        searches = [future.result()["steps"][-1]["result"] for future in futures]
    assert len({result["capacity_request"]["request_id"] for result in searches}) == 1
    assert sum("eta_saved" in result for result in searches) == 1
    replay = say(driver, "Earliest arrival 00:30", "SHP1015", "arrival-tap-0")
    assert replay["case_id"] == case_id

    request, = planner.get(pending_url).json()
    assert (request["requested_by"], request["status"], request["window"]) == (
        "setuhaul", "PENDING", "05 Aug, 06:00–07:00 IST")
    assert request["dock_id"] == "DOCK-JAI-D5"
    assert ops.get(f"/operations/cases/{case_id}").json()["owner_subject"] is None
    assert ops.get("/operations/shipments/SHP1015/board").json()["fits"] == []
    timeline = driver.get("/driver/conversation").json()
    assert sum("asked the warehouse for an extra slot" in item["message"] for item in timeline) == 1

    rejected = planner.post(f'{pending_url}/{request["request_id"]}/decision', json={
        "decision": "reject", "reason": "No reefer crew available"})
    assert rejected.json()["code"] == "REJECTED"
    copilot = ops.post(f"/operations/cases/{case_id}/copilot").json()
    assert "handoff" in {step["kind"] for step in copilot["actions"]}
    assert "request_capacity" not in {step["kind"] for step in copilot["actions"]}
    say(driver, "Earliest arrival 01:00", "SHP1015")
    assert len(planner.get(pending_url).json()) == 1
    assert ops.get("/operations/queue").json()[0]["planner_status"] == "REJECTED"
    with connect() as db:
        assert db.execute("SELECT appointment_id FROM appointments WHERE shipment_id='SHP1015' AND is_current=1"
                          ).fetchone()[0] == "APT1015A"


def test_driver_chat_reuses_existing_slots_after_saving_arrival(scheduling_db):
    driver = api("driver", "driver-drv007", driver_id="DRV007")
    result = say(driver, "Traffic delay. Earliest arrival: 12:30.", "SHP1007")
    search = result["steps"][-1]["result"]
    assert search["eta_saved"]["eta"] == "2026-08-04T12:30:00+05:30"
    assert search["code"] == "OK"
    assert all(option["slot_start_ts"] >= search["eta_saved"]["eta"] for option in search["options"])
    assert "capacity_request" not in search
    with connect() as db:
        assert db.execute("SELECT COUNT(*) FROM capacity_requests").fetchone()[0] == 0


def test_driver_chat_requests_only_the_window_the_driver_chooses(scheduling_db):
    driver = api("driver", "driver-drv015", driver_id="DRV015")
    planner = api("warehouse_planner", "planner-fac-jai-01", facility_id="FAC-JAI-01")
    say(driver, "Can I get a slot at 8:30 pm today?", "SHP1015")
    arrival = say(driver, "Earliest arrival 6:30 pm", "SHP1015")["steps"][-1]["result"]
    assert arrival["eta_saved"]["eta"] == "2026-08-04T18:30:00+05:30"
    assert arrival["requested_slot"] == "04 Aug, 20:30 IST"
    assert "capacity_request" not in arrival
    assert planner.get("/warehouse/capacity-requests").json() == []

    turn = say(driver, "6:30 am tomorrow works for me", "SHP1015")["steps"][-1]["result"]
    assert "eta_saved" not in turn
    assert turn["capacity_request"]["window"] == "05 Aug, 06:30–07:30 IST"
    request, = planner.get("/warehouse/capacity-requests").json()
    assert request["requested_by"] == "setuhaul"
    assert "ETA on file 04 Aug, 18:30 IST" in request["note"]


def test_claimed_case_saves_driver_eta_and_checks_tomorrows_schedule(scheduling_db):
    driver = api("driver", "driver-drv013", driver_id="DRV013")
    ops = coordinator()
    planner = api("warehouse_planner", "planner-fac-jai-01", facility_id="FAC-JAI-01")
    reported = say(driver, "anything after 7, stuck in traffic.. there is a strike", "SHP1013")
    assert ops.post(f'/operations/cases/{reported["case_id"]}/claim').status_code == 200

    reply = say(driver, "Earliest arrival 07:10", "SHP1013")
    assert reply["steps"][-1]["result"]["eta_saved"]["eta"] == "2026-08-05T07:10:00+05:30"
    missing = say(driver, "okay then tomorrow ?", "SHP1013")
    assert "hasn’t published receiving windows for 05 Aug" in missing["answer"]
    assert "coordinator can check capacity" in missing["answer"]
    assert planner.get("/warehouse/capacity-requests").json() == []

    published = planner.post("/warehouse/facilities/FAC-JAI-01/days/2026-08-05/publish")
    assert published.status_code == 200
    result = say(driver, "Can you check tomorrow again?", "SHP1013")["steps"][-1]["result"]
    assert result["searched_date"] == "2026-08-05" and result["options"]
    assert all(slot["slot_start_ts"].startswith("2026-08-05") for slot in result["options"])


def test_demo_case_deadline_uses_the_august_clock(scheduling_db, monkeypatch):
    monkeypatch.setattr(settings(), "demo_start", "2026-08-04T16:00:00+05:30")
    driver = api("driver", "driver-drv013", driver_id="DRV013")
    result = say(driver, "anything after 7, stuck in traffic.. there is a strike", "SHP1013")
    deadline_text = driver.get("/driver/conversation").json()
    assert any("Next update due 04 Aug, 17:00 IST" in message["message"] for message in deadline_text)
    case_id = result["case_id"]
    ops = coordinator()
    assert ops.post(f"/operations/cases/{case_id}/claim").status_code == 200
    response = ops.post(f"/operations/cases/{case_id}/handoff", json={
        "action": "COLD_STORAGE", "note": "Cold storage requested.", "next_update_at": "2026-08-04T18:00:00+05:30"})
    assert response.status_code == 200
    assert any("Next update by 04 Aug, 18:00 IST" in message["message"]
               for message in driver.get("/driver/conversation").json())


def test_pasted_window_and_booking_question_report_the_exact_slot(scheduling_db):
    driver = api("driver", "driver-drv013", driver_id="DRV013")
    say(driver, "Anything after 7, road blocked because of a strike", "SHP1013")
    result = say(driver, "Earliest arrival 19:30", "SHP1013")
    slot = result["steps"][-1]["result"]["options"][0]
    window = "04 Aug, 20:00–21:00 IST · Dock D1"
    response = say(driver, window, "SHP1013")
    assert [step["tool"] for step in response["steps"]] == ["receiving_window_status"]
    assert "haven’t booked or held it" in response["answer"]
    question = f"see {window} - is this boked ?"
    assert say(driver, question, "SHP1013")["steps"][-1]["result"]["code"] == "AVAILABLE"

    response = driver.post("/holds", json={
        "shipment_id": "SHP1013", "slot_id": slot["slot_id"], "idempotency_key": "drv013-select-001"})
    assert response.json()["code"] == "HELD"
    held = say(driver, question, "SHP1013", "drv013-status-after-hold")
    assert held["steps"][-1]["result"]["code"] == "HELD"
    assert "temporarily held for you" in held["answer"]


def test_availability_followup_distinguishes_pending_capacity_from_an_open_slot(scheduling_db):
    driver = api("driver", "driver-drv013", driver_id="DRV013")
    planner = api("warehouse_planner", "planner-fac-jai-01", facility_id="FAC-JAI-01")
    say(driver, "Anything after 7, road blocked because of a strike", "SHP1013")
    eta = say(driver, "Earliest arrival 06:30", "SHP1013")
    capacity = eta["steps"][-1]["result"]["capacity_request"]
    assert "awaiting approval" in eta["answer"]

    reply = say(driver, "which window is available?", "SHP1013")
    assert capacity["window"] in reply["answer"] and "awaiting approval" in reply["answer"]
    assert reply["steps"][-1]["result"]["options"] == []

    request_id = capacity["request_id"]
    decision = planner.post(f"/warehouse/capacity-requests/{request_id}/decision", json={
        "decision": "approve", "reason": "Crew available"})
    assert decision.status_code == 200
    fresh = say(driver, "which window is available?", "SHP1013", "availability-after-approval")
    assert capacity["window"] in fresh["answer"]
    assert "awaiting approval" not in fresh["answer"]
    assert decision.json()["slot_id"] in {slot["slot_id"] for slot in fresh["steps"][-1]["result"]["options"]}


@pytest.mark.parametrize(("message", "expected"), [
    ("ETA is 6:30pm", "2026-08-04T18:30:00+05:30"),
    ("Earliest arrival 07:00 pm", "2026-08-04T19:00:00+05:30"),
    ("Earliest arrival 9pm ?", "2026-08-04T21:00:00+05:30"),
    ("Earliest arrival 12:00 am", "2026-08-05T00:00:00+05:30"),
    ("Earliest arrival 12 pm", "2026-08-04T12:00:00+05:30"),
])
def test_driver_chat_accepts_am_and_pm_arrival_times(scheduling_db, message, expected):
    driver = api("driver", "driver-drv013", driver_id="DRV013")
    say(driver, "Road blocked because of a strike", "SHP1013")
    reply = say(driver, message, "SHP1013")
    search = reply["steps"][-1]["result"]
    assert search["eta_saved"]["eta"] == expected
    assert not search.get("needs_arrival")


def test_llm_slot_search_can_raise_capacity_without_a_coordinator(scheduling_db, monkeypatch):
    driver = api("driver", "driver-drv015", driver_id="DRV015")
    say(driver, "Road blocked, about 6 hours late", "SHP1015")
    replies = iter([
        AIMessage(content="", tool_calls=[{"name": "find_feasible_slots", "id": "look-up", "args": {
            "shipment_id": "SHP1015"}}]),
        AIMessage(content="The warehouse has been asked for a slot."),
    ])

    class FakeModel:
        def bind_tools(self, tools):
            return self

        def invoke(self, messages):
            return next(replies)

    monkeypatch.setattr(settings(), "agent_mode", "llm")
    monkeypatch.setattr(agent, "model", FakeModel)
    result = say(driver, "Earliest arrival 00:30", "SHP1015")
    assert result["steps"][0]["result"]["capacity_request"]["status"] == "PENDING"
    assert coordinator().get("/operations/queue").json()[0]["owner_subject"] is None


def test_supplied_snapshot_cannot_be_opened_for_writing():
    with pytest.raises(ProtectedDatabaseError):
        connect(SNAPSHOT_DB)


def test_problem_described_before_naming_the_shipment_is_still_reported(scheduling_db):
    driver = api("driver", "driver-drv004", driver_id="DRV004")
    first = say(driver, "Stuck in traffic near Kotputli, running late")
    assert "Which one is this about?" in first["answer"] and not first.get("case_id")
    second = say(driver, "It's SHP1020", "SHP1020")
    assert second["case_id"]
    messages = coordinator().get(f"/cases/{second['case_id']}/messages").json()
    assert any(m["message"] == "Driver report: Stuck in traffic near Kotputli, running late" for m in messages)

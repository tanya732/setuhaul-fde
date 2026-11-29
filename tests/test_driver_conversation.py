"""Driver concerns reach the coordinator, and each driver keeps one persistent conversation."""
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

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from backend.db import connect
from backend.notifications import send_due_notifications
from scripts.seed_disruption_demo import CRITICAL, FACILITY, FLEXIBLE, LATER, RESERVED, URGENT, seed_disruption
from test_operations_cases import api




def current_slot(shipment_id):
    with connect() as db:
        return db.execute(
            "SELECT slot_id FROM appointments WHERE shipment_id=? AND is_current=1",
            (shipment_id,),
        ).fetchone()[0]


@pytest.fixture
def disruption(scheduling_db):
    coordinator = api("operations", "coordinator-fac-jai-01", facility_id=FACILITY)
    seed_disruption(coordinator)
    return coordinator


def open_proposal():
    driver = api("driver", "driver-drv013", driver_id="DRV013")
    chat = driver.post("/chat", json={"message": f"{URGENT} delayed by flooding",
                                    "request_id": "flood-report-001", "session_id": "flood-session-001"})
    assert chat.status_code == 200, chat.text
    case_id = chat.json()["case_id"]
    proposal = driver.post(f"/cases/{case_id}/proposals", json={}).json()
    assert proposal["status"] == "PENDING", proposal
    return driver, case_id, proposal["proposal_id"]


def decision_route(proposal_id):
    return f"/operations/approvals/{proposal_id}/decision"


def test_multiday_disruption_with_inbox_and_driver_chat(disruption):
    coordinator = disruption
    driver, case_id, proposal_id = open_proposal()
    retry = driver.post(f"/cases/{case_id}/proposals", json={}).json()
    assert retry["proposal_id"] == proposal_id
    assert current_slot(FLEXIBLE) == RESERVED
    assert driver.get(f"/operations/approvals/{proposal_id}").status_code == 403

    jobs = []
    now = datetime.now(timezone.utc)
    assert send_due_notifications(now, jobs.append) == 1
    assert jobs[0]["channel"] == "simulated"
    assert send_due_notifications(now, jobs.append) == 0

    def request_api(method, url, **kwargs):
        kwargs.pop("timeout", None)
        return coordinator.request(method, httpx.URL(url).raw_path.decode(), **kwargs)

    with patch("httpx.request", request_api):
        inbox = AppTest.from_file("../frontend/coordinator.py")
        inbox.session_state["token"] = coordinator.headers["Authorization"].removeprefix("Bearer ")
        inbox.run()
        assert not inbox.exception and not inbox.error
        def click(label):
            next(button for button in inbox.button if button.label == label).click().run()
            assert not inbox.exception and not inbox.error
        click("Claim case")
        next(field for field in inbox.text_area if field.label == "Message to driver").set_value("Can you confirm the ETA?")
        click("Send reply")

        messages = f"/cases/{case_id}/messages"
        assert driver.get(messages).json()[-1]["author_type"] == "coordinator"
        assert driver.post(messages, json={"message": "ETA confirmed with dispatch.",
                                          "request_id": "driver-confirm-001"}).status_code == 200
        inbox.run()
        next(field for field in inbox.text_area if field.label == "Decision reason").set_value("Both deadlines verified")
        click("Approve change")

    assert (current_slot(URGENT), current_slot(FLEXIBLE)) == (RESERVED, LATER)
    assert "confirmed" in driver.get(messages).json()[-1]["message"]
    flexible = api("driver", "driver-drv001", driver_id="DRV001")
    flex_case = flexible.get(f"/shipments/{FLEXIBLE}/cases").json()[0]["case_id"]
    assert driver.get(f"/cases/{flex_case}/messages").status_code == 403

    critical = api("driver", "driver-drv015", driver_id="DRV015")
    critical_case = critical.post(f"/shipments/{CRITICAL}/cases").json()
    assert critical.post(f'/cases/{critical_case["case_id"]}/proposals', json={}).json()["code"] == "NO_SAFE_MOVE"
    assert critical_case["status"] == "OPEN"
    with connect() as db:
        assert db.execute("SELECT count(DISTINCT incident_id) FROM operations_cases WHERE incident_id IS NOT NULL").fetchone()[0] == 1
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_stale_proposal_leaves_reservation_untouched(disruption):
    _, _, proposal_id = open_proposal()
    result = disruption.post(f"/operations/facilities/{FACILITY}/closures", json={
        "scope": "dock", "dock_id": "DOCK-JAI-D1", "starts_at": "2026-08-06T12:00:00+05:30",
        "reason": "Power failed after proposal",
    })
    assert result.status_code == 200
    result = disruption.post(decision_route(proposal_id), json={
        "decision": "approve", "reason": "Approve reviewed plan", "request_id": "test-approval-001",
    })
    assert result.json()["status"] == "STALE"
    assert current_slot(FLEXIBLE) == RESERVED


def test_failed_second_insert_rolls_back_and_concurrent_decisions_have_one_winner(disruption):
    _, _, proposal_id = open_proposal()
    original = current_slot(URGENT)
    with connect() as db:
        db.executescript("""
        CREATE TRIGGER simulate_second_insert_failure BEFORE INSERT ON appointments
        WHEN new.shipment_id='SHP1013' AND new.booking_source='SCHEDULING_TOOL'
        BEGIN SELECT RAISE(ABORT, 'test failure'); END;
        """)
    def approve(index):
        client = api("operations", f"coordinator-{index}", facility_id=FACILITY)
        return client.post(decision_route(proposal_id), json={
            "decision": "approve", "reason": "Verified", "request_id": f"test-decision-{index}",
        })
    assert approve(0).status_code == 409
    assert (current_slot(URGENT), current_slot(FLEXIBLE)) == (original, RESERVED)
    assert disruption.get(f"/operations/approvals/{proposal_id}").json()["status"] == "PENDING"
    with connect() as db:
        db.execute("DROP TRIGGER simulate_second_insert_failure")
    with ThreadPoolExecutor(max_workers=2) as pool:
        decisions = list(pool.map(approve, [1, 2]))
    assert sorted(result.status_code for result in decisions) == [200, 409]
    assert (current_slot(URGENT), current_slot(FLEXIBLE)) == (RESERVED, LATER)


def test_notification_retry_preserves_request_and_booking(disruption):
    _, _, proposal_id = open_proposal()
    now = datetime.now(timezone.utc)

    def unavailable(job):
        raise TimeoutError("test transport timeout")

    assert send_due_notifications(now, unavailable) == 1
    assert send_due_notifications(now, unavailable) == 0
    queues = disruption.get("/operations/approvals", params={"status": "PENDING"}).json()
    assert queues[0]["proposal_id"] == proposal_id
    assert queues[0]["notification_status"] == "RETRY"
    assert current_slot(FLEXIBLE) == RESERVED
    sent = []
    assert send_due_notifications(now + timedelta(minutes=2), sent.append) == 1
    detail = disruption.get(f"/operations/approvals/{proposal_id}").json()
    assert detail["notifications"] == [{"channel": "simulated", "status": "SENT",
                                        "attempts": 2, "last_error": None}]


def test_driver_can_open_case_and_request_review_in_streamlit(disruption):
    driver = api("driver", "driver-drv013", driver_id="DRV013")

    def request_api(method, url, **kwargs):
        kwargs.pop("timeout", None)
        return driver.request(method, httpx.URL(url).raw_path.decode(), **kwargs)

    with patch("httpx.request", request_api):
        ui = AppTest.from_file("../frontend/app.py")
        ui.session_state["token"] = driver.headers["Authorization"].removeprefix("Bearer ")
        ui.session_state["driver"] = "DRV013"
        ui.session_state["session_id"] = "driver-ui-session"
        ui.run()
        for label in ("Find later slots", "Ask operations to review"):
            next(button for button in ui.button if button.label == label).click().run()
            assert not ui.exception and not ui.error
        assert any("awaiting coordinator approval" in warning.value for warning in ui.warning)
        ui.chat_input[0].set_value("Dispatch verified the delay.").run()
        assert any(item.value == "Dispatch verified the delay." for item in ui.markdown)
        assert len(disruption.get("/operations/approvals").json()) == 1


def test_approval_alert_email_uses_scoped_inbox_link(monkeypatch):
    from backend.config import settings
    from backend.notifications import send_alert

    config = settings()
    monkeypatch.setattr(config, "smtp_host", "smtp.example.test")
    monkeypatch.setattr(config, "smtp_sender", "setuhaul@example.test")
    monkeypatch.setattr(config, "coordinator_url", "https://ops.example.test/inbox")
    with patch("backend.notifications.smtplib.SMTP") as smtp:
        send_alert({"channel": "email", "recipient": "coordinator@example.test",
                    "proposal_id": "APR-001", "job_id": "JOB-001",
                    "urgency": "urgent", "expires_at": "2026-08-06T12:00:00+05:30"})
        client = smtp.return_value.__enter__.return_value
        client.starttls.assert_called_once()
        message = client.send_message.call_args.args[0]
        assert message["To"] == "coordinator@example.test"
        assert message["Message-ID"] == "<JOB-001@setuhaul>"
        assert "https://ops.example.test/inbox?proposal=APR-001" in message.get_content()
        assert "SHP1013" not in message.get_content()


def test_rejection_is_idempotent_and_cross_facility_cannot_decide(disruption):
    _, _, proposal_id = open_proposal()
    body = {"decision": "reject", "reason": "Keep existing commitments", "request_id": "reject-demo-001"}
    outsider = api("operations", "coordinator-ggn", facility_id="FAC-GGN-01")
    planner = api("warehouse_planner", "planner-jai", facility_id=FACILITY)
    assert outsider.post(decision_route(proposal_id), json=body).status_code == 403
    assert planner.post(decision_route(proposal_id), json=body).status_code == 403
    result = disruption.post(decision_route(proposal_id), json=body)
    assert result.json()["status"] == "REJECTED"
    assert disruption.post(decision_route(proposal_id), json=body).json() == result.json()
    assert current_slot(FLEXIBLE) == RESERVED


@pytest.mark.parametrize("restriction", ["locked", "deadline", "equal_urgency"])
def test_lower_urgency_move_must_remain_safe(disruption, restriction):
    with connect() as db:
        if restriction == "locked":
            db.execute(
                "INSERT INTO appointment_locks SELECT appointment_id,'warehouse','Protected' FROM appointments "
                "WHERE shipment_id=? AND is_current=1", (FLEXIBLE,),
            )
        elif restriction == "deadline":
            db.execute("UPDATE shipment_scheduling_policy SET latest_unload_by=? WHERE shipment_id=?",
                       ("2026-08-06T16:00:00+05:30", FLEXIBLE))
        else:
            db.execute("UPDATE shipment_scheduling_policy SET urgency='urgent' WHERE shipment_id=?", (FLEXIBLE,))
    driver = api("driver", "driver-drv013", driver_id="DRV013")
    case_id = driver.post(f"/shipments/{URGENT}/cases").json()["case_id"]
    assert driver.post(f"/cases/{case_id}/proposals", json={}).json()["code"] == "NO_SAFE_MOVE"
    assert current_slot(FLEXIBLE) == RESERVED


def test_two_proposals_competing_for_one_slot_commit_only_once(disruption):
    _, _, first = open_proposal()
    another = api("driver", "driver-drv007", driver_id="DRV007")
    response = disruption.put("/operations/shipments/SHP1007/policy", json={
        "urgency": "emergency", "cargo_tags": ["export"],
        "latest_unload_by": "2026-08-06T14:00:00+05:30", "deadline_source": "Dispatch",
        "verified_eta": "2026-08-05T12:00:00+05:30", "reason": "Verified port cutoff",
    })
    assert response.status_code == 200
    case = another.post("/shipments/SHP1007/cases").json()
    second = another.post(f'/cases/{case["case_id"]}/proposals', json={}).json()["proposal_id"]

    def approve(proposal_id):
        client = api("operations", "reviewer", facility_id=FACILITY)
        return client.post(decision_route(proposal_id), json={
            "decision": "approve", "reason": "Both shipments meet the deadline",
            "request_id": f"compete-{proposal_id}",
        }).json()["status"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(approve, [first, second])) == ["COMMITTED", "STALE"]
    with connect() as db:
        assert db.execute("SELECT count(*) FROM appointments WHERE slot_id=? AND is_current=1",
                          (RESERVED,)).fetchone()[0] == 1


def test_published_capacity_is_distinguished_from_unverified_schedule(disruption):
    _, case_id, _ = open_proposal()
    evidence = disruption.get(f"/operations/cases/{case_id}").json()["evidence"]
    assert evidence["schedule_coverage"] == "NO_FEASIBLE_PUBLISHED_CAPACITY"
    with connect() as db:
        db.execute("DELETE FROM facility_schedule_coverage WHERE local_date='2026-08-06'")
    critical = api("driver", "driver-drv015", driver_id="DRV015")
    case_id = critical.post(f"/shipments/{CRITICAL}/cases").json()["case_id"]
    evidence = disruption.get(f"/operations/cases/{case_id}").json()["evidence"]
    assert evidence["schedule_coverage"] == "SCHEDULE_UNVERIFIED"


def test_expired_notification_lease_is_recovered(disruption):
    _, _, proposal_id = open_proposal()
    now = datetime.now(timezone.utc)
    with connect() as db:
        db.execute(
            "UPDATE approval_notifications SET status='SENDING',attempts=1,lease_token='old-worker',lease_until=? "
            "WHERE proposal_id=?", ((now - timedelta(seconds=1)).isoformat(), proposal_id),
        )
    sent = []
    assert send_due_notifications(now, sent.append) == 1
    assert sent[0]["proposal_id"] == proposal_id
    assert send_due_notifications(now, sent.append) == 0

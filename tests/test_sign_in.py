from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from backend.app import app
from backend.auth import issue_demo_token


def test_driver_sign_in_and_sign_out(scheduling_db):
    client = TestClient(app)

    def send(method, url, **kwargs):
        kwargs.pop("timeout", None)
        return client.request(method, httpx.URL(url).raw_path.decode(), **kwargs)

    with patch("httpx.request", send):
        ui = AppTest.from_file("../frontend/app.py").run()
        assert ui.header[0].value == "Driver sign-in"
        assert not ui.chat_input
        ui.selectbox[0].set_value("DRV015")
        ui.button[0].click().run()
        assert not ui.exception and not ui.error
        assert ui.selectbox[0].value == "SHP1015"
        assert ui.chat_input
        next(button for button in ui.button if button.label == "Sign out").click().run()
        assert ui.header[0].value == "Driver sign-in"
        assert not ui.chat_input

    token = issue_demo_token("driver-drv015", "driver", driver_id="DRV015")
    result = client.get("/shipments/SHP1015/cases", headers={"Authorization": f"Bearer {token}"})
    assert result.status_code == 200
    assert result.json() == []


def test_coordinator_sign_in_rejects_driver_token(scheduling_db):
    client = TestClient(app)

    def send(method, url, **kwargs):
        kwargs.pop("timeout", None)
        return client.request(method, httpx.URL(url).raw_path.decode(), **kwargs)

    with patch("httpx.request", send):
        ui = AppTest.from_file("../frontend/coordinator.py").run()
        assert ui.header[0].value == "Coordinator sign-in"
        ui.radio[0].set_value("Access token").run()
        ui.text_input[0].set_value(issue_demo_token("driver-drv015", "driver", driver_id="DRV015"))
        ui.button[0].click().run()
        assert "coordinator account" in ui.error[0].value
        assert not ui.title

        ui.radio[0].set_value("Demo account").run()
        next(button for button in ui.button if button.label == "Sign in").click().run()
        assert not ui.exception and not ui.error
        assert ui.title[0].value == "Operations inbox"


def test_older_backend_prompts_restart_instead_of_asking_for_token():
    with patch("frontend.sign_in.request", return_value={"status": "healthy", "agent_mode": "deterministic"}):
        ui = AppTest.from_file("../frontend/app.py").run()
        assert "Restart it from this project" in ui.error[0].value
        assert not ui.text_input

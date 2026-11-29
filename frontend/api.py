import logging
import os
import time
import uuid
from datetime import datetime

from pathlib import Path

import httpx
import streamlit as st
from dotenv import load_dotenv


load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
API = os.getenv("SETUHAUL_API_URL", "http://127.0.0.1:8080").rstrip("/")
log = logging.getLogger("setuhaul.frontend")


class RequestError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def operating_now(tz):
    stamp = request("GET", "/health").get("operating_now")
    return datetime.fromisoformat(stamp).astimezone(tz) if stamp else datetime.now(tz)


def request(method, path, *, token=None, **kwargs):
    trace_id = uuid.uuid4().hex
    headers = {"X-Trace-Id": trace_id}
    token = token or st.session_state.get("token")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    started = time.perf_counter()
    status = None
    try:
        response = httpx.request(method, f"{API}{path}", headers=headers, timeout=30, **kwargs)
        status = response.status_code
        response.raise_for_status()
        return response.json()
    except httpx.RequestError:
        message = "Could not reach the SetuHaul API. Check that FastAPI is running, then retry."
    except httpx.HTTPStatusError:
        detail = response.json().get("detail") if response.headers.get("content-type", "").startswith("application/json") else None
        # Rule-engine refusals come back as data with plain-language reasons, not as errors.
        if status in {409, 422} and isinstance(detail, dict) and detail.get("code"):
            return detail
        if status == 401:
            message = "This access token is missing, invalid, or expired."
        elif status == 404 and detail == "Not Found" and (
            path in {"/shipments", "/auth/me"} or
            (path.startswith("/shipments/") and path.endswith("/cases"))
        ):
            message = (
                "The API is missing this route (HTTP 404). Restart FastAPI from this "
                "project and check the API docs for the route."
            )
        else:
            message = detail if isinstance(detail, str) else f"The SetuHaul API returned HTTP {status}."
    except ValueError:
        message = "The SetuHaul API returned an unreadable response."
    log.warning(
        "api.request_failed trace_id=%s method=%s path=%s status=%s duration_ms=%.1f",
        trace_id, method, path, status, (time.perf_counter() - started) * 1000,
    )
    raise RequestError(f"{message} ({method} {path} · trace {trace_id})", status)

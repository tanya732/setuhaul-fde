import logging
import time
from datetime import datetime, timezone
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request

from .agent import respond
from .auth import PrincipalDep, issue_demo_token
from .config import settings
from .cases import add_message, bind_conversation, get_or_create_case
from .db import migrate, write_transaction
from .models import ChatRequest, ConfirmRequest, DemoTokenRequest, HoldRequest
from .observability import event, new_trace_id
from .operations_api import link_case, router as operations_router
from .scheduling_store import load_snapshot
from .tools import active_shipments, confirm_hold, find_feasible_slots, hold_slot, release_hold


logging.basicConfig(level=logging.INFO, format="%(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    migrate()
    yield


app = FastAPI(title="SetuHaul Driver Exception API", version="1.0.0", lifespan=lifespan)
app.include_router(operations_router)


@app.middleware("http")
async def trace_requests(request: Request, call_next):
    trace_id = request.headers.get("X-Trace-Id") or new_trace_id()
    request.state.trace_id = trace_id
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:
        event("http.request_error", trace_id, method=request.method, path=request.url.path,
              status=500, error_type=type(exc).__name__,
              duration_ms=round((time.perf_counter() - started) * 1000, 2))
        raise
    response.headers["X-Trace-Id"] = trace_id
    route = request.scope.get("route")
    event("http.request", trace_id, method=request.method, path=request.url.path,
          route=getattr(route, "path", None), status=response.status_code,
          duration_ms=round((time.perf_counter() - started) * 1000, 2))
    return response


@app.get("/health")
def health():
    return {"status": "healthy", "agent_mode": settings().agent_mode,
            "demo_sign_in": settings().auth_mode == "demo"}


@app.get("/auth/me")
def current_account(principal: PrincipalDep):
    return {"subject": principal.subject, "role": principal.role,
            "driver_id": principal.driver_id, "facility_id": principal.facility_id}


@app.post("/dev/token")
def demo_token(body: DemoTokenRequest):
    if settings().auth_mode != "demo":
        raise HTTPException(404, "Not available")
    return {"access_token": issue_demo_token(body.subject, body.role,
                                              body.driver_id, body.facility_id),
            "token_type": "bearer"}


@app.post("/chat")
def chat(body: ChatRequest, principal: PrincipalDep, request: Request):
    with write_transaction() as db:
        bind_conversation(db, body.session_id, principal)
    result = respond(body.message.strip(), body.session_id, body.request_id,
                     principal, request.state.trace_id)
    steps = result.get("steps", [])
    outcome = steps[-1]["result"] if steps else {}
    if principal.role == "driver" and outcome.get("code") == "NO_FEASIBLE_SLOT":
        with write_transaction() as db:
            now = datetime.now(timezone.utc)
            shipment_id = outcome["shipment_id"]
            snapshot = load_snapshot(db, shipment_id, now)
            case = get_or_create_case(db, shipment_id, principal, snapshot, outcome.get("reason_codes", []))
            case_id = case["case_id"]
            link_case(db, case_id, body.session_id, principal)
            add_message(db, case_id, principal.subject, "driver", body.request_id, body.message.strip(), now.isoformat())
        result.update(case_id=case_id, answer=f"Operations case {case_id} is open. No replacement has been confirmed.")
    return result


@app.get("/shipments/{shipment_id}/slots")
def slots(shipment_id: str, principal: PrincipalDep, earliest_ts: str | None = None):
    return find_feasible_slots(shipment_id, principal, earliest_ts)


@app.get("/shipments")
def shipments(principal: PrincipalDep):
    return active_shipments(principal)


@app.post("/holds")
def create_hold(body: HoldRequest, principal: PrincipalDep):
    result = hold_slot(body.shipment_id, body.slot_id, body.idempotency_key, principal)
    if result["code"] == "SLOT_CONFLICT":
        raise HTTPException(409, result)
    return result


@app.delete("/holds/{hold_id}")
def cancel_hold(hold_id: str, principal: PrincipalDep):
    return release_hold(hold_id, principal)


@app.post("/confirmations")
def confirm(body: ConfirmRequest, principal: PrincipalDep):
    result = confirm_hold(body.hold_id, body.idempotency_key, principal)
    if result["code"] in {"SLOT_CONFLICT", "HOLD_NOT_ACTIVE"}:
        raise HTTPException(409, result)
    return result


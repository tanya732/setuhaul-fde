import json
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request

from .agent import respond
from .auth import PrincipalDep, issue_demo_token
from .clock import operating_now
from .config import settings
from .cases import add_message, bind_conversation, get_or_create_case, open_case_for
from .db import connect, driver_session_id, ensure_runtime_db, migrate, write_transaction
from .models import ChatRequest, ConfirmRequest, DemoTokenRequest, HoldRequest
from .observability import event, new_trace_id
from .coordinator_tools import router as coordinator_router
from .copilot import router as copilot_router
from .operations_api import link_case, router as operations_router
from .plans_api import router as plans_router
from .warehouse import router as warehouse_router
from .scheduling_store import load_snapshot
from .tools import active_shipments, confirm_hold, find_feasible_slots, hold_slot, release_hold


logging.basicConfig(level=logging.INFO, format="%(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    operating_now()
    ensure_runtime_db()
    migrate()
    yield


app = FastAPI(title="SetuHaul Driver Exception API", version="1.0.0", lifespan=lifespan)
app.include_router(operations_router)
app.include_router(coordinator_router)
app.include_router(copilot_router)
app.include_router(warehouse_router)
app.include_router(plans_router)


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
            "demo_sign_in": settings().auth_mode == "demo",
            "operating_now": operating_now().isoformat()}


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
    message = body.message.strip()
    if not message:
        raise HTTPException(422, "Message cannot be blank")
    if principal.role == "driver":
        if not principal.driver_id:
            raise HTTPException(403, "Driver identity is missing")
        session_id = driver_session_id(principal.driver_id)
    elif body.session_id:
        session_id = body.session_id
    else:
        raise HTTPException(422, "session_id is required")
    with write_transaction() as db:
        bind_conversation(db, session_id, principal)
    result = respond(message, session_id, body.request_id, principal,
                     request.state.trace_id, body.shipment_id)
    steps = result.get("steps", [])
    outcome = steps[-1]["result"] if steps else {}
    shipment_id = result.get("shipment_id")
    if principal.role != "driver" or not shipment_id:
        return result
    with write_transaction() as db:
        now = operating_now()
        case = open_case_for(db, shipment_id)
        if not case and outcome.get("code") == "NO_FEASIBLE_SLOT":
            snapshot = load_snapshot(db, shipment_id, now)
            # No safe slot: hand off to operations. The case's own system message tells the driver.
            case = get_or_create_case(db, shipment_id, principal, snapshot, outcome.get("reason_codes", []))
        if case:
            # Mirror the turn into the case so the coordinator reads the whole conversation.
            # "chat:" request IDs are already in the driver's own history, so the driver
            # timeline skips them.
            link_case(db, case["case_id"], session_id, principal)
            add_message(db, case["case_id"], principal.subject, "driver",
                        f"chat:{body.request_id}", message, now.isoformat())
            add_message(db, case["case_id"], "setuhaul", "system",
                        f"chat:{body.request_id}:reply", result["answer"], now.isoformat())
            result["case_id"] = case["case_id"]
    return result


@app.get("/driver/conversation")
def driver_conversation(principal: PrincipalDep):
    """The driver's whole conversation: their messages, assistant replies and coordinator replies."""
    if principal.role != "driver" or not principal.driver_id:
        raise HTTPException(403, "Only drivers have a driver conversation")
    session_id = driver_session_id(principal.driver_id)
    with connect() as db:
        rows = [{"author": "driver" if r["role"] == "human" else "assistant",
                 "message": json.loads(r["content_json"]), "created_at": r["created_at"],
                 "shipment_id": None, "case_id": None}
                for r in db.execute(
                    "SELECT role,content_json,created_at FROM conversation_history "
                    "WHERE session_id=? AND role IN ('human','ai') ORDER BY sequence_no", (session_id,))]
        rows += [{"author": r["author_type"], "message": r["message"], "created_at": r["created_at"],
                  "shipment_id": r["shipment_id"], "case_id": r["case_id"]}
                 for r in db.execute(
                     "SELECT m.author_type,m.message,m.created_at,c.shipment_id,c.case_id "
                     "FROM case_messages m JOIN operations_cases c USING(case_id) "
                     "JOIN shipments s ON s.shipment_id=c.shipment_id "
                     "WHERE s.driver_id=? AND m.request_id NOT LIKE 'chat:%' ORDER BY m.sequence",
                     (principal.driver_id,))]
    return sorted(rows, key=lambda row: row["created_at"])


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


import json
import os
import re
from functools import lru_cache

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

from . import tools as operations
from .auth import Principal
from .config import settings
from .db import append_history, audit_tool, load_history
from .observability import event, span


SYSTEM_PROMPT = """You are SetuHaul's driver exception assistant.
Be concise and operationally precise. Use tools for shipment, ETA, capacity and booking facts.
Never call an option booked: OFFERED is revocable, HELD is temporary, and only CONFIRMED is final.
Ask only for missing facts. The database and deterministic tools decide feasibility and allocation.
If a tool reports a conflict or no feasible slot, explain it truthfully and offer a safe next action.
Never invent a slot, policy, ETA, confirmation, penalty or safety decision.
"""


def create_tools(principal: Principal):
    @tool
    def identify_active_shipments() -> dict:
        """List active shipments visible to the authenticated actor."""
        return operations.active_shipments(principal)

    @tool
    def get_shipment(shipment_id: str) -> dict:
        """Get trusted shipment, driver, facility and ETA context."""
        return operations.shipment_context(shipment_id, principal)

    @tool
    def find_feasible_slots(shipment_id: str, earliest_ts: str | None = None) -> dict:
        """Return currently feasible slots. Results are offers, not reservations."""
        return operations.find_feasible_slots(shipment_id, principal, earliest_ts)

    @tool
    def hold_slot(shipment_id: str, slot_id: str, idempotency_key: str) -> dict:
        """Atomically hold one feasible slot for a short time."""
        return operations.hold_slot(shipment_id, slot_id, idempotency_key, principal)

    @tool
    def confirm_hold(hold_id: str, idempotency_key: str) -> dict:
        """Confirm an active hold after deterministic revalidation."""
        return operations.confirm_hold(hold_id, idempotency_key, principal)

    @tool
    def release_hold(hold_id: str) -> dict:
        """Release an unused active hold."""
        return operations.release_hold(hold_id, principal)

    return [identify_active_shipments, get_shipment, find_feasible_slots,
            hold_slot, confirm_hold, release_hold]


@lru_cache(maxsize=1)
def model():
    key = os.getenv("OPEN_ROUTER_API_KEY")
    if not key:
        raise ValueError("OPEN_ROUTER_API_KEY is required when SETUHAUL_AGENT_MODE=llm")
    return ChatOpenAI(model=os.getenv("OPEN_ROUTER_MODEL", "google/gemini-2.5-flash"),
                      api_key=key, base_url="https://openrouter.ai/api/v1",
                      temperature=0, timeout=45, max_retries=1)


def _execute(tool_map, call, principal, session_id, trace_id):
    name, args = call["name"], call.get("args", {})
    if name not in tool_map:
        result = {"code": "UNKNOWN_TOOL", "message": "Use a supplied tool"}
    else:
        with span("tool." + name, trace_id, actor_role=principal.role):
            try:
                result = tool_map[name].invoke(args)
            except Exception as exc:
                result = {"code": "TOOL_ERROR", "message": str(exc)}
    audit_tool(trace_id, session_id, principal, name, args, result)
    return result


def llm_turn(message: str, session_id: str, request_id: str,
             principal: Principal, trace_id: str) -> dict:
    available = {t.name: t for t in create_tools(principal)}
    history = []
    for item in load_history(session_id):
        if item["role"] == "human":
            history.append(HumanMessage(content=item["content"]))
        elif item["role"] == "ai":
            history.append(AIMessage(content=item["content"]))
    messages = [SystemMessage(content=SYSTEM_PROMPT), *history, HumanMessage(content=message)]
    steps = []
    bound = model().bind_tools(list(available.values()))
    for round_no in range(8):
        with span("model.invoke", trace_id, round=round_no):
            response = bound.invoke(messages)
        messages.append(response)
        if not response.tool_calls:
            answer = str(response.content)
            append_history(session_id, "human", message)
            append_history(session_id, "ai", answer)
            return {"answer": answer, "steps": steps, "trace_id": trace_id}
        for call in response.tool_calls:
            result = _execute(available, call, principal, session_id, trace_id)
            steps.append({"tool": call["name"], "arguments": call["args"], "result": result})
            messages.append(ToolMessage(content=json.dumps(result, default=str), tool_call_id=call["id"]))
    raise RuntimeError("Agent exceeded the eight-round tool-loop limit")


def deterministic_turn(message: str, session_id: str, request_id: str,
                       principal: Principal, trace_id: str) -> dict:
    """Offline demonstration path; all operational results still come from tools."""
    upper = message.upper()
    shipment = next(iter(re.findall(r"SHP\d+", upper)), None)
    slot = next(iter(re.findall(r"SLOT[-A-Z0-9]+", upper)), None)
    hold = next(iter(re.findall(r"HLD-[A-Z0-9]+", upper)), None)
    steps = []
    if "CONFIRM" in upper and hold:
        result = operations.confirm_hold(hold, request_id, principal)
        action = "confirm_hold"
    elif "RELEASE" in upper and hold:
        result = operations.release_hold(hold, principal)
        action = "release_hold"
    elif "HOLD" in upper and shipment and slot:
        result = operations.hold_slot(shipment, slot, request_id, principal)
        action = "hold_slot"
    elif shipment:
        result = operations.find_feasible_slots(shipment, principal)
        action = "find_feasible_slots"
    else:
        result = operations.active_shipments(principal)
        action = "identify_active_shipments"
    args = {"message": message, "request_id": request_id}
    audit_tool(trace_id, session_id, principal, action, args, result)
    steps.append({"tool": action, "result": result})
    answers = {
        "OK": "I found the current operational information. Review the structured result below.",
        "NO_FEASIBLE_SLOT": "I could not find a safe compatible slot. An operations coordinator should review this case.",
        "HELD": "The slot is held temporarily. It is not final until confirmation succeeds.",
        "CONFIRMED": "The replacement appointment is confirmed in the system of record.",
        "SLOT_CONFLICT": "That capacity was taken or became infeasible. I have not promised the slot.",
    }
    answer = answers.get(result.get("code"), result.get("message", "The request was processed."))
    append_history(session_id, "human", message)
    append_history(session_id, "ai", answer)
    return {"answer": answer, "steps": steps, "trace_id": trace_id}


def respond(message: str, session_id: str, request_id: str,
            principal: Principal, trace_id: str) -> dict:
    event("agent.turn", trace_id, session_id=session_id, actor_role=principal.role)
    if settings().agent_mode == "llm":
        return llm_turn(message, session_id, request_id, principal, trace_id)
    return deterministic_turn(message, session_id, request_id, principal, trace_id)


import json
import os
import re
from datetime import datetime, time
from functools import lru_cache
from zoneinfo import ZoneInfo

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

from . import tools as operations
from .auth import Principal
from .cases import open_case_for, report_driver_problem
from .config import settings
from .db import append_history, audit_tool, connect, load_history
from .driver_recovery import ARRIVAL_QUESTION, search_driver_slots
from .driver_times import CLOCK_PATTERN, clock_time
from .language import (DEVANAGARI_PROBLEM, HINGLISH_PROBLEM, AnyOf, daypart, meridiem_for, normalise,
                       with_local_line)
from .scheduling import readable
from .observability import event, span


IST = ZoneInfo("Asia/Kolkata")

SYSTEM_PROMPT = """You are SetuHaul's driver exception assistant. You talk to truck drivers
who are running late or have a problem on the way to a warehouse dock.

How to work:
- Be brief and plain. Drivers read this on a phone, often in a hurry.
- Use tools for every shipment, ETA, slot and booking fact. Never invent a slot, ETA,
  policy, confirmation, penalty or safety decision.
- When the driver reports a delay, breakdown, accident, closure or any other problem,
  call report_problem first so the operations team sees it, then look for options.
- If it is unclear which shipment the driver means, ask. Do not guess.
- Ask only for facts you cannot look up: what happened, whether it is fixed, the
  earliest time they can realistically arrive, and the latest time they can finish.
- Slots you list are options, not bookings. HELD is temporary. Only CONFIRMED is final.
- Pass earliest_ts with a timezone offset, for example 2026-08-04T19:00:00+05:30.
- If a tool reports a conflict or no feasible slot, say so truthfully and offer the next
  safe step. Send safety issues and disputes to operations.
- If find_feasible_slots returns needs_arrival, ask for a realistic arrival time
  (for example, "Earliest arrival 7:15 pm" or "Earliest arrival 19:15"). When the driver answers with an
  arrival time, call find_feasible_slots again. Also use this tool for availability
  follow-ups. If there are no options and capacity_request is present, explain its
  returned status and window. Only list windows as available from options.
- A requested appointment time is separate from the driver's arrival time. If
  matches_preference is false, the capacity request is for a different window.
- When asked about tomorrow, call find_feasible_slots. Use the returned searched_date
  and options. If the schedule is unverified, explain that the warehouse still needs
  to confirm capacity for that day.
- Drivers may write in English, Hindi, Hinglish (Hindi in Roman letters) or another Indian language.
  Understand them, and reply in the language and script the driver used, in short simple sentences.
  Keep shipment IDs, dock codes, dates and times as digits (0-9) exactly as the tools return them.
  Tool arguments, such as the summary in report_problem, are always written in English.
- Words such as shaam (evening), subah (morning), dopahar (afternoon), raat (night), baje (o'clock) and
  kal (tomorrow) tell you am or pm. If a time could still be morning or evening, ask the driver which
  one, in their language, before you rely on it.
"""

# Words that mean the driver is reporting a problem rather than just asking a question.
_ENGLISH_PROBLEM = re.compile(
    r"\b(late|delay\w*|break\s?down|broke\w*|tyre|tire|puncture\w*|accident|crash\w*|stuck|"
    r"traffic|jam|flood\w*|rain\w*|landslide|closed|closure|blocked|strike|police|sick|ill|"
    r"injur\w*|hurt|emergency|missed|repair\w*|engine|seiz\w*|mechanic|overheat\w*|brake\w*|clutch|won'?t make|can'?t make|cannot make|"
    r"(?:reefer|fridge|cooling|temperature)\s+(?:fail\w*|broke\w*|down|not working|alarm))\b",
    re.IGNORECASE,
)
# English, Hinglish and Devanagari: the offline chat opens a case for any of them.
CONCERN = AnyOf(_ENGLISH_PROBLEM, HINGLISH_PROBLEM, DEVANAGARI_PROBLEM)


def local_window(slot: dict) -> str:
    start = datetime.fromisoformat(slot["slot_start_ts"]).astimezone(IST)
    end = datetime.fromisoformat(slot["slot_end_ts"]).astimezone(IST)
    return f"{start:%d %b, %H:%M}–{end:%H:%M} IST"


def create_tools(principal: Principal, message: str, request_id: str):
    @tool
    def identify_active_shipments() -> dict:
        """List active shipments visible to the authenticated actor."""
        return operations.active_shipments(principal)

    @tool
    def get_shipment(shipment_id: str) -> dict:
        """Get trusted shipment, driver, facility and ETA context."""
        return operations.shipment_context(shipment_id, principal)

    @tool
    def report_problem(shipment_id: str, summary: str) -> dict:
        """Tell the operations team about a delay, breakdown, accident or other problem.

        Opens or reuses the shipment's operations case. `summary` is one plain sentence
        such as "Tyre burst near Neemrana, about 90 minutes late, repair under way".
        """
        return report_driver_problem(shipment_id, principal, summary)

    @tool
    def find_feasible_slots(shipment_id: str, earliest_ts: str | None = None) -> dict:
        """Search for receiving windows and return any automatic warehouse request for the driver."""
        return _search(shipment_id, principal, message, request_id, earliest_ts)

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

    return [identify_active_shipments, get_shipment, report_problem, find_feasible_slots,
            hold_slot, confirm_hold, release_hold]


def _search(shipment_id: str, principal: Principal, message: str, request_id: str,
            earliest_ts: str | None) -> dict:
    if principal.role == "driver":
        return search_driver_slots(shipment_id, principal, message, request_id, earliest_ts)
    return operations.find_feasible_slots(shipment_id, principal, earliest_ts)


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


def _context(principal: Principal, shipment_id: str | None) -> str:
    lines = [f"Signed-in driver: {principal.driver_id}." if principal.driver_id else ""]
    if shipment_id:
        lines.append(f"The driver has shipment {shipment_id} selected in the app.")
        with connect() as db:
            case = open_case_for(db, shipment_id)
        if case:
            lines.append(f"Operations case {case['case_id']} is open for {shipment_id}; "
                         "the coordinator can read this conversation.")
    return "\n".join(line for line in lines if line)


def _case_from(steps: list[dict]) -> str | None:
    return next((s["result"].get("case_id") for s in reversed(steps)
                 if s["tool"] == "report_problem" and s["result"].get("code") == "CASE_OPEN"), None)


def llm_turn(message: str, session_id: str, request_id: str, principal: Principal,
             trace_id: str, shipment_id: str | None = None) -> dict:
    available = {t.name: t for t in create_tools(principal, message, request_id)}
    history = []
    for item in load_history(session_id):
        if item["role"] == "human":
            history.append(HumanMessage(content=item["content"]))
        elif item["role"] == "ai":
            history.append(AIMessage(content=item["content"]))
    append_history(session_id, "human", message)
    system = SYSTEM_PROMPT + "\n" + _context(principal, shipment_id)
    messages = [SystemMessage(content=system), *history, HumanMessage(content=message)]
    steps = []
    bound = model().bind_tools(list(available.values()))
    for round_no in range(8):
        with span("model.invoke", trace_id, round=round_no):
            response = bound.invoke(messages)
        messages.append(response)
        if not response.tool_calls:
            answer = str(response.content)
            append_history(session_id, "ai", answer)
            acted_on = next((s["arguments"].get("shipment_id") for s in reversed(steps)
                             if s["arguments"].get("shipment_id")), shipment_id)
            return {"answer": answer, "steps": steps, "trace_id": trace_id,
                    "shipment_id": acted_on, "case_id": _case_from(steps)}
        for call in response.tool_calls:
            result = _execute(available, call, principal, session_id, trace_id)
            steps.append({"tool": call["name"], "arguments": call["args"], "result": result})
            messages.append(ToolMessage(content=json.dumps(result, default=str), tool_call_id=call["id"]))
    answer = ("I couldn't finish that request. Please try again, or ask operations to review "
              "your shipment from the appointment panel.")
    append_history(session_id, "ai", answer)
    return {"answer": answer, "steps": steps, "trace_id": trace_id, "shipment_id": shipment_id,
            "case_id": _case_from(steps)}


def _slots_answer(shipment_id: str, result: dict) -> str:
    if result.get("options"):
        lines = "\n".join(f"- {local_window(slot)} · Dock {slot.get('dock_code') or slot['dock_id']}"
                          for slot in result["options"])
        return (f"These receiving windows fit {shipment_id} right now:\n\n{lines}\n\n"
                "They are options, not bookings. Hold one in the appointment panel to reserve it.")
    if result.get("code") == "NO_FEASIBLE_SLOT":
        searched_date = result.get("searched_date")
        requested_slot = result.get("requested_slot")
        lead = f"I couldn't find a receiving window for {requested_slot}." if requested_slot else None
        capacity = result.get("capacity_request")
        if capacity:
            requested = f"{capacity['window']} · Dock {capacity['dock_code']}"
            if searched_date:
                day = datetime.fromisoformat(searched_date).strftime("%d %b")
                lead = f"There’s no available window for your shipment on {day}."
            lead = lead or "There’s no available window for your shipment right now."
            if capacity.get("matches_preference") is False:
                lead += " The warehouse request is for a different time."
            updates = {
                "PENDING": f"The warehouse is reviewing {requested}. That window is awaiting approval.",
                "APPROVED": f"The warehouse approved capacity for {requested}. "
                            "Your coordinator can check the next available option.",
                "REJECTED": f"The warehouse declined the request for {requested}. "
                            "Your coordinator can check alternatives.",
            }
            if capacity["status"] in updates:
                return f"{lead} {updates[capacity['status']]}"
        if requested_slot:
            return lead
        if searched_date:
            day = datetime.fromisoformat(searched_date).strftime("%d %b")
            answer = (f"The warehouse hasn’t published receiving windows for {day} yet."
                      if "SCHEDULE_UNVERIFIED" in result.get("reason_codes", [])
                      else f"I couldn’t find a receiving window that fits this shipment on {day}.")
            if result.get("coordinator_owns_case"):
                answer += " Your coordinator can check capacity with the warehouse planner."
            return answer
        reasons = ", ".join(readable(code) for code in result.get("reason_codes", [])[:3])
        return (f"I couldn't find a safe window for {shipment_id} right now"
                + (f" ({reasons})" if reasons else "") + ".")
    return result.get("message", "I couldn't check windows for that shipment.")


AFTER = re.compile(r"\bafter\s+" + CLOCK_PATTERN, re.IGNORECASE)
# "7 baje ke baad", "शाम 7 बजे के बाद": the Hindi way to say "after 7"
AFTER_HI = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(?:\b(?:baje|bje)\b|बजे)?\s*(?:\bke\s+baad\b|के\s+बाद)", re.IGNORECASE)
WINDOW_LABEL = re.compile(
    r"\b(?P<day>\d{1,2} [a-z]{3}),\s*(?P<start>\d{2}:\d{2})\s*[-–—]\s*"
    r"(?P<end>\d{2}:\d{2})(?:\s+IST)?\s*[·,]?\s*Dock\s+(?P<dock>[a-z0-9]+)\b", re.IGNORECASE,
)


def _window_status_answer(result: dict) -> str:
    window = result.get("window", "That window")
    return {
        "AVAILABLE": f"{window} is available, and you haven’t booked or held it. "
                     "To select it, open Replacement appointment and click Hold slot for this window.",
        "HELD": f"{window} is temporarily held for you. Open Replacement appointment for the next step.",
        "CONFIRMED": f"Yes. Your appointment for {window} is confirmed.",
        "IN_PROGRESS": f"Yes. Your appointment for {window} is in progress.",
        "PENDING_CONFIRMATION": f"Your appointment for {window} is awaiting confirmation.",
        "TAKEN": f"{window} has been taken. Refresh options to choose another window.",
        "UNAVAILABLE": f"{window} is currently unavailable for this shipment. Refresh options to check alternatives.",
        "AMBIGUOUS": "I found more than one match for that time and dock. Check the appointment panel for the exact date.",
    }.get(result["code"], "I couldn’t find that exact window. Copy the date, time range and dock from the options.")


def earliest_from(message: str, eta: str | None) -> datetime | None:
    """'anything after 7' -> the first 7 o'clock at or after the truck's ETA (07:00 or 19:00)."""
    message = normalise(message)
    match = AFTER.search(message) or AFTER_HI.search(message)
    if not match or not eta:
        return None
    clock = clock_time(match, allow_hour_only=True) if match.re is AFTER else None
    has_minute, has_meridiem = bool(match.group(2) or match.re is AFTER and match["minute"]), match.re is AFTER and bool(match["meridiem"])
    if match.re is AFTER_HI:
        hour, minute = int(match.group(1)), int(match.group(2) or 0)
        half = meridiem_for(daypart(message), hour)
        has_minute, has_meridiem = bool(match.group(2)), half is not None
        if hour <= 23 and minute <= 59:
            hour = hour % 12 + (12 if half == "pm" else 0) if half else hour
            clock = time(hour, minute)
    if clock is None:
        return None
    arrival = datetime.fromisoformat(eta).astimezone(IST)
    wanted = datetime.combine(arrival.date(), clock, IST)
    if not has_minute and not has_meridiem and clock.hour < 12 and wanted < arrival:
        wanted = wanted.replace(hour=clock.hour + 12)
    return wanted


def deterministic_turn(message: str, session_id: str, request_id: str, principal: Principal,
                       trace_id: str, shipment_id: str | None = None) -> dict:
    """Offline mode: a keyword router over the same tools. Free and repeatable, but it can't
    interpret free text the way the LLM mode can."""
    earlier = load_history(session_id, limit=2)
    # If the last turn asked "which shipment?", the problem the driver described then still counts.
    pending_problem = (earlier[0]["content"] if len(earlier) == 2 and earlier[0]["role"] == "human"
                       and "Which one is this about?" in str(earlier[1]["content"])
                       and CONCERN.search(str(earlier[0]["content"])) else None)
    append_history(session_id, "human", message)
    upper = message.upper()
    mentioned = next(iter(re.findall(r"SHP\d+", upper)), None)
    slot = next(iter(re.findall(r"SLOT[-A-Z0-9]+", upper)), None)
    hold = next(iter(re.findall(r"HLD-[A-Z0-9]+", upper)), None)
    shipment = mentioned or shipment_id
    windows = list(WINDOW_LABEL.finditer(message)) if principal.role == "driver" else []
    steps = []

    def run(action, arguments, call):
        result = call()
        audit_tool(trace_id, session_id, principal, action, {"message": message, **arguments}, result)
        steps.append({"tool": action, "arguments": arguments, "result": result})
        return result

    if "CONFIRM" in upper and hold:
        result = run("confirm_hold", {"hold_id": hold},
                     lambda: operations.confirm_hold(hold, request_id, principal))
        answer = {
            "CONFIRMED": "Your new appointment is confirmed.",
            "IDEMPOTENT_REPLAY": "That appointment was already confirmed.",
            "APPROVAL_REQUIRED": "You already have a booking, so a coordinator must approve this change.",
        }.get(result["code"], "That hold is no longer available. Search again for another window.")
    elif "RELEASE" in upper and hold:
        run("release_hold", {"hold_id": hold}, lambda: operations.release_hold(hold, principal))
        answer = "The hold is released."
    elif "HOLD" in upper and shipment and slot:
        result = run("hold_slot", {"shipment_id": shipment, "slot_id": slot},
                     lambda: operations.hold_slot(shipment, slot, request_id, principal))
        answer = ("The window is held for a few minutes. It isn't booked until you confirm."
                  if result["code"] == "HELD" else "That window was taken or is no longer safe. I have not promised it.")
    else:
        if not shipment:
            active = run("identify_active_shipments", {}, lambda: operations.active_shipments(principal))
            listed = active.get("shipments", [])
            if len(listed) == 1:
                shipment = listed[0]["shipment_id"]
            elif not listed:
                answer = "I can't find an active shipment for you. Please contact dispatch."
            else:
                names = " and ".join(item["shipment_id"] for item in listed)
                answer = (f"You have {len(listed)} active shipments: {names}. "
                          "Which one is this about? Select it above or reply with the shipment ID.")
        if shipment:
            if windows:
                if len(windows) == 1:
                    args = windows[0].groupdict()
                    args["day"] = args["day"].lstrip("0").lower()
                    result = run("receiving_window_status", {"shipment_id": shipment, **args},
                                 lambda: operations.receiving_window_status(shipment, principal, **args))
                    answer = _window_status_answer(result)
                else:
                    answer = "Which one should I check? Send one window with its date, time range and dock."
                append_history(session_id, "ai", answer)
                return {"answer": answer, "steps": steps, "trace_id": trace_id, "shipment_id": shipment,
                        "case_id": None}
            parts = []
            problem = message if CONCERN.search(message) else pending_problem
            if problem:
                report = run("report_problem", {"shipment_id": shipment},
                             lambda: report_driver_problem(shipment, principal, problem))
                if report.get("code") == "CASE_OPEN":
                    parts.append(f"I've shared this with the operations team (case {report['case_id']}). "
                                 "A coordinator can see this conversation.")
            context = operations.shipment_context(shipment, principal).get("shipment") or {}
            earliest = earliest_from(message, context.get("latest_eta_ts"))
            arguments = {"shipment_id": shipment}
            if earliest:
                arguments["earliest_ts"] = earliest.isoformat()
                parts.append(f"Looking only at windows from {earliest:%d %b, %H:%M} IST onwards.")
            result = run("find_feasible_slots", arguments,
                         lambda: _search(shipment, principal, message, request_id,
                                         earliest.isoformat() if earliest else None))
            parts.append(_slots_answer(shipment, result))
            if result.get("needs_arrival"):
                parts.append(with_local_line(ARRIVAL_QUESTION, "arrival", message))
            answer = "\n\n".join(parts)
    append_history(session_id, "ai", answer)
    return {"answer": answer, "steps": steps, "trace_id": trace_id, "shipment_id": shipment,
            "case_id": _case_from(steps)}


def respond(message: str, session_id: str, request_id: str, principal: Principal,
            trace_id: str, shipment_id: str | None = None) -> dict:
    event("agent.turn", trace_id, session_id=session_id, actor_role=principal.role)
    if principal.role == "driver" and WINDOW_LABEL.search(message):
        return deterministic_turn(message, session_id, request_id, principal, trace_id, shipment_id)
    if settings().agent_mode == "llm":
        return llm_turn(message, session_id, request_id, principal, trace_id, shipment_id)
    return deterministic_turn(message, session_id, request_id, principal, trace_id, shipment_id)

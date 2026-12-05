import re
import sys
import uuid
from datetime import datetime, time, timedelta
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # works with `streamlit run` from anywhere

import streamlit as st

from frontend import theme
from frontend.api import RequestError, operating_now, request
from frontend.sign_in import show_sign_in
from frontend.theme import IST, chip, html, tiles, urgency_chip, when


st.set_page_config(page_title="SetuHaul · Operations inbox", layout="wide")
theme.apply()
account = show_sign_in("operations")
state = st.session_state
if account["role"] == "warehouse_planner":
    # Same app, different screen: planners only see capacity, never driver conversations.
    from frontend.planner import show_planner

    st.title("Warehouse capacity")
    try:
        show_planner(account)
    except RequestError as exc:
        st.error(str(exc))
    st.stop()
st.title("Operations inbox")

HANDOFFS = {
    "WAITING_FOR_WAREHOUSE": "Waiting for the warehouse to confirm capacity",
    "COLD_STORAGE": "Temporary cold storage",
    "ALTERNATE_RECEIVER": "Deliver to another receiver",
    "DISPATCH_REROUTE": "Dispatch is rerouting the truck",
    "OTHER": "Other",
}
DELAY = re.compile(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h\b|minutes?|mins?|min\b)", re.IGNORECASE)


def label(code):
    return code.replace("_", " ").capitalize()


def flash(kind, text):
    state.flash = (kind, text)


CASE_TABS = ["Conversation", "Suggest a plan", "Find a slot", "Update ETA", "Warehouse requests", "Hand-off", "Timeline"]


def handle(result, success, case_id, tab):
    """Show the outcome and stay on the same case and tab.

    Booking conflicts come back as a dict rather than an error.
    """
    if isinstance(result, dict) and result.get("code") in {"SLOT_CONFLICT", "WOULD_NOT_FIT", "PLAN_STALE"}:
        flash("warning", "Not done: " + "; ".join(result.get("reasons", ["the slot is no longer available"])) + ".")
    else:
        flash("success", success)
    state.keep_case = case_id          # keep showing it even if it just left the queue
    state.select_case = case_id
    state[f"next-tab-{case_id}"] = tab
    st.rerun()


def local_iso(day, at):
    return datetime.combine(day, at, IST).isoformat()


def suggested_eta(message, eta_on_file):
    """'about 6 hours late' + ETA on file -> a suggested new ETA. The coordinator still confirms it."""
    match = DELAY.search(message or "")
    if not match or not eta_on_file:
        return None, None
    amount, unit = float(match.group(1)), match.group(2).lower()
    delta = timedelta(hours=amount) if unit.startswith("h") else timedelta(minutes=amount)
    return datetime.fromisoformat(eta_on_file).astimezone(IST) + delta, match.group(0)


# ---------------------------------------------------------------- case panels

def show_conversation(case_id, claimed):
    for item in request("GET", f"/cases/{case_id}/messages"):
        with st.chat_message("user" if item["author_type"] == "driver" else "assistant"):
            st.caption({"driver": "Driver", "coordinator": "Coordinator"}.get(item["author_type"], "SetuHaul"))
            st.write(item["message"])
    if claimed:
        with st.form(f"reply-{case_id}", clear_on_submit=True):
            message = st.text_area("Message to driver", max_chars=4000)
            if st.form_submit_button("Send reply") and message.strip():
                request("POST", f"/cases/{case_id}/messages",
                        json={"message": message, "request_id": str(uuid.uuid4())})
                st.rerun()
    else:
        st.caption("Claim the case to reply.")


def show_find_slot(case_id, board, claimed):
    html(theme.dock_board(board))
    for note in board["notes"]:
        html(f'<div class="sh-note">{escape(note)}</div>')
    fits = board["fits"]
    if not fits:
        st.caption("Nothing to book yet. Update the ETA, request a slot from the warehouse planner, "
                   "or record a hand-off.")
        return
    st.markdown(f"**{len(fits)} slot{'s' if len(fits) != 1 else ''} fit this load**")
    if not claimed:
        st.caption("Claim the case to book or offer a slot.")
    reason = st.text_input("Booking reason", value="Rescheduled after the driver's delay", key=f"reason-{case_id}")
    for slot in fits[:8]:
        slot_actions(case_id, slot, claimed, reason, "Find a slot")


def slot_actions(case_id, slot, claimed, reason, tab):
    with st.container(border=True):
        info, book, offer = st.columns([3, 1.2, 1.2], vertical_alignment="center")
        info.markdown(f'**{slot["window"]}** · Dock {slot["dock_code"]}')
        if book.button("Book for driver", key=f'book-{tab}-{slot["slot_id"]}', type="primary", disabled=not claimed):
            result = request("POST", f"/operations/cases/{case_id}/book", json={
                "slot_id": slot["slot_id"], "reason": reason or "Booked by operations",
                "request_id": str(uuid.uuid4())})
            handle(result, f'Booked {slot["window"]} · Dock {slot["dock_code"]}. The driver has been told '
                           "and the case is resolved.", case_id, tab)
        if offer.button("Offer to driver", key=f'offer-{tab}-{slot["slot_id"]}', disabled=not claimed):
            result = request("POST", f"/operations/cases/{case_id}/offers",
                             json={"slot_id": slot["slot_id"], "request_id": str(uuid.uuid4())})
            handle(result, f'Offered {slot["window"]}. It is held for the driver for 15 minutes.', case_id, tab)


TAGS = ["perishable", "temperature_controlled", "medical", "export", "defence"]


def plan_body(moves):
    return [{key: move[key] for key in ("shipment_id", "appointment_id", "to_slot_id", "role")} for move in moves]


def apply_plan(case_id, moves, reason, success):
    result = request("POST", "/operations/plans/apply", json={
        "moves": plan_body(moves), "reason": reason, "request_id": str(uuid.uuid4())})
    handle(result, success, case_id, "Suggest a plan")


def show_plan(case_id, claimed):
    plan = request("GET", f"/operations/cases/{case_id}/plan")
    st.caption("Built from transparent rules: priority Critical > High > Normal > Low. Only a lower-priority "
               "booking can be pushed later: at most 12 h for perishable goods, 24 h for others. Verified "
               "deadlines are never broken. Lower score is better.")
    for note in plan["notes"]:
        html(f'<div class="sh-note">{escape(note)}</div>')
    if not claimed:
        st.caption("Claim the case to apply a plan.")
    for index, option in enumerate(plan["options"]):
        moved = [m for m in option["moves"] if m["role"] == "displaced"]
        title = ("Free slot" if option["kind"] == "free" else
                 f'Swap: move {moved[0]["shipment_id"]} later' if moved else "Plan")
        with st.container(border=True):
            parts = " · ".join(f"{name} {value}" for name, value in option["parts"].items())
            html(f'<b>{escape(title)}</b> ' + (chip("Best", "ok") if index == 0 else "")
                 + f' <span class="sh-muted">score {option["score"]} ({escape(parts)})</span>')
            for line in option["explanation"]:
                st.markdown(f"- {line}")
            drivers = len(moved)
            if st.button("Apply this plan", key=f"apply-{case_id}-{index}", type="primary" if index == 0 else "secondary",
                         disabled=not claimed):
                told = (f" {drivers} other driver{'s were' if drivers != 1 else ' was'} told their new time."
                        if drivers else "")
                apply_plan(case_id, option["moves"], f'Suggested plan: {title}',
                           f"Plan applied: {title}. The new bookings are confirmed.{told}")
    with st.expander("Raise priority (needs a reason)"):
        st.caption("Urgent and emergency loads also need a verified unload deadline, or nothing can be booked.")
        with st.form(f"priority-{case_id}"):
            urgency = st.selectbox("Urgency", ["routine", "time_sensitive", "urgent", "emergency"], format_func=label)
            tags = st.multiselect("Cargo tags", TAGS, format_func=label)
            has_deadline = st.checkbox("Set a verified unload deadline")
            day, at = st.columns(2)
            deadline_day = day.date_input("Unload by (date)")
            deadline_time = at.time_input("Unload by (time, IST)", value=time(20, 0), step=900)
            source = st.text_input("Deadline confirmed by", placeholder="e.g. Hospital stores manager")
            reason = st.text_input("Reason", placeholder="e.g. Hospital canteen stock-out")
            if st.form_submit_button("Save priority", disabled=not claimed):
                if not reason.strip() or (has_deadline and not source.strip()):
                    st.warning("Enter a reason, and who confirmed the deadline if you set one.")
                else:
                    body = {"urgency": urgency, "cargo_tags": tags, "reason": reason}
                    if has_deadline:
                        body.update(latest_unload_by=local_iso(deadline_day, deadline_time), deadline_source=source)
                    shipment_id = request("GET", f"/operations/cases/{case_id}")["shipment_id"]
                    request("PUT", f"/operations/shipments/{shipment_id}/policy", json=body)
                    handle({}, f"Priority saved for {shipment_id}. The plan above now uses it.", case_id, "Suggest a plan")
    with st.expander("Plan every open case at this facility"):
        st.caption("For when several late trucks compete: highest priority first, each takes its best option.")
        if st.button("Build facility plan", key=f"facility-plan-{case_id}"):
            state.facility_plan = request("GET", f'/operations/facilities/{account["facility_id"]}/plan')
        facility_plan = state.get("facility_plan")
        if facility_plan:
            for line in facility_plan["explanation"]:
                st.markdown(f"- {line}")
            for item in facility_plan["unplaced"]:
                st.warning(f'{item["shipment_id"]}: {item["reason"]}')
            if facility_plan["moves"] and st.button("Apply facility plan", type="primary", disabled=not claimed,
                                                    key=f"apply-facility-{case_id}"):
                moves = state.pop("facility_plan")["moves"]
                apply_plan(case_id, moves, "Facility plan", f"Facility plan applied: {len(moves)} bookings confirmed.")


COPILOT_BUTTON = {"update_eta": "Save ETA", "request_capacity": "Send to planner", "apply_plan": "Apply plan",
                  "book_slot": "Book for driver", "message_driver": "Send message", "handoff": "Record hand-off"}
COPILOT_DONE = {"update_eta": "ETA saved. Ask the copilot again for the next step.",
                "request_capacity": "Sent to the warehouse planner.", "apply_plan": "Plan applied. Drivers have been told.",
                "book_slot": "Booked. The driver has been told and the case is resolved.",
                "message_driver": "Message sent to the driver.", "handoff": "Hand-off recorded. The driver has been told."}


def run_copilot_action(case_id, action):
    """Execute a step the coordinator approved. It's an ordinary call to an existing endpoint,
    so every rule is checked again on the server."""
    call = action["call"]
    if not call["path"].startswith(("/operations/", "/cases/")):
        raise RequestError("The copilot returned an unexpected step.")
    body = dict(call["body"])
    if action.get("editable"):
        body[action["editable"]] = state.get(f'copilot-text-{action["id"]}') or body[action["editable"]]
    if call["method"] == "POST":
        body.setdefault("request_id", str(uuid.uuid4()))
    result = request(call["method"], call["path"], json=body)
    state.pop(f"copilot-{case_id}", None)
    handle(result, COPILOT_DONE[action["kind"]], case_id, state.get(f"case-tab-{case_id}", "Conversation"))


def show_copilot(case_id, claimed, last_driver_at):
    key = f"copilot-{case_id}"
    result = state.get(key)
    refresh_needed = (result and last_driver_at
                      and datetime.fromisoformat(last_driver_at) > datetime.fromisoformat(result["generated_at"]))
    with st.container(border=True):
        top, ask = st.columns([4, 1], vertical_alignment="center")
        top.markdown("**Copilot**")
        if ask.button("Refresh" if result else "Ask copilot", key=f"ask-{case_id}", type="primary" if not result else "secondary"):
            state[key] = result = request("POST", f"/operations/cases/{case_id}/copilot")
            refresh_needed = False
        if not result:
            st.caption("Reads this case and suggests the next steps. Nothing happens until you click a step.")
            return
        if refresh_needed:
            st.caption("The driver sent a new message. Refresh the copilot for updated steps.")
            return
        html(chip("AI" if result["mode"] == "ai" else "Rules", "teal" if result["mode"] == "ai" else "grey")
             + f' <span class="sh-muted">{escape(result["brief"])}</span>')
        if result["mode"] == "ai" and not result.get("facts", {}).get("requested_slot"):
            st.caption("The AI wrote the summary and ordered the steps. The steps and their times come from the rules.")
        if result.get("translation"):
            st.caption(f'AI translation of the driver\'s latest message (check the original in Conversation): '
                       f'“{result["translation"]}”')
        for line in [result.get("note"), *result["notes"]]:
            if line:
                st.caption(line)
        if not claimed:
            st.caption("Claim the case to act on a step.")
        for step in result["actions"]:
            with st.container(border=True):
                html(f'<b>{escape(step["title"])}</b> ' + (chip("AI read", "teal") if step["ai_proposed"] else ""))
                st.caption(step.get("ai_reason") or step["why"])
                if step.get("ai_reason"):
                    st.caption("Rules: " + step["why"])
                if step.get("editable"):
                    st.text_area("Draft (you can edit it)", value=step["call"]["body"][step["editable"]],
                                 key=f'copilot-text-{step["id"]}', height=80)
                if st.button(COPILOT_BUTTON[step["kind"]], key=f'do-{case_id}-{step["id"]}', disabled=not claimed):
                    run_copilot_action(case_id, step)


def show_update_eta(case_id, board, last_message, claimed, already_updated):
    shipment = board["shipment"]
    current = datetime.fromisoformat(shipment["eta"]).astimezone(IST) if shipment["eta"] else None
    suggestion, phrase = (None, None) if already_updated else suggested_eta(last_message, shipment["eta"])
    st.caption(f'ETA on file: {when(shipment["eta"])} · source {label(shipment["eta_source"] or "unknown")} · '
               f'{label(shipment["eta_confidence"])} confidence')
    if suggestion:
        st.info(f'Suggested from the driver’s message (“{phrase}”): {suggestion:%d %b, %H:%M} IST. Check it with the driver.')
    start = suggestion or current or operating_now(IST)
    with st.form(f"eta-{case_id}"):
        day, at = st.columns(2)
        new_day = day.date_input("Arrival date", value=start.date())
        new_time = at.time_input("Arrival time (IST)", value=time(start.hour, start.minute), step=900)
        source, confidence, cause = st.columns(3)
        src = source.selectbox("Source", ["driver", "warehouse", "operations"], format_func=str.capitalize)
        conf = confidence.selectbox("Confidence", ["MEDIUM", "HIGH", "LOW"], format_func=str.capitalize)
        reason = cause.selectbox("Cause", ["ROUTE_ISSUE", "BREAKDOWN", "TRAFFIC", "WEATHER", "LATE_DEPARTURE",
                                           "LOADING_DELAY", "OTHER"], format_func=label)
        note = st.text_input("Where this came from", value=f"Driver: {last_message}"[:200] if last_message else "")
        if st.form_submit_button("Save ETA", type="primary", disabled=not claimed):
            if not note.strip():
                st.warning("Say where the new ETA came from.")
            else:
                request("PUT", f'/operations/shipments/{shipment["shipment_id"]}/eta', json={
                    "eta": local_iso(new_day, new_time), "source": src, "confidence": conf,
                    "reason_code": reason, "note": note})
                handle({}, f"ETA saved: {new_day:%d %b}, {new_time:%H:%M} IST. Slot search now uses it.",
                       case_id, "Update ETA")
    if not claimed:
        st.caption("Claim the case to update the ETA.")


def first_workable(shipment):
    """The first whole hour after the truck arrives that falls within receiving hours (06:00–21:00 starts)."""
    eta = datetime.fromisoformat(shipment["eta"]).astimezone(IST) if shipment["eta"] else operating_now(IST)
    start = eta.replace(minute=0, second=0, microsecond=0) + (timedelta(hours=1) if eta.minute else timedelta())
    if start.hour < 6:
        start = start.replace(hour=6)
    elif start.hour > 21:
        start = (start + timedelta(days=1)).replace(hour=6)
    return start


def ask_planner(case_id, dock_id, starts_at, ends_at, note, success):
    result = request("POST", f"/operations/cases/{case_id}/capacity-requests", json={
        "dock_id": dock_id, "starts_at": starts_at, "ends_at": ends_at, "note": note,
        "request_id": str(uuid.uuid4())})
    handle(result, success, case_id, "Warehouse requests")


def show_request_slot(case_id, board, claimed):
    shipment = board["shipment"]
    st.caption("Request capacity and review the planner’s response here. Driver messages stay in Conversation.")
    history = request("GET", f"/operations/cases/{case_id}/capacity-requests")
    pending = next((item for item in history if item["status"] == "PENDING"), None)
    for item in history[:4]:
        where = f'{item.get("approved_window") or item["window"]} · Dock {item["dock_code"]}'
        if item["status"] == "PENDING" and item["overdue"]:
            st.error(f"Planner hasn't answered {where}. Call them:")
            for contact in board["contacts"]:
                st.markdown(f'- **{contact["contact_name"]}** · {label(contact["contact_role"])} · '
                            f'{contact["phone"] or "no phone"}')
        elif item["status"] == "PENDING":
            st.info(f'Waiting for the warehouse planner: {where}. Answer due by {when(item["answer_by"])}.')
        elif item["status"] == "APPROVED":
            slot = next((entry for entry in board["slots"] if entry["slot_id"] == item["slot_id"]), None)
            different = (f' The planner approved a different time than the {item["window"]} you asked for.'
                         if item.get("approved_other_time") else "")
            if slot and slot["is_current_booking"]:
                st.success(f"Approved and booked: {where}.{different}")
            elif slot and slot["fits"]:
                st.success(f"Approved: {where}.{different} Book it or offer it to the driver now.")
                slot_actions(case_id, slot, claimed, "Planner-approved slot", "Warehouse requests")
            elif slot:
                st.warning(f"Approved: {where}, but it no longer fits this load: {'; '.join(slot['reasons'])}. "
                           "Check the ETA with the driver, or request another time below.")
            else:
                st.warning(f"Approved: {where}, but the slot is no longer available.")
        elif item["status"] == "REJECTED":
            text = f'Rejected: {where}. “{item["decision_reason"]}”'
            if item.get("suggested_window"):
                text += f' The planner suggests {item["suggested_window"]}.'
            st.warning(text)
            if item.get("suggested_window") and not pending and claimed and item is history[0]:
                if st.button("Request that instead", key=f'retry-{item["request_id"]}', type="primary"):
                    ask_planner(case_id, item["dock_id"], item["suggested_start"], item["suggested_end"],
                                item["note"], f'Asked the planner for {item["suggested_window"]} instead.')
    if pending or (history and history[0]["status"] == "APPROVED" and any(
            entry["slot_id"] == history[0]["slot_id"] and entry["fits"] for entry in board["slots"])):
        return
    st.caption("The warehouse planner approves new capacity (staff, equipment, dock) before it can be booked. "
               "Only times this truck can actually use are sent.")
    docks = sorted(board["docks"], key=lambda d: (not d["compatible"], d["dock_code"]))
    first = first_workable(shipment)
    length = timedelta(minutes=max(60, -(-shipment["unload_minutes"] // 60) * 60))
    with st.form(f"slot-{case_id}"):
        dock = st.selectbox("Dock", docks, format_func=lambda d: f'{d["dock_code"]} · {d["dock_type"].title()}'
                            + (" · suits this load" if d["compatible"] else ""))
        day, start, end = st.columns(3)
        slot_day = day.date_input("Date", value=first.date())
        starts = start.time_input("Start (IST)", value=first.time(), step=900)
        ends = end.time_input("End (IST)", value=(first + length).time(), step=900)
        needs = shipment["required_dock_type"].title() + (" reefer" if shipment["refrigerated"] else "")
        note = st.text_input("Why it's needed", value=f'{needs} load {shipment["shipment_id"]}. '
                                                      f'ETA on file {when(shipment["eta"])}.')
        if st.form_submit_button("Send to planner", type="primary", disabled=not claimed):
            if not note.strip():
                st.warning("Say why the slot is needed.")
            else:
                ask_planner(case_id, dock["dock_id"], local_iso(slot_day, starts), local_iso(slot_day, ends), note,
                            f'Asked the planner for {dock["dock_code"]} {slot_day:%d %b} {starts:%H:%M}–{ends:%H:%M}.')
    if not claimed:
        st.caption("Claim the case to request a slot.")


def show_handoff(case_id, claimed):
    st.caption("Use this when no slot can be booked yet. The case stays open and the driver is told what happens next.")
    with st.form(f"handoff-{case_id}"):
        action = st.selectbox("What happens instead", list(HANDOFFS), format_func=HANDOFFS.__getitem__)
        note = st.text_input("Details for the driver", placeholder="e.g. Cold store at Sitapura has space")
        due = operating_now(IST) + timedelta(hours=1)
        day, at = st.columns(2)
        next_day = day.date_input("Next update date", value=due.date())
        next_time = at.time_input("Next update time (IST)", value=time(due.hour, 0), step=900)
        if st.form_submit_button("Record hand-off", disabled=not claimed):
            if not note.strip():
                st.warning("Add details for the driver.")
            else:
                request("POST", f"/operations/cases/{case_id}/handoff", json={
                    "action": action, "note": note, "next_update_at": local_iso(next_day, next_time)})
                handle({}, "Hand-off recorded. The driver has been told.", case_id, "Hand-off")


def show_proposal(proposal_id):
    proposal = request("GET", f"/operations/approvals/{proposal_id}")
    with st.container(border=True):
        html(f'<b>Proposed change</b> {urgency_chip(proposal["urgency"])} {chip(proposal["status"].title(), "amber")}'
             f'<div class="sh-muted">{escape(proposal["reason"])} Review by {when(proposal["expires_at"])}.</div>')
        for move in proposal["moves"]:
            old, new = move["from_slot"], move["to_slot"]
            line = f'**{move["shipment_id"]}**: '
            line += (f'{when(old["slot_start_ts"])} · {old["dock_code"]} → ' if old else "")
            line += f'{when(new["slot_start_ts"])} · {new["dock_code"]}'
            st.markdown(line + f'  \nUnload by {when(move["latest_unload_by"])}')
        for notice in proposal["notifications"]:
            st.caption(f'Alert · {notice["channel"].title()} · {notice["status"].title()} · {notice["attempts"]} attempts')
        if proposal.get("decision_reason"):
            st.write(proposal["decision_reason"])
        if proposal["status"] == "PENDING":
            with st.form(f"decision-{proposal_id}"):
                reason = st.text_area("Decision reason", max_chars=1000)
                approve, reject = st.columns(2)
                decision = None
                if approve.form_submit_button("Approve change", type="primary"):
                    decision = "approve"
                if reject.form_submit_button("Reject request"):
                    decision = "reject"
                if decision:
                    if not reason.strip():
                        st.warning("Enter a decision reason.")
                    else:
                        result = request("POST", f"/operations/approvals/{proposal_id}/decision", json={
                            "decision": decision, "reason": reason, "request_id": str(uuid.uuid4())})
                        st.query_params["proposal"] = proposal_id
                        flash("success", f'{proposal_id} · {result["status"].title()}')
                        st.rerun()
        with st.expander("Proposal timeline"):
            for item in proposal["timeline"]:
                st.caption(f'{when(item["created_at"])} · {label(item["action"])} · {item["actor_subject"]}')
    return proposal


def show_case(case_id, item=None):
    case = request("GET", f"/operations/cases/{case_id}")
    board = request("GET", f'/operations/shipments/{case["shipment_id"]}/board')
    shipment, evidence = board["shipment"], case["evidence"]
    is_open = case["status"] == "OPEN"
    claimed = is_open and case["owner_subject"] == account["subject"]
    needs = shipment["required_dock_type"].title() + (" · refrigerated" if shipment["refrigerated"] else "")
    status = ("Claimed by you" if claimed else f'Claimed by {case["owner_subject"]}' if case["owner_subject"]
              else "Unclaimed") if is_open else "Resolved"
    driver = shipment["driver_name"] or shipment["driver_id"]
    phone = f' · {shipment["driver_phone"]}' if shipment["driver_phone"] else ""
    with st.container(border=True):
        html(f'<b style="font-size:1.15rem">{case["shipment_id"]}</b> &nbsp;{urgency_chip(shipment["urgency"])}'
             + "".join(chip(tag.replace("_", " "), "teal") for tag in shipment["cargo_tags"])
             + f' {chip(status, "ok" if claimed else "grey")}'
             f'<div class="sh-muted">Driver {escape(driver)} ({shipment["driver_id"]}){escape(phone)} · '
             f'{needs} · {shipment["load_weight_kg"]:,} kg · {shipment["unload_minutes"]} min to unload</div>')
        html(tiles([("ETA", when(shipment["eta"])), ("Confidence", label(shipment["eta_confidence"])),
                    ("Unload by", when(shipment["latest_unload_by"])),
                    ("Next update due", when(case["next_update_at"]))]))
        if evidence["reason_codes"]:
            st.caption("Flagged because: " + ", ".join(label(code).lower() for code in evidence["reason_codes"]))
        if is_open and not case["owner_subject"]:
            if st.button("Claim case", key=f"claim-{case_id}", type="primary"):
                request("POST", f"/operations/cases/{case_id}/claim")
                st.rerun()

    pending = item["pending_proposal_id"] if item else None
    if pending:
        show_proposal(pending)

    last_message = item["last_driver_message"] if item else None
    last_at = (item or {}).get("last_driver_message_at") or ""
    already_updated = any(entry["action"] == "ETA_UPDATED" and entry["created_at"] > last_at
                          for entry in case["timeline"])
    if is_open:
        show_copilot(case_id, claimed, last_at)

    # A keyed control (not st.tabs) so the chosen view survives reruns after an action.
    tab_key = f"case-tab-{case_id}"
    if requested := state.pop(f"next-tab-{case_id}", None):
        state[tab_key] = requested
    state.setdefault(tab_key, "Conversation")
    view = st.segmented_control("Case view", CASE_TABS, key=tab_key, label_visibility="collapsed") or "Conversation"
    if view == "Conversation":
        show_conversation(case_id, claimed)
    elif view == "Suggest a plan":
        show_plan(case_id, claimed and is_open)
    elif view == "Find a slot":
        show_find_slot(case_id, board, claimed and is_open)
    elif view == "Update ETA":
        show_update_eta(case_id, board, last_message, claimed, already_updated)
    elif view == "Warehouse requests":
        show_request_slot(case_id, board, claimed)
    elif view == "Hand-off":
        show_handoff(case_id, claimed)
    else:
        for entry in case["timeline"]:
            st.write(f'{when(entry["created_at"])} · {label(entry["action"])} · {entry["actor_subject"]}')

    if claimed and not pending:
        with st.expander("Close this case"):
            with st.form(f"resolve-{case_id}"):
                reason = st.text_input("Reason for closing", max_chars=1000)
                if st.form_submit_button("Resolve case"):
                    if not reason.strip():
                        st.warning("Enter a reason for closing the case.")
                    else:
                        request("POST", f"/operations/cases/{case_id}/resolve", json={"reason": reason})
                        flash("success", f"Case {case_id} resolved.")
                        st.rerun()


# ---------------------------------------------------------------- views

def show_queue():
    queue = request("GET", "/operations/queue")
    by_id = {item["case_id"]: item for item in queue}
    kept = state.get("keep_case")
    if kept and kept not in by_id:
        # Just booked or resolved: keep it on screen until the coordinator moves on.
        summary = request("GET", f"/operations/cases/{kept}")
        by_id = {kept: {"case_id": kept, "shipment_id": summary["shipment_id"], "urgency": "routine",
                        "owner_subject": summary["owner_subject"], "pending_proposal_id": None,
                        "last_driver_message": None, "done": True}, **by_id}
    if not by_id:
        st.success("Nothing needs attention right now.")
        st.button("Refresh", key="refresh-empty")
        return
    if (chosen := state.pop("select_case", None)) in by_id:
        state["queue-case"] = chosen
    left, right = st.columns([1, 2.6], gap="medium")
    with left:
        with st.container(border=True):
            top, refresh = st.columns([3, 2], vertical_alignment="center")
            top.markdown(f"**{len(queue)} need attention**" if queue else "**All clear**")
            refresh.button("Refresh", key="refresh-queue")

            def describe(case_id):
                item = by_id[case_id]
                if item.get("done"):
                    return f'{item["shipment_id"]} · Done just now'
                planner = {"PENDING": "Waiting for planner", "OVERDUE": "Planner overdue",
                           "APPROVED": "Slot approved", "REJECTED": "Planner declined"}.get(item.get("planner_status"))
                flag = ("Approval needed" if item["pending_proposal_id"] else planner if planner
                        else "Claimed" if item["owner_subject"] else "New")
                return f'{item["shipment_id"]} · {label(item["urgency"])} · {flag}'

            selected = st.radio("Cases", list(by_id), format_func=describe, key="queue-case",
                                label_visibility="collapsed")
            if kept and selected != kept:
                state.pop("keep_case", None)   # moved on, so stop pinning the finished case
            quote = by_id[selected]["last_driver_message"]
            if quote:
                st.caption(f'Driver: “{quote[:140]}”')
    with right:
        show_case(selected, by_id[selected])


def show_approvals():
    status = st.selectbox("Status", ["PENDING", "ALL", "COMMITTED", "REJECTED", "STALE", "EXPIRED"])
    approvals = request("GET", "/operations/approvals", params={} if status == "ALL" else {"status": status})
    ids = [item["proposal_id"] for item in approvals]
    linked = st.query_params.get("proposal")
    if linked and linked not in ids:
        ids.insert(0, linked)
    if not ids:
        st.info("No approval requests match this view.")
        return
    proposal_id = st.selectbox("Approval request", ids, index=ids.index(linked) if linked in ids else 0)
    show_proposal(proposal_id)


html(f'<div class="sh-bar"><b>Operations · {escape(account["facility_id"])}</b>'
     f'<span class="sh-muted">Signed in as {escape(account["subject"])}</span></div>')
@st.fragment(run_every=theme.REFRESH)
def watch_inbox():
    """Refresh by itself when something changes: a driver message, a planner answer, a new case."""
    during_click = theme.during_page_run()   # a rerun now would swallow the click being handled
    try:
        queue = request("GET", "/operations/queue")
    except RequestError:
        return
    signature = tuple(sorted((item["case_id"], item["shipment_id"], item.get("planner_status"),
                              item["pending_proposal_id"], item.get("last_driver_message_at")) for item in queue))
    previous = state.get("inbox_signature")
    state.inbox_signature = signature
    if during_click or previous is None or previous == signature:
        return
    before = {entry[0]: entry for entry in previous}
    for case_id, shipment_id, planner, proposal, message_at in signature:
        old = before.get(case_id)
        if old is None:
            state.toast = f"New case: {shipment_id}"
        elif planner != old[2] and planner in {"APPROVED", "REJECTED"}:
            state.toast = f"Planner {planner.lower()} the slot request for {shipment_id}"
        elif message_at != old[4]:
            state.toast = f"New message from the driver of {shipment_id}"
    st.rerun()


if toast := state.pop("toast", None):
    st.toast(toast)
theme.mark_page_run()
watch_inbox()
if note := state.pop("flash", None):
    getattr(st, note[0])(note[1])

try:
    view = st.segmented_control("Inbox view", ["Needs attention", "Approvals", "All cases"],
                                default="Needs attention", label_visibility="collapsed") or "Needs attention"
    if view == "All cases":
        cases = request("GET", "/operations/cases")
        if not cases:
            st.info("No cases for this facility.")
        else:
            labels = {c["case_id"]: f'{c["shipment_id"]} · {c["status"].title()} · opened {when(c["created_at"])}'
                      for c in cases}
            show_case(st.selectbox("Case", list(labels), format_func=labels.__getitem__))
    elif view == "Approvals":
        show_approvals()
    else:
        show_queue()
except RequestError as exc:
    st.error(str(exc))

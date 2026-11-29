import re
import sys
import uuid
from datetime import datetime, time, timedelta
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # works with `streamlit run` from anywhere

import streamlit as st

from frontend import theme
from frontend.api import RequestError, request
from frontend.sign_in import show_sign_in
from frontend.theme import IST, chip, html, tiles, urgency_chip, when


st.set_page_config(page_title="SetuHaul · Operations inbox", layout="wide")
theme.apply()
account = show_sign_in("operations")
st.title("Operations inbox")
state = st.session_state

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


def handle(result, success):
    """Show the outcome of an action; booking conflicts come back as a dict, not an error."""
    if isinstance(result, dict) and result.get("code") == "SLOT_CONFLICT":
        flash("warning", "Not done: " + "; ".join(result.get("reasons", ["the slot is no longer available"])))
    else:
        flash("success", success)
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
        st.caption("Nothing to book yet. Update the ETA, add a slot agreed with the warehouse, or record a hand-off.")
        return
    st.markdown(f"**{len(fits)} slot{'s' if len(fits) != 1 else ''} fit this load**")
    if not claimed:
        st.caption("Claim the case to book or offer a slot.")
    reason = st.text_input("Booking reason", value="Rescheduled after the driver's delay", key=f"reason-{case_id}")
    for slot in fits[:8]:
        with st.container(border=True):
            info, book, offer = st.columns([3, 1.2, 1.2], vertical_alignment="center")
            info.markdown(f'**{slot["window"]}** · Dock {slot["dock_code"]}')
            if book.button("Book for driver", key=f'book-{slot["slot_id"]}', type="primary", disabled=not claimed):
                result = request("POST", f"/operations/cases/{case_id}/book", json={
                    "slot_id": slot["slot_id"], "reason": reason or "Booked by operations",
                    "request_id": str(uuid.uuid4())})
                handle(result, f'Booked {slot["window"]} · Dock {slot["dock_code"]}. The driver has been told.')
            if offer.button("Offer to driver", key=f'offer-{slot["slot_id"]}', disabled=not claimed):
                result = request("POST", f"/operations/cases/{case_id}/offers",
                                 json={"slot_id": slot["slot_id"], "request_id": str(uuid.uuid4())})
                handle(result, f'Offered {slot["window"]}. It is held for the driver for 15 minutes.')


def show_update_eta(case_id, board, last_message, claimed, already_updated):
    shipment = board["shipment"]
    current = datetime.fromisoformat(shipment["eta"]).astimezone(IST) if shipment["eta"] else None
    suggestion, phrase = (None, None) if already_updated else suggested_eta(last_message, shipment["eta"])
    st.caption(f'ETA on file: {when(shipment["eta"])} · source {label(shipment["eta_source"] or "unknown")} · '
               f'{label(shipment["eta_confidence"])} confidence')
    if suggestion:
        st.info(f'Suggested from the driver’s message (“{phrase}”): {suggestion:%d %b, %H:%M} IST. Check it with the driver.')
    start = suggestion or current or datetime.now(IST)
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
                handle({}, f"ETA saved: {new_day:%d %b}, {new_time:%H:%M} IST. Slot search now uses it.")
    if not claimed:
        st.caption("Claim the case to update the ETA.")


def show_add_slot(case_id, board, claimed):
    shipment = board["shipment"]
    st.caption("Add capacity only after the warehouse has agreed it (staff, equipment, dock).")
    for contact in board["contacts"]:
        st.markdown(f'- **{contact["contact_name"]}** · {label(contact["contact_role"])} · {contact["phone"] or "no phone"}')
    docks = sorted(board["docks"], key=lambda d: (not d["compatible"], d["dock_code"]))
    eta = datetime.fromisoformat(shipment["eta"]).astimezone(IST) if shipment["eta"] else datetime.now(IST)
    with st.form(f"slot-{case_id}"):
        dock = st.selectbox("Dock", docks, format_func=lambda d: f'{d["dock_code"]} · {d["dock_type"].title()}'
                            + (" · suits this load" if d["compatible"] else ""))
        day, start, end = st.columns(3)
        slot_day = day.date_input("Date", value=eta.date() if eta.hour < 6 else eta.date() + timedelta(days=1))
        starts = start.time_input("Start (IST)", value=time(6, 0), step=900)
        ends = end.time_input("End (IST)", value=time(7, 0), step=900)
        agreed = st.text_input("Agreed with", placeholder="e.g. Neha Bansal, warehouse coordinator")
        if st.form_submit_button("Add slot", type="primary", disabled=not claimed):
            if not agreed.strip():
                st.warning("Say who agreed this capacity.")
            else:
                result = request("POST", f'/operations/facilities/{shipment["facility_id"]}/slots', json={
                    "dock_id": dock["dock_id"], "starts_at": local_iso(slot_day, starts),
                    "ends_at": local_iso(slot_day, ends), "reason": f"Agreed with {agreed}"})
                handle(result, f'Added {dock["dock_code"]} {slot_day:%d %b} {starts:%H:%M}–{ends:%H:%M}. '
                               "Open Find a slot to book it.")


def show_handoff(case_id, claimed):
    st.caption("Use this when no slot can be booked yet. The case stays open and the driver is told what happens next.")
    with st.form(f"handoff-{case_id}"):
        action = st.selectbox("What happens instead", list(HANDOFFS), format_func=HANDOFFS.__getitem__)
        note = st.text_input("Details for the driver", placeholder="e.g. Cold store at Sitapura has space")
        due = datetime.now(IST) + timedelta(hours=1)
        day, at = st.columns(2)
        next_day = day.date_input("Next update date", value=due.date())
        next_time = at.time_input("Next update time (IST)", value=time(due.hour, 0), step=900)
        if st.form_submit_button("Record hand-off", disabled=not claimed):
            if not note.strip():
                st.warning("Add details for the driver.")
            else:
                request("POST", f"/operations/cases/{case_id}/handoff", json={
                    "action": action, "note": note, "next_update_at": local_iso(next_day, next_time)})
                handle({}, "Hand-off recorded. The driver has been told.")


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
    tabs = st.tabs(["Conversation", "Find a slot", "Update ETA", "Add slot", "Hand-off", "Timeline"])
    with tabs[0]:
        show_conversation(case_id, claimed)
    with tabs[1]:
        show_find_slot(case_id, board, claimed and is_open)
    with tabs[2]:
        show_update_eta(case_id, board, last_message, claimed, already_updated)
    with tabs[3]:
        show_add_slot(case_id, board, claimed)
    with tabs[4]:
        show_handoff(case_id, claimed)
    with tabs[5]:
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
    if not queue:
        st.success("Nothing needs attention right now.")
        st.button("Refresh", key="refresh-empty")
        return
    by_id = {item["case_id"]: item for item in queue}
    left, right = st.columns([1, 2.6], gap="medium")
    with left:
        with st.container(border=True):
            top, refresh = st.columns([3, 2], vertical_alignment="center")
            top.markdown(f"**{len(queue)} need attention**")
            refresh.button("Refresh", key="refresh-queue")

            def describe(case_id):
                item = by_id[case_id]
                flag = ("Approval needed" if item["pending_proposal_id"]
                        else "Claimed" if item["owner_subject"] else "New")
                return f'{item["shipment_id"]} · {label(item["urgency"])} · {flag}'

            selected = st.radio("Cases", list(by_id), format_func=describe, key="queue-case",
                                label_visibility="collapsed")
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

import sys
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # works with `streamlit run` from anywhere

import streamlit as st

from frontend import theme
from frontend.api import RequestError, request
from frontend.sign_in import show_sign_in

IST = ZoneInfo("Asia/Kolkata")

st.set_page_config(page_title="SetuHaul · Dock appointments", layout="wide")
st.markdown("""
<style>
.stApp { background: #f3f6fa; color: #162738; }
.stApp [data-testid="stHeader"] { background: transparent; }
.block-container { max-width: 1160px; padding-top: 3rem; padding-bottom: 3rem; }
.dock-hero { background: #10283d; color: #fff; border-radius: 18px; padding: 26px 30px; }
.dock-hero strong { color: #9be3d6; font-size: .95rem; }
.dock-hero h1 { color: #fff; padding: 6px 0; font-size: clamp(1.65rem, 4vw, 2.5rem); }
.dock-hero p { margin: 0; color: #dce9f2; }
[data-testid="stVerticalBlockBorderWrapper"] { min-width: 0; }
[data-testid="stChatMessage"] { border-radius: 12px; }
@media (prefers-color-scheme: dark) {
  .stApp { background: var(--background-color, #f3f6fa); color: var(--text-color, #162738); }
}
</style>
<div class="dock-hero">
  <strong>SetuHaul</strong>
  <h1>Dock appointments</h1>
  <p>Find a later receiving window when your trip is delayed.</p>
</div>
""", unsafe_allow_html=True)

account = show_sign_in("driver")
state = st.session_state
state.setdefault("workflows", {})


from frontend.theme import REFRESH


@st.fragment(run_every=REFRESH)
def watch_driver():
    """Show coordinator replies, offers and booking changes without a manual refresh."""
    during_click = theme.during_page_run()   # a rerun now would swallow the click being handled
    try:
        signature = (len(request("GET", "/driver/conversation")),
                     tuple(item["offer_id"] for item in request("GET", "/driver/offers")))
    except RequestError:
        return
    previous = state.get("driver_signature")
    state.driver_signature = signature
    if not during_click and previous is not None and previous != signature:
        state.driver_toast = ("Operations is holding a slot for you" if len(signature[1]) > len(previous[1])
                              else "New update from operations")
        st.rerun()


theme.mark_page_run()
watch_driver()
if toast := state.pop("driver_toast", None):
    st.toast(toast)



def local_time(value):
    return datetime.fromisoformat(value).astimezone(IST)


def timestamp(value):
    return local_time(value).strftime("%d %b · %H:%M IST") if value else "Unavailable"


def window(slot):
    start, end = slot.get("slot_start_ts"), slot.get("slot_end_ts")
    if not start or not end:
        return "Receiving window unavailable"
    finish = local_time(end)
    if local_time(start).date() != finish.date():
        return f"{timestamp(start)} – {timestamp(end)}"
    return f"{local_time(start):%d %b · %H:%M}–{finish:%H:%M} IST"


def find_options(shipment_id, workflow):
    result = request("GET", f"/shipments/{shipment_id}/slots")
    if result["code"] not in {"OK", "NO_FEASIBLE_SLOT"}:
        raise RequestError(result.get("message", "Could not load receiving windows."))
    workflow.update(options=result["options"], hold_keys={})


def ask_operations(shipment_id, slot_id=None):
    case = request("POST", f"/shipments/{shipment_id}/cases", json={})
    proposal = request("POST", f'/cases/{case["case_id"]}/proposals', json={"slot_id": slot_id})
    state.workflows[shipment_id]["notice"] = (
        f'Request {proposal["proposal_id"]} is awaiting coordinator approval.'
        if proposal.get("proposal_id") else
        f'Operations case {case["case_id"]} is open. No replacement has been confirmed.'
    )


def show_scheduler(shipment_id, workflow, needs_approval):
    st.subheader("Replacement appointment")
    notice = workflow.pop("notice", None)
    if notice:
        st.warning(notice)

    appointment = workflow.get("appointment")
    if appointment:
        st.success("Replacement appointment confirmed")
        st.write(window(workflow["selected_slot"]))
        st.caption(f'{appointment["appointment_id"]} · Dock {workflow["selected_slot"]["dock_id"]}')
        return

    hold = workflow.get("hold")
    if hold:
        slot = workflow["selected_slot"]
        st.info(f'Held until {timestamp(hold["expires_at"])}')
        st.write(f'**{window(slot)}** · Dock {slot["dock_id"]}')
        st.caption("Your confirmed appointment stays in place until review is complete."
                   if needs_approval else "Confirm to book this window, or release it to choose another.")
        confirm, release = st.columns(2)
        if confirm.button("Request approval" if needs_approval else "Confirm appointment",
                          type="primary", key=f"confirm-{shipment_id}"):
            if needs_approval:
                ask_operations(shipment_id, slot["slot_id"])
                workflow.pop("hold", None)
                workflow.pop("options", None)
                st.rerun()
            result = request("POST", "/confirmations", json={
                "hold_id": hold["hold_id"], "idempotency_key": workflow["confirm_key"],
            })
            if result.get("appointment"):
                workflow["appointment"] = result["appointment"]
            elif result["code"] == "APPROVAL_REQUIRED":
                ask_operations(shipment_id, slot["slot_id"])
                workflow.pop("hold", None)
                workflow.pop("options", None)
            elif result["code"] in {"SLOT_CONFLICT", "HOLD_NOT_ACTIVE", "NOT_FOUND"}:
                workflow.pop("hold")
                workflow.pop("options", None)
                workflow["notice"] = "The hold is no longer available. Search for another window."
            else:
                raise RequestError("Could not confirm this appointment.")
            st.rerun()
        if release.button("Release hold", key=f"release-{shipment_id}"):
            result = request("DELETE", f'/holds/{hold["hold_id"]}')
            if result["code"] not in {"RELEASED", "NOT_FOUND"}:
                raise RequestError("Could not release this hold. Retry before selecting another window.")
            workflow.pop("hold")
            workflow.pop("options", None)
            st.rerun()
        return

    searched = "options" in workflow
    st.caption("Search uses the shipment’s latest ETA on file.")
    if st.button("Refresh options" if searched else "Find later slots", type="primary", key=f"search-{shipment_id}"):
        find_options(shipment_id, workflow)
        st.rerun()
    if not searched:
        return
    if not workflow["options"]:
        st.warning("No compatible open windows were found.")
        if st.button("Ask operations to review", key=f"escalate-{shipment_id}"):
            ask_operations(shipment_id)
            st.rerun()
        return

    st.caption("Windows can change until you place a hold.")
    for slot in workflow["options"]:
        slot_id = slot["slot_id"]
        with st.container(border=True):
            detail, action = st.columns([3, 1], vertical_alignment="center")
            detail.markdown(f"**{window(slot)}**")
            detail.caption(f'Dock {slot["dock_id"]}')
            if action.button("Hold slot", key=f"hold-{shipment_id}-{slot_id}"):
                key = workflow["hold_keys"].setdefault(slot_id, str(uuid.uuid4()))
                result = request("POST", "/holds", json={
                    "shipment_id": shipment_id, "slot_id": slot_id, "idempotency_key": key,
                })
                hold = result.get("hold")
                if hold and hold["status"] == "ACTIVE":
                    workflow.update(hold=hold, selected_slot=slot, confirm_key=str(uuid.uuid4()))
                else:
                    workflow.pop("options")
                    workflow["notice"] = result.get("message") or "This window is no longer available. Refresh your options."
                st.rerun()


try:
    shipments = request("GET", "/shipments").get("shipments", [])
except RequestError as exc:
    st.error(str(exc))
    st.stop()

if not shipments:
    st.info("This driver has no active shipments.")
    st.stop()

overview, scheduling = st.columns([2, 3], gap="large")
with overview:
    with st.container(border=True):
        st.subheader("Shipment")
        by_id = {item["shipment_id"]: item for item in shipments}
        shipment_id = st.selectbox(
            "Select shipment", list(by_id), key=f'shipment-{account["driver_id"]}',
            format_func=lambda item: f'{item} · {by_id[item]["destination_facility_id"]}',
        )
        shipment = by_id[shipment_id]
        st.caption("Latest ETA on file")
        st.write(f'**{timestamp(shipment["latest_eta_ts"])}**')
        st.caption("Current appointment")
        st.write(f'**{window(shipment)}**' if shipment.get("appointment_id") else "No appointment on file")
        if shipment.get("dock_id"):
            st.caption(f'Dock {shipment["dock_id"]} · {shipment["appointment_status"].replace("_", " ").title()}')

with scheduling:
    with st.container(border=True):
        try:
            show_scheduler(shipment_id, state.workflows.setdefault(shipment_id, {}),
                           shipment.get("appointment_status") == "CONFIRMED")
        except RequestError as exc:
            st.error(str(exc))

AUTHOR = {"driver": ("user", None), "assistant": ("assistant", "SetuHaul assistant"),
          "coordinator": ("assistant", "Operations coordinator"), "system": ("assistant", "SetuHaul")}

with st.container(border=True):
    st.subheader("Chat")
    st.caption("Tell us what happened or ask about later windows. "
               "If operations is handling your shipment, the coordinator sees this chat too.")
    try:
        for offer in request("GET", "/driver/offers"):
            with st.container(border=True):
                st.markdown(f'**Operations is holding a slot for {offer["shipment_id"]}**  \n'
                            f'{offer["window"]} · Dock {offer["dock_code"]}')
                st.caption(f'Held for you until {timestamp(offer["expires_at"])}. Accept to book it.')
                accept, decline = st.columns(2)
                if accept.button("Accept slot", key=f'accept-{offer["offer_id"]}', type="primary"):
                    result = request("POST", f'/offers/{offer["offer_id"]}/accept',
                                     json={"request_id": str(uuid.uuid4())})
                    if result.get("code") in {"CONFIRMED", "IDEMPOTENT_REPLAY"}:
                        st.rerun()
                    st.warning("That slot is no longer available. Operations will find another.")
                if decline.button("Decline", key=f'decline-{offer["offer_id"]}'):
                    request("POST", f'/offers/{offer["offer_id"]}/decline', json={"request_id": str(uuid.uuid4())})
                    st.rerun()
        open_case = next((item for item in request("GET", f"/shipments/{shipment_id}/cases")
                          if item["status"] == "OPEN"), None)
        if open_case:
            st.info(f'Operations case {open_case["case_id"]} is open for {shipment_id}. '
                    f'Next update due {timestamp(open_case["next_update_at"])}.')
            st.button("Refresh updates", key=f'refresh-{open_case["case_id"]}')
        for item in request("GET", "/driver/conversation"):
            role, name = AUTHOR.get(item["author"], ("assistant", "SetuHaul"))
            with st.chat_message(role):
                if name:
                    st.caption(name)
                st.write(item["message"])
    except RequestError as exc:
        st.error(str(exc))
    if prompt := st.chat_input("Describe the delay or ask a question", max_chars=4000):
        try:
            request("POST", "/chat", json={
                "message": prompt, "request_id": str(uuid.uuid4()), "shipment_id": shipment_id,
            })
            st.rerun()
        except RequestError as exc:
            st.error(str(exc))

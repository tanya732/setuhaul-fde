import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # works with `streamlit run` from anywhere

import streamlit as st

from frontend.api import RequestError, request
from frontend.sign_in import show_sign_in


st.set_page_config(page_title="SetuHaul · Operations inbox", layout="wide")
show_sign_in("operations")
st.title("Operations inbox")
state = st.session_state


def label(code):
    return code.replace("_", " ").capitalize()


def show_conversation(case_id, claimed):
    st.subheader("Driver conversation")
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


def show_case(case_id, can_resolve=True):
    case = request("GET", f"/operations/cases/{case_id}")
    st.subheader(f'{case["shipment_id"]} · {case["status"].title()}')
    st.caption(f'{case["facility_id"]} · Next update due {case["next_update_at"]}')
    evidence = case["evidence"]
    st.write(f'ETA {evidence["eta"] or "Unverified"} · {evidence["eta_confidence"]} confidence')
    st.write(f'Unload by {evidence["latest_unload_by"] or "Unverified"}')
    st.caption(label(evidence["schedule_coverage"]))
    if evidence["reason_codes"]:
        st.write("Reasons: " + ", ".join(label(code).lower() for code in evidence["reason_codes"]))
    if case["owner_subject"]:
        st.caption(f'Assigned to {case["owner_subject"]}')
    is_open = case["status"] == "OPEN"
    if is_open and not case["owner_subject"]:
        if st.button("Claim case", key=f"claim-{case_id}"):
            request("POST", f"/operations/cases/{case_id}/claim")
            st.rerun()
    show_conversation(case_id, is_open and bool(case["owner_subject"]))
    if is_open and can_resolve:
        with st.form(f"resolve-{case_id}"):
            reason = st.text_input("Reason for closing", max_chars=1000)
            if st.form_submit_button("Resolve case"):
                if not reason.strip():
                    st.warning("Enter a reason for closing the case.")
                else:
                    request("POST", f"/operations/cases/{case_id}/resolve", json={"reason": reason})
                    state.decision_result = f"Case {case_id} · Resolved"
                    st.rerun()
    with st.expander("Case timeline"):
        for item in case["timeline"]:
            st.write(f'{item["created_at"]} · {label(item["action"])} · {item["actor_subject"]}')


def show_proposal(proposal_id):
    proposal = request("GET", f"/operations/approvals/{proposal_id}")
    st.subheader(f'Approval {proposal_id} · {label(proposal["urgency"])} · {proposal["status"].title()}')
    st.write(proposal["reason"])
    st.caption(f'Review by {proposal["expires_at"]}')
    for move in proposal["moves"]:
        with st.container(border=True):
            st.markdown(f'**{move["shipment_id"]}**')
            old, new = move["from_slot"], move["to_slot"]
            if old:
                st.write(f'Current · {old["slot_start_ts"]} to {old["slot_end_ts"]} · {old["dock_code"]}')
            st.write(f'Proposed · {new["slot_start_ts"]} to {new["slot_end_ts"]} · {new["dock_code"]}')
            st.caption(f'Unload by {move["latest_unload_by"] or "Unverified"}')
    if not proposal["notifications"]:
        st.caption("No alert channel is configured for this request.")
    for notice in proposal["notifications"]:
        st.caption(f'Alert · {notice["channel"].title()} · {notice["status"].title()} · {notice["attempts"]} attempts')
    for item in proposal["timeline"]:
        st.caption(f'{item["created_at"]} · {label(item["action"])} · {item["actor_subject"]}')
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
                        "decision": decision, "reason": reason, "request_id": str(uuid.uuid4()),
                    })
                    st.query_params["proposal"] = proposal_id
                    state.decision_result = f'{proposal_id} · {result["status"].title()}'
                    st.rerun()
    return proposal


def show_queue():
    _, refresh = st.columns([4, 1])
    refresh.button("Refresh", key="refresh-queue")
    queue = request("GET", "/operations/queue")
    if not queue:
        st.success("Nothing needs attention right now.")
        return
    st.caption(f"{len(queue)} open case{'s' if len(queue) != 1 else ''}. "
               "Pending approvals first, then most urgent.")
    by_id = {item["case_id"]: item for item in queue}

    def describe(case_id):
        item = by_id[case_id]
        flag = "Approval needed" if item["pending_proposal_id"] else ("Claimed" if item["owner_subject"] else "New")
        return f'{item["shipment_id"]} · {label(item["urgency"])} · {flag}'

    selected = st.selectbox("Case", list(by_id), format_func=describe)
    item = by_id[selected]
    if item["last_driver_message"]:
        st.info(f'Driver {item["driver_id"]}: “{item["last_driver_message"]}”')
    if item["pending_proposal_id"]:
        show_proposal(item["pending_proposal_id"])
        st.divider()
    show_case(selected, can_resolve=not item["pending_proposal_id"])


def show_approvals():
    filters, actions = st.columns([3, 1])
    status = filters.selectbox("Status", ["PENDING", "ALL", "COMMITTED", "REJECTED", "STALE", "EXPIRED"])
    actions.button("Refresh inbox")
    approvals = request("GET", "/operations/approvals", params={} if status == "ALL" else {"status": status})
    if not approvals:
        st.info("No approval requests match this view.")
    ids = [item["proposal_id"] for item in approvals]
    linked = st.query_params.get("proposal")
    if linked and linked not in ids:
        ids.insert(0, linked)
    if not ids:
        return
    proposal_id = st.selectbox("Approval request", ids, index=ids.index(linked) if linked in ids else 0)
    proposal = show_proposal(proposal_id)
    with st.expander("Linked case and messages"):
        show_case(proposal["case_id"], can_resolve=False)


if result := state.pop("decision_result", None):
    st.info(result)

try:
    view = st.segmented_control("Inbox view", ["Needs attention", "Approvals", "All cases"],
                                default="Needs attention") or "Needs attention"
    if view == "All cases":
        cases = request("GET", "/operations/cases")
        if not cases:
            st.info("No cases for this facility.")
        else:
            labels = {case["case_id"]: f'{case["shipment_id"]} · {case["case_id"]} · {case["status"]}' for case in cases}
            selected = st.selectbox("Case", list(labels), format_func=labels.__getitem__)
            show_case(selected)
    elif view == "Approvals":
        show_approvals()
    else:
        show_queue()
except RequestError as exc:
    st.error(str(exc))

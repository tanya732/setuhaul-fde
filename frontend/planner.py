"""Warehouse planner screen: answer capacity requests, see the docks, manage closures."""
from datetime import datetime, time, timedelta
from html import escape

import streamlit as st

from frontend import theme
from frontend.api import request
from frontend.theme import IST, chip, html, urgency_chip, when


def _iso(day, at):
    return datetime.combine(day, at, IST).isoformat()


def _flash(kind, text):
    st.session_state.planner_flash = (kind, text)
    st.rerun()


def show_requests():
    pending = request("GET", "/warehouse/capacity-requests", params={"status": "PENDING"})
    if not pending:
        st.success("No capacity requests are waiting.")
    for item in pending:
        needs = (f'{item["required_dock_type"].title()}'
                 + (" · refrigerated" if item["temperature_control_required"] else "")
                 + f' · {item["load_weight_kg"]:,} kg · {item["expected_unload_min"]} min to unload')
        with st.container(border=True):
            html(f'<b style="font-size:1.05rem">Dock {escape(item["dock_code"])} · {escape(item["window"])}</b> '
                 f'{urgency_chip(item["urgency"])}'
                 + (chip("Overdue", "pink") if item["overdue"] else chip(f'Answer by {when(item["answer_by"], False)}', "amber"))
                 + f'<div class="sh-muted">For {escape(item["shipment_id"])} · {escape(needs)}</div>'
                 f'<div class="sh-muted">“{escape(item["note"])}” · asked by {escape(item["requested_by"])}</div>')
            with st.form(f'decide-{item["request_id"]}'):
                reason = st.text_input("Reason", placeholder="e.g. Reefer crew in early / No crew before 08:00")
                start = datetime.fromisoformat(item["starts_at"]).astimezone(IST)
                suggest = st.checkbox("Suggest another time (when rejecting)")
                day, begin, end = st.columns(3)
                s_day = day.date_input("Suggested date", value=start.date())
                s_start = begin.time_input("Suggested start", value=(start + timedelta(hours=2)).time(), step=900)
                s_end = end.time_input("Suggested end", value=(start + timedelta(hours=3)).time(), step=900)
                approve, reject = st.columns(2)
                decision = None
                if approve.form_submit_button("Approve", type="primary"):
                    decision = "approve"
                if reject.form_submit_button("Reject"):
                    decision = "reject"
                if decision:
                    if not reason.strip():
                        st.warning("Enter a reason.")
                    else:
                        body = {"decision": decision, "reason": reason}
                        if decision == "reject" and suggest:
                            body.update(suggested_start=_iso(s_day, s_start), suggested_end=_iso(s_day, s_end))
                        result = request("POST", f'/warehouse/capacity-requests/{item["request_id"]}/decision',
                                         json=body)
                        _flash("success", f'{item["window"]} · {result["code"].title()}. The coordinator can see it.')
    decided = request("GET", "/warehouse/capacity-requests")
    decided = [item for item in decided if item["status"] != "PENDING"]
    if decided:
        with st.expander(f"Answered requests ({len(decided)})"):
            for item in decided[:30]:
                st.write(f'{item["window"]} · Dock {item["dock_code"]} · {item["status"].title()} · '
                         f'{item["decision_reason"]} ({item["decided_by"]})')


def show_board(facility_id):
    st.caption("Every dock and slot at the facility. Hover a cell for its time.")
    html(theme.dock_board(request("GET", f"/warehouse/facilities/{facility_id}/board"), for_load=False))


def show_closures(facility_id):
    closures = request("GET", f"/operations/facilities/{facility_id}/closures")
    active = [c for c in closures if not c["cleared_at"]]
    if not active:
        st.success("No active closures.")
    for closure in active:
        with st.container(border=True):
            where = closure["dock_id"] or closure["scope"].title()
            info, clear = st.columns([4, 1], vertical_alignment="center")
            info.markdown(f'**{where}** · {when(closure["starts_at"])} → {when(closure["ends_at"]) if closure["ends_at"] else "until cleared"}  \n'
                          f'{closure["reason"]} · reported by {closure["reported_by"]}')
            if clear.button("Clear", key=f'clear-{closure["closure_id"]}'):
                request("POST", f'/operations/facilities/{facility_id}/closures/{closure["closure_id"]}/clear')
                _flash("success", "Closure cleared. Searches use the dock again.")
    docks = request("GET", f"/warehouse/facilities/{facility_id}/board")["docks"]
    with st.form("report-closure"):
        st.markdown("**Report a closure**")
        scope = st.selectbox("What is closed", ["dock", "gate", "facility"], format_func=str.title)
        dock = st.selectbox("Dock (for a dock closure)", docks, format_func=lambda d: f'{d["dock_code"]} · {d["dock_type"].title()}')
        now = datetime.now(IST)
        day, start, end = st.columns(3)
        c_day = day.date_input("From date", value=now.date())
        c_start = start.time_input("From", value=time(now.hour, 0), step=900)
        c_end = end.time_input("Until (same day)", value=time(min(now.hour + 2, 23), 0), step=900)
        reason = st.text_input("Reason", placeholder="e.g. Leveller broken")
        if st.form_submit_button("Report closure"):
            if not reason.strip():
                st.warning("Enter a reason.")
            else:
                request("POST", f"/operations/facilities/{facility_id}/closures", json={
                    "scope": scope, "dock_id": dock["dock_id"] if scope == "dock" else None,
                    "starts_at": _iso(c_day, c_start), "ends_at": _iso(c_day, c_end), "reason": reason})
                _flash("success", "Closure reported. Slot searches now avoid it.")


def show_planner(account):
    facility_id = account["facility_id"]
    html(f'<div class="sh-bar"><b>Warehouse · {escape(facility_id)}</b>'
         f'<span class="sh-muted">Signed in as {escape(account["subject"])}</span></div>')
    if note := st.session_state.pop("planner_flash", None):
        getattr(st, note[0])(note[1])
    view = st.segmented_control("Planner view", ["Capacity requests", "Dock day view", "Closures"],
                                default="Capacity requests", key="planner-view",
                                label_visibility="collapsed") or "Capacity requests"
    if view == "Dock day view":
        show_board(facility_id)
    elif view == "Closures":
        show_closures(facility_id)
    else:
        show_requests()

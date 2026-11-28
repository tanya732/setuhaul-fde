"""Role-specific sign-in for the driver app and coordinator inbox."""
import uuid

import streamlit as st

from frontend.api import RequestError, request


ACCOUNT_ID = {"driver": "driver_id", "operations": "facility_id"}
DEMO_ACCOUNTS = {
    "driver": ("DRV013", "DRV015", "DRV007", "DRV001"),
    "operations": ("FAC-JAI-01", "FAC-GGN-01"),
}


def verified_identity(role, token=None):
    account = request("GET", "/auth/me", token=token)
    if account.get("role") != role or not account.get(ACCOUNT_ID[role]):
        message = ("Sign in with a driver account." if role == "driver"
                   else "Sign in with a coordinator account assigned to a facility.")
        raise RequestError(message, 403)
    return account


def show_sign_in(role):
    state = st.session_state
    role_name = "Driver" if role == "driver" else "Coordinator"
    if state.get("token"):
        try:
            account = verified_identity(role)
        except RequestError as exc:
            if exc.status not in {401, 403}:
                st.error(str(exc))
                st.stop()
            state.clear()
            st.warning(str(exc))
        else:
            label, action = st.columns([4, 1], vertical_alignment="center")
            label.caption(f'{role_name} · {account[ACCOUNT_ID[role]]} · {account["subject"]}')
            if action.button("Sign out"):
                state.clear()
                st.query_params.clear()
                st.rerun()
            return account

    _, center, _ = st.columns([1, 2, 1])
    with center, st.container(border=True):
        st.header(f"{role_name} sign-in")
        st.caption("View your shipments and message operations."
                   if role == "driver" else "Review cases and decide appointment requests.")
        try:
            demo_enabled = request("GET", "/health").get("demo_sign_in")
        except RequestError as exc:
            st.error(str(exc))
            st.stop()
        if demo_enabled is None:
            st.error("The running FastAPI server predates demo sign-in. Restart it from this project, then refresh.")
            st.stop()
        if role == "driver":
            # Nothing issues driver tokens in this prototype, so drivers only get demo sign-in.
            # A real deployment would use phone-number sign-in through an identity provider.
            if not demo_enabled:
                st.info("Driver sign-in needs demo mode in this prototype (SETUHAUL_AUTH_MODE=demo).")
                st.stop()
            method = "Demo account"
        else:
            if not demo_enabled:
                st.info("This server has demo sign-in disabled. Use an issued access token.")
            method = st.radio("Sign-in method", ("Demo account", "Access token"),
                              horizontal=True) if demo_enabled else "Access token"
        with st.form(f"{role}-sign-in"):
            if method == "Demo account":
                account_id = st.selectbox("Driver ID" if role == "driver" else "Assigned facility",
                                          DEMO_ACCOUNTS[role])
                st.caption("Demo accounts are for local testing.")
            else:
                entered_token = st.text_input("Access token", type="password")
            if st.form_submit_button("Sign in", type="primary"):
                try:
                    if method == "Demo account":
                        subject_prefix = "driver" if role == "driver" else "coordinator"
                        token = request("POST", "/dev/token", json={
                            "subject": f"{subject_prefix}-{account_id.lower()}",
                            "role": role,
                            "driver_id": account_id if role == "driver" else None,
                            "facility_id": account_id if role == "operations" else None,
                        })["access_token"]
                    else:
                        token = entered_token.strip()
                        if not token:
                            raise RequestError("Enter your access token.")
                    verified_identity(role, token)
                    state.clear()
                    state.token = token
                    state.session_id = str(uuid.uuid4())
                    st.rerun()
                except RequestError as exc:
                    st.error(str(exc))
    st.stop()

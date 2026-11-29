"""Sign-in for the driver app and the operations app (coordinators and warehouse planners)."""
import uuid

import streamlit as st

from frontend.api import RequestError, request


ACCOUNT_ID = {"driver": "driver_id", "operations": "facility_id", "warehouse_planner": "facility_id"}
# Which account roles each app accepts. The operations app shows a different screen per role.
APP_ROLES = {"driver": ("driver",), "operations": ("operations", "warehouse_planner")}
ROLE_NAMES = {"driver": "Driver", "operations": "Coordinator", "warehouse_planner": "Warehouse planner"}
SUBJECT_PREFIX = {"driver": "driver", "operations": "coordinator", "warehouse_planner": "planner"}
DEMO_ACCOUNTS = {
    "driver": ("DRV015", "DRV013", "DRV007", "DRV004", "DRV012", "DRV010", "DRV014", "DRV001"),
    "operations": ("FAC-JAI-01", "FAC-GGN-01"),
}


def verified_identity(app, token=None):
    account = request("GET", "/auth/me", token=token)
    role = account.get("role")
    if role not in APP_ROLES[app] or not account.get(ACCOUNT_ID.get(role, "")):
        message = ("Sign in with a driver account." if app == "driver" else
                   "Sign in with a coordinator account or a warehouse planner account assigned to a facility.")
        raise RequestError(message, 403)
    return account


def show_sign_in(role):
    """`role` names the app: "driver" or "operations"."""
    state = st.session_state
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
            label.caption(f'{ROLE_NAMES[account["role"]]} · {account[ACCOUNT_ID[account["role"]]]} · '
                          f'{account["subject"]}')
            if action.button("Sign out"):
                state.clear()
                st.query_params.clear()
                st.rerun()
            return account

    _, center, _ = st.columns([1, 2, 1])
    with center, st.container(border=True):
        st.header("Driver sign-in" if role == "driver" else "Operations sign-in")
        st.caption("View your shipments and message operations." if role == "driver" else
                   "Coordinators handle driver cases. Warehouse planners approve dock capacity.")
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
            account_role = role
            if method == "Demo account":
                if role == "operations":
                    account_role = st.radio("I am a", APP_ROLES[role], format_func=ROLE_NAMES.__getitem__,
                                            horizontal=True)
                account_id = st.selectbox("Driver ID" if role == "driver" else "Assigned facility",
                                          DEMO_ACCOUNTS[role])
                st.caption("Demo accounts are for local testing.")
            else:
                entered_token = st.text_input("Access token", type="password")
            if st.form_submit_button("Sign in", type="primary"):
                try:
                    if method == "Demo account":
                        token = request("POST", "/dev/token", json={
                            "subject": f"{SUBJECT_PREFIX[account_role]}-{account_id.lower()}",
                            "role": account_role,
                            "driver_id": account_id if account_role == "driver" else None,
                            "facility_id": None if account_role == "driver" else account_id,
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

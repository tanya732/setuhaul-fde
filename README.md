# SetuHaul FDE Challenge

A conversational dock-rescheduling prototype for delayed truck drivers. The agent interprets conversation and calls typed tools. Deterministic services and SQLite transactions own feasibility, holds, confirmation and concurrency integrity.

## Repository layout

```text
backend/             FastAPI, auth/RBAC, agent loop, tools and database layer
frontend/            Separate Streamlit HTTP client
data/setuhaul.db     Working copy of the supplied snapshot
sql/                 Runtime migration and evidence queries
docs/                Architecture, data audit, decisions and SQL guide
tests/               Tool, authorization and concurrency proof
```

## Quick start

Python 3.12 is recommended.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -m uvicorn backend.app:app --host 127.0.0.1 --port 8080
```

In a second terminal:

```bash
source .venv/bin/activate
python -m streamlit run frontend/app.py
```

Open `http://localhost:8501`. FastAPI documentation is at `http://127.0.0.1:8080/docs`.

In Streamlit, connect a demo driver and select a shipment. **Find later slots** verifies receiving hours, arrival, unloading duration, handling needs, and closures. When no safe window exists, **Ask operations to review** opens a case. If a shipment already has a confirmed booking, changing it requires coordinator approval.

For the multi-day closure scenario with a feasible priority move, run the [scenario walkthrough](docs/SCENARIO_RUN.md). It uses a separate database and includes the driver app, coordinator inbox, and simulated alert worker.

If shipment loading returns `GET /shipments` with HTTP 404, restart Uvicorn from this checkout and verify the route is listed at `http://127.0.0.1:8080/docs`. If you configured `SETUHAUL_API_URL`, check the docs on that server instead. To investigate a failed request, look up the trace ID shown in Streamlit in the Streamlit and Uvicorn terminal logs. Uvicorn logs include the matched route, status, and duration.

## Agent modes

The default `SETUHAUL_AGENT_MODE=deterministic` runs without a paid model and is suitable for repeatable demonstrations and tests. It still calls the real operational tools.

Set `SETUHAUL_AGENT_MODE=llm` and configure `OPEN_ROUTER_API_KEY` to enable the complete SystemMessage → AIMessage → tool call → ToolMessage loop. The loop is bounded to eight model rounds.

## Authentication

The driver app and operations inbox each open to a sign-in screen. Start the
driver app on port 8501 and the coordinator app with
`python -m streamlit run frontend/coordinator.py --server.port 8502`.
With demo mode enabled, choose a driver ID or an assigned coordinator
facility. Each app also accepts an issued access token. FastAPI verifies the
identity and role before showing the dashboard. Drivers see their own
shipments, and coordinators see approval requests for their assigned facility.

If driver chat reports HTTP 404 for `GET /shipments/{shipment_id}/cases`,
restart FastAPI from this checkout and verify that the route is listed at
`http://127.0.0.1:8080/docs`, or on the server configured in
`SETUHAUL_API_URL`.

For production, replace local HS256 verification with an OAuth/OIDC provider's JWKS verification. Do not enable `/dev/token` outside demo mode.

## Concurrency guarantee

Holding and confirming capacity use `BEGIN IMMEDIATE`, shared feasibility checks, and the existing partial unique indexes. An approved single-move proposal rechecks both shipments and commits both appointment changes and their audit records in one transaction. Stale decisions preserve the original bookings.

Run the proof:

```bash
pytest -q
```

## SQL evidence

```bash
sqlite3 -header -column data/setuhaul.db < sql/audit_queries.sql
```

See [docs/SQL_GUIDE.md](docs/SQL_GUIDE.md) before interpreting zero-row results.

## Safety boundary

The model does not decide dock compatibility, allocation priority, active ownership, penalties or safety. Human takeover is required for no-slot cases, contradictory evidence, regulated/safety decisions, commercial disputes and policy overrides.


# SetuHaul FDE Challenge

A conversational dock-rescheduling prototype for delayed truck drivers. The agent interprets conversation and calls typed tools. Deterministic services and SQLite transactions own feasibility, holds, confirmation and concurrency integrity.

## Submission

1. [Problem definition and data audit PDF](submit/PDS_Data_Audit.pdf) with [read-only evidence queries](submit/data_audit.sql). [Editable text](docs/DATA_AUDIT.md)
2. [Decision register PDF](submit/Decision_Register.pdf) with evidence for each decision in the brief. [Editable text](docs/DECISION_REGISTER.md)
3. [Working prototype links and run command](submit/03_working_prototype.md) · [Live Render demo](https://setuhaul-fde.onrender.com/driver/) · [Architecture](docs/ARCHITECTURE.md)
4. [Four-scenario replay](submit/04_scenario_run.md), ending in a single unresolved escalation.
5. [Integrity proof](submit/05_integrity_proof.md) from competing API requests.
6. [One-page client readout](submit/06_client_readout.pdf) for operations and warehouse planning. [Editable text](docs/CLIENT_READOUT.md)

The [optional facility scheduling comparison](submit/07_scheduling_tool.md) includes the supplied snapshot and a labeled what-if.

Reproduce the submission evidence from the project root with the installed virtual environment:

```bash
.venv/bin/python -m scripts.scenario_run
.venv/bin/python -m scripts.integrity_proof
.venv/bin/python -m scripts.compare_dispatch
.venv/bin/python -m pytest -q
sqlite3 -bail -readonly -header -column data/setuhaul.db < submit/data_audit.sql
```

Each replay uses its own working copy. The scripted scenario uses deterministic chat and the August demo clock. For a recording, follow the scenario order and show the driver’s status after each action. End the workflow on DRV015’s open handoff, then show the race result separately.

## Repository layout

```text
backend/             FastAPI, auth/RBAC, agent loop, tools and database layer
frontend/            Separate Streamlit HTTP client
data/setuhaul.db     The supplied snapshot (read-only; the app refuses to write to it)
data/runtime/        The app's working copy, created on first start (git-ignored)
sql/                 Runtime migration and evidence queries
docs/                Architecture, data audit, decisions and SQL guide
tests/               Tool, authorization and concurrency proof
```

## Run it (one command)

```bash
./run.sh
```

This creates `.venv` and installs the requirements on first run, copies `.env.example` to `.env` if needed, then starts the API (http://127.0.0.1:8080/docs), the driver app (http://localhost:8501) and the operations app for coordinators and warehouse planners (http://localhost:8502). Ctrl-C stops all three. Requires Python 3.12.

## Library versions

The submission was verified with Python 3.14.8 and its bundled SQLite 3.53.4. Python 3.12 remains the recommended launcher version.

| Library | Version | Used for |
|---|---|---|
| fastapi | 0.118.0 | API |
| uvicorn | 0.37.0 | API server |
| starlette | 0.48.0 | (installed by FastAPI) |
| pydantic | 2.14.4 | request/response validation |
| langchain-core | 1.6.10 | message types, tool calling |
| langchain-openai | 1.7.2 | OpenRouter-compatible chat model (`llm` mode) |
| streamlit | 1.67.0 | driver and operations apps |
| httpx | 0.28.1 | app → API calls |
| PyJWT | 2.15.1 | demo access tokens |
| python-dotenv | 1.2.4 | `.env` loading |
| pytest | 8.4.2 | tests |

`requirements.txt` declares supported dependency versions. The table lists the installed versions used for verification.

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

The API creates `data/runtime/setuhaul-runtime.db` from the supplied snapshot the first time it starts, and all bookings, holds and cases are written there. To start over with clean data, stop the API and run:

```bash
python -m scripts.reset_runtime_db
```

For a recording, start the demo with the 4 August clock and a fresh working copy:

```bash
SETUHAUL_DEMO_START=2026-08-04T16:00:00+05:30 \
SETUHAUL_DB_PATH="$(mktemp -d)/setuhaul-demo.db" \
bash ./run.sh
```

The clock advances while the backend is running. Case deadlines, holds, and warehouse response times use this clock. Start a fresh working copy when restarting a recording from the same start time. Existing case history keeps its original timestamps. With `SETUHAUL_DEMO_START` unset, the app uses the current date and time.

In the driver app, sign in as a demo driver and pick a shipment. Describe the problem in the chat ("tyre burst, about 2 hours late"). The assistant looks for later windows, and a reported problem opens an operations case so the coordinator sees it. **Find later slots** checks receiving hours, arrival, unloading time, handling needs and closures. If a shipment already has a booking (confirmed or pending), changing it needs coordinator approval.

Each driver has one conversation, saved under their driver ID. It survives sign-out, refresh and new sessions, and coordinator replies appear in it. Refreshing the browser signs you out (Streamlit keeps the sign-in in the browser session), but the history is still there after you sign back in.

For the multi-day closure scenario with a feasible priority move, run the [scenario walkthrough](docs/SCENARIO_RUN.md). It uses a separate database and includes the driver app, coordinator inbox, and simulated alert worker.

If shipment loading returns `GET /shipments` with HTTP 404, restart Uvicorn from this checkout and verify the route is listed at `http://127.0.0.1:8080/docs`. If you configured `SETUHAUL_API_URL`, check the docs on that server instead. To investigate a failed request, look up the trace ID shown in Streamlit in the Streamlit and Uvicorn terminal logs. Uvicorn logs include the matched route, status, and duration.

## Agent modes

The default `SETUHAUL_AGENT_MODE=deterministic` runs without a paid model and is suitable for repeatable demonstrations and tests. It still calls the real operational tools.

For the real agent, put these in `.env` (it is git-ignored) and restart the API:

```bash
SETUHAUL_AGENT_MODE=llm
OPEN_ROUTER_API_KEY=your-key
OPEN_ROUTER_MODEL=google/gemini-2.5-flash
```

This runs the complete SystemMessage → AIMessage → tool call → ToolMessage loop, bounded to eight model rounds. The model is told which shipment the driver has selected, reports problems to operations with the `report_problem` tool, and asks which shipment the driver means when it isn't clear. Deterministic mode cannot interpret free text; it matches keywords such as "late", "breakdown" or "flood".

Both modes use the same slot search and capacity rules. On an unclaimed case with no feasible slot, the assistant can ask for a clearer ETA. A driver can reply with a local time such as **Earliest arrival 00:30** or **ETA is 6:30 pm**. A time without a date uses the next occurrence relative to the ETA on file. The service records the driver-declared time at medium confidence, checks existing slots again, and requests the first feasible new window from the warehouse if one is needed. It sends at most one automatic request per case. The planner decides whether to open the slot, and the coordinator handles a rejected request or any change to an existing confirmed booking.

To replay the blocked-road escalation, run `python -m scripts.scenario_run` and open [Scenario 4](submit/04_scenario_run.md#scenario-4--no-safe-automatic-outcome-escalation). The request reaches the warehouse before anyone claims the case.

## Authentication

The driver app and operations inbox each open to a sign-in screen. Start the
driver app on port 8501 and the coordinator app with
`python -m streamlit run frontend/coordinator.py --server.port 8502`.
With demo mode enabled, choose a driver ID or an assigned coordinator
facility. The coordinator inbox also accepts an issued access token; the driver
app offers demo sign-in only, because nothing in this prototype issues driver
tokens. FastAPI verifies the identity and role before showing the dashboard.
Drivers see their own shipments and conversation. Coordinators open on
**Needs attention**: every open case for their facility, pending approvals
first, then by urgency. From there they claim a case, reply to the driver,
approve or reject a change, or resolve the case with a reason.

If driver chat reports HTTP 404 for `GET /shipments/{shipment_id}/cases`,
restart FastAPI from this checkout and verify that the route is listed at
`http://127.0.0.1:8080/docs`, or on the server configured in
`SETUHAUL_API_URL`.

### Coordinator tools

**Conversation** contains the driver and coordinator messages. **Warehouse requests** holds capacity requests, decisions and suggested alternatives. The planner sees the load requirements and request details in their own role view. The coordinator can pass a confirmed option or an update to the driver in **Conversation**.

1. **Claim case**, then ask the driver what you need in **Conversation**.
2. **Update ETA**: the form suggests a time from the driver's message ("about 6 hours late" plus the ETA on file). Confirm the source and confidence, then save.
3. **Find a slot**: the dock board shows every dock and slot, with the slots that fit this load highlighted, and explains why the others don't.
4. Open **Warehouse requests** to view the assistant's request or ask the warehouse planner for another window. The planner's approval creates the slot. A rejection can carry a suggested time, which the coordinator can request in one click. If the planner hasn't answered in time (15 min for urgent loads, otherwise 30), the case is flagged with the facility contacts to call.
5. **Book for driver**, which swaps the booking immediately, or **Offer to driver**, which holds the slot for 15 minutes until the driver taps **Accept slot**. Both re-check the slot in a locked transaction, tell the driver, and resolve the case.
6. If nothing can be booked, record a **Hand-off** (cold storage, another receiver, dispatch reroute) with the next update time. The case stays open.

### Coordinator copilot

On an open case, **Ask copilot** reads the case and suggests the next steps, for example: *Save the new ETA: 05 Aug, 00:30* → *Ask the planner for 05 Aug, 06:00–07:00 · dock D5* → *Book the approved slot*. Ask again after each step: later steps depend on the earlier ones.

- **Code proposes, you approve.** The steps (update ETA, request capacity, book, apply a plan, message the driver, hand off) are built by the same rule engine as the rest of the app. Each is a ready-made call to an existing endpoint, which checks everything again when you click. Asking changes nothing.
- **In `llm` mode** the model makes one call with the facts already loaded. It can reorder the steps, write the brief and a one-line reason for each, polish the reply draft, and read an ETA from the driver's words. It has no tools and cannot add a step, slot, dock or time. Reply drafts may only use times that appear in the facts. An ETA it reads is shown as "AI read", capped at medium confidence, and must be a valid time within 72 hours of the ETA on file. Driver messages are passed as untrusted text.
- **Times are never guessed between am and pm.** "7:30 pm", "7pm" and "7:30 in the evening" are read as written; "19:30" and "07:30" are 24-hour. A bare "7:30" is accepted only if one reading is within 3 hours of the ETA on file (and agrees with any delay the driver also gave); otherwise the copilot drafts a question, *"do you mean 7:30 am (05 Aug, 07:30) or 7:30 pm (04 Aug, 19:30)? Please reply am or pm."*, and saves nothing until the driver answers. Every time in a step title shows both forms, for example `06:00–07:00 (6:00–7:00 am)`.
- **Without a key, or if the model fails,** the same rules write the brief and order the steps, and the panel says so.
- Each request is recorded as `COPILOT_SUGGESTED` in the case timeline.

To try it with a real model, set `SETUHAUL_AGENT_MODE=llm` and `OPEN_ROUTER_API_KEY` in `.env`, restart the API, and click **Ask copilot**.

### Languages: Hindi, Hinglish and Devanagari

Drivers can write in English, Hindi in Roman letters ("Main 2 ghante late hoon, gaadi kharab ho gayi") or Devanagari ("रास्ता बंद है, 6 घंटे देर होगी").

- **Offline rules** (`backend/language.py`, shared by the chat and the copilot) recognise problem words (*der, kharab, jaam, baarish, देर, खराब, जाम, बारिश*…), delays (*2 ghante, dedh ghanta, aadha ghanta, 6 घंटे, डेढ़ घंटा*), clock times (*shaam 7 baje, saade saat baje, साढ़े सात बजे, सुबह ७ बजे, kal subah*) and Devanagari digits. Words that only look alike are not matched (शामिल, कलकत्ता, जामुन).
- **Am or pm is never guessed.** *shaam, subah, dopahar, raat* settle it; a bare "3:15 baje" makes the copilot draft the question in English plus the driver's own language, and a one-word reply ("shaam", "pm") settles it.
- **"7 baje ke baad" or "after 7:30" is a slot preference, not an arrival time,** so it is never saved as an ETA.
- **Automatic saves stay strict.** When a driver replies "Earliest arrival 7:15 pm", the chat can save the ETA by itself; that path accepts only that exact form (plus Devanagari digits). The flexible Hinglish reading feeds only the copilot, where a coordinator sees the dated result and clicks to save.
- **In `llm` mode** the prompt asks the model to reply in the driver's language and script, keep times and IDs as digits, and write tool arguments and case summaries in English. The copilot shows the coordinator an **AI translation** of the driver's latest message, labelled as such; it is never used to act.
- **Not covered by the rules:** Punjabi, Gujarati, Tamil and other scripts. They need `llm` mode, and their quality depends on the model.

Check it on your own model and wording:

```bash
python -m scripts.language_eval            # the offline rules
python -m scripts.language_eval --llm      # your live model (needs OPEN_ROUTER_API_KEY in .env)
```

It sends the 29 messages in `tests/data/language_cases.json` through the real chat and copilot on a fresh copy of the data, and prints a pass or fail table per language. Add your drivers' real phrases to that file.

### Suggest a plan

The **Suggest a plan** view ranks ways to get a late truck a slot. It uses transparent rules, not a language model:

- Priority comes from the shipment's priority code (Critical > High > Normal > Low), raised by a verified urgency if a coordinator sets one with a reason. Urgent and emergency loads also need a verified unload deadline.
- A booking may be pushed later only to make room for a higher-priority load: at most 12 hours for perishable goods (refrigerated, tagged perishable, or a food category), 24 hours for anything else. Verified deadlines are never broken. Trucks at the gate or on the dock never move.
- Score, lower is better: priority × minutes the truck waits, plus priority × minutes another booking is pushed (doubled for perishable goods), plus 120 points for each other driver whose booking changes.

Options are a free slot or a swap with one lower-priority booking. **Plan every open case** handles several late trucks at once, highest priority first. Applying a plan re-checks every move and commits them together. Each moved driver gets a message saying what changed and why. In `llm` mode the model may reword that message, but the times and docks always come from the database.

The planner can **Publish a day**, which opens every dock's usual hourly windows for that date in one approval, so a truck that is a day late doesn't need a one-off slot.

The operations and driver screens check for changes every 15 seconds (`SETUHAUL_UI_REFRESH_SECONDS`, 0 to switch off) and show a notice when a driver writes, a planner answers, a slot is offered or a booking moves.

### Warehouse planner

Planners sign in to the same operations app (choose **Warehouse planner** on the sign-in screen) and get a different screen:

- **Capacity requests**: **Approve as asked**, **Approve different time** (creates the slot at the planner's time in one step, if the truck can use it), or **Reject** with a reason and an optional suggested time. Each request shows the load's needs, but not the driver's identity or conversation.
- **Dock day view**: every dock and slot at the facility.
- **Closures**: report or clear dock, gate or facility closures.

Only planners can create slots. Coordinators and planners can only act on their assigned facility. `tests/test_coordinator_tools.py` replays the DRV015 case (road blocked, about 6 hours late, no refrigerated slot) end to end.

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


# SetuHaul Scheduling Rule Engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (when explicitly authorized) or superpowers:executing-plans to implement this plan task-by-task. Checkboxes track acceptance of each task.

**Goal:** Give drivers a safe, deterministic rescheduling path that ends in a valid booking or a durable human handoff.

**Architecture:** Put the rules in a pure Python module and load operational facts from SQLite. FastAPI owns authorization and transactional writes. Streamlit provides driver chat and a facility-scoped coordinator inbox, and a separate worker sends approval alerts from a durable outbox.

**Tech stack:** Python, FastAPI, SQLite, Streamlit, pytest, httpx, and SMTP for the initial live notification channel.

**Spec:** [SetuHaul scheduling rule engine design](../specs/2026-11-26-scheduling-rule-engine-design.md)

## Global constraints

- “The rule engine runs as Python code and emits structured decisions and reasons.”
- “The first release can propose moving at most one confirmed appointment to make room for a more urgent shipment.”
- “An authorized operations coordinator must approve any change to a confirmed booking.”
- “Compare timezone-aware timestamps.”
- Preserve the supplied operational tables and indexes. Add runtime tables and test on isolated database copies. Never migrate or seed the demo copy from a test.
- Keep scheduling, case chat, and approvals usable in deterministic mode with no model, API key, or live notification provider.
- A driver’s conversation and status expose only that driver’s shipment. FastAPI enforces the scope on every read and write.
- Plan choice: use email first for live alerts and a simulated sender in the demo. Keep the transport interface channel-specific so a WhatsApp sender can use the same outbox once a provider and recipient are configured.

## File map

- `sql/002_scheduling_policy.sql` and `backend/db.py` own additive migrations and isolated database access.
- `backend/scheduling.py` owns typed inputs, feasibility checks, ranking, and single-move selection. `backend/scheduling_store.py` loads policy and state and applies booking changes through caller-owned transactions.
- `backend/tools.py` and `backend/agent.py` route existing search, hold, confirmation, and chat paths through those same rules.
- `sql/003_operations_cases.sql`, `backend/cases.py`, and `backend/operations_api.py` own case state, authorized thread access, and coordinator endpoints.
- `sql/004_approval_requests.sql`, `backend/approvals.py`, and `backend/notifications.py` own proposals, approvals, and the notification worker. `backend/config.py` owns sender settings.
- `frontend/app.py` owns driver booking and chat. `frontend/coordinator.py` owns the coordinator inbox. `frontend/api.py` shares request and trace handling.
- `tests/conftest.py` supplies fresh database and clock fixtures. The task-specific test modules below exercise rules, API authorization, concurrency, and the Streamlit flows.

**Baseline:** `.venv/bin/python -m pytest -q` currently passes all three tests. The project directory has no Git metadata. Use verified task checkpoints; commit completed tasks if a repository has been initialized.

---

## Milestone 1 — Verified shipment policy and direct booking

### Task 1 — Persist shipment policy and build the shared feasibility check

**Files:** Create `sql/002_scheduling_policy.sql`, `backend/scheduling.py`, `backend/scheduling_store.py`, `tests/test_scheduling.py`. Modify `backend/db.py` and `tests/conftest.py`.

**Interfaces:** `load_snapshot(db, shipment_id, now) -> SchedulingSnapshot` reads current operational data using the supplied SQLite connection. `evaluate_slot(snapshot, slot, *, allow_occupied_by=None, allow_hold_id=None) -> SlotDecision` returns `eligible` and ordered `reason_codes`. `rank_slots(snapshot) -> list[Slot]` returns eligible slots in earliest-completion and slot-ID order.

- [ ] Write failing unit cases using fixed aware datetimes. Use one eligible control and perturb exactly one fact per test. Start with the required finish-time check.

  ```python
  # Fixed fixture: arrival 12:30, unload duration 45 minutes,
  # candidate 13:00–14:00, verified deadline 13:30.
  decision = evaluate_slot(snapshot, slot)
  assert not decision.eligible
  assert "MISSES_UNLOAD_DEADLINE" in decision.reason_codes
  ```

- [ ] Apply the new migration twice to copies of both the raw snapshot and the existing runtime database. Assert that the operational row counts and existing unique indexes survive. Store cargo tags as rows keyed by shipment and tag. Store urgency, verified deadline and source, handling requirements, policy version, and verifier in a shipment policy row. Use existing priority and product fields as displayed evidence. Never infer a verified emergency or deadline from source text. Preserve legacy routine searches when the original snapshot provides sufficient evidence.
- [ ] Add facility schedule coverage keyed by facility and local date with published and valid-through times. Add closure intervals for a facility, its receiving gate, or a dock. Record reason, reporting actor, clearance, and version. Add a lock keyed by confirmed appointment. Reuse existing dock events and check-in evidence.
- [ ] Evaluate ETA against slot start, unload completion against slot end and verified deadline, and dock capability against weight, refrigeration, dock type, and any extra verified requirements. Apply applicable facility operating hours and rules such as the last permitted start and the heavy-dock threshold. Treat `ANY` as unrestricted dock type while applying the other constraints. Use check-in evidence when available. Evaluate closures with half-open time intervals. If a gate is closed at the expected arrival, require verified access before offering the slot. Block a temperature-sensitive or critical case whose required evidence is missing.
- [ ] Cover offsets crossing midnight, too-short slots, cold-chain incompatibility, missing critical evidence, a blocked day, and deterministic tie breaking. Run `.venv/bin/python -m pytest tests/test_scheduling.py -q`, then the existing suite.

### Task 2 — Apply identical checks to search, hold, and confirmation

**Files:** Modify `backend/tools.py`, `backend/app.py`, `backend/agent.py`, and `frontend/app.py`. Create `tests/test_booking_rules.py`.

**Interfaces:** Preserve `find_feasible_slots(shipment_id, principal, earliest_ts=None, limit=5)`, `hold_slot(...)`, and `confirm_hold(...)`. Search returns structured reasons alongside its existing result. A booking attempt that would replace a confirmed appointment returns `APPROVAL_REQUIRED` with the existing booking intact.

- [ ] Write regressions for bypassing search with an incompatible slot ID, using an older preferred arrival to bypass the verified ETA, and changing dock status after a hold.

  ```python
  hold = hold_slot(shipment_id, slot_id, "test-hold-001", driver)["hold"]
  close_dock_on_fixture_db()
  result = confirm_hold(hold["hold_id"], "test-confirm-001", driver)
  assert result["code"] == "SLOT_CONFLICT"
  assert "DOCK_CLOSED" in result["reason_codes"]
  assert db_current_appointment(shipment_id) == original_appointment
  ```

- [ ] Replace the duplicated search and hold eligibility SQL with common snapshot evaluation. Parse incoming earliest timestamps as aware datetimes and treat them as an additional lower bound. During a hold or confirmation, reload the relevant evidence inside the write transaction. Exclude only the current hold from occupancy checks during its own confirmation. Treat in-progress appointments and other active holds as occupied.
- [ ] Guard replacement of confirmed appointments in the shared confirmation service so REST, deterministic chat, and optional model tools all receive the same approval requirement. Keep direct booking for a shipment with no existing confirmed appointment. Keep hold replay scoped to shipment, slot and authenticated owner. Treat reuse of a key for different inputs as a conflict.
- [ ] Map stale bookings and approvals to explicit UI states. After the approval service lands in Task 4, connect the review action to it. Test the existing one-winner hold race, confirmation after a gate or dock closure, and a direct booking without a confirmed predecessor. Run `.venv/bin/python -m pytest tests/test_booking_rules.py tests/test_core.py -q`.

## Milestone 2 — Durable escalation and coordinator conversation

### Task 3 — Persist cases, add scoped inbox access, and connect driver chat

**Files:** Create `sql/003_operations_cases.sql`, `backend/cases.py`, `backend/operations_api.py`, `frontend/api.py`, `frontend/coordinator.py`, and `tests/test_operations_cases.py`. Modify `backend/app.py`, `backend/auth.py`, `backend/agent.py`, `backend/db.py`, and `frontend/app.py`.

**Interfaces:** `require_coordinator(principal, facility_id) -> None` requires the existing `operations` role and an exact facility assignment. `get_or_create_case(db, shipment_id, principal, snapshot, reason_codes) -> Case` uses the caller’s transaction. Use `POST /shipments/{shipment_id}/cases`, `GET /operations/cases`, `GET /operations/cases/{case_id}`, `POST /operations/cases/{case_id}/claim`, and `GET/POST /cases/{case_id}/messages`.

Facility input routes are `PUT /operations/shipments/{shipment_id}/policy`,
`PUT /operations/facilities/{facility_id}/schedule/{local_date}`,
`POST /operations/facilities/{facility_id}/closures`, and
`POST /operations/facilities/{facility_id}/closures/{closure_id}/clear`.
Permit scoped warehouse planners to publish schedule coverage and report or
clear closures. Restrict verified urgency and deadline edits to scoped
coordinators. Inbox and approval permissions remain coordinator-only.

- [ ] Write tests that open the same case twice, retrieve the same reference, and verify that an unrelated driver or a coordinator from another facility is denied.

  ```python
  first = driver.post(f"/shipments/{shipment_id}/cases")
  retry = driver.post(f"/shipments/{shipment_id}/cases")
  case_id = first.json()["case_id"]
  assert retry.json()["case_id"] == case_id
  assert other_driver.get(f"/cases/{case_id}/messages").status_code == 403
  assert other_coordinator.get(f"/operations/cases/{case_id}").status_code == 403
  ```

- [ ] Persist cases with facility, shipment, optional incident, evidence and reason codes, status, owner, and next update time. Enforce one open case per shipment and link separate shipment cases to a common incident. Record claim and status changes in the case timeline. When schedule coverage is current and published, classify exhausted capacity separately from unpublished or expired coverage.
- [ ] Add the facility input routes and record authenticated actors, reasons, and version changes in the same transaction as each write. Check that a dock belongs to the facility in the path. Test that a scoped warehouse planner can close a dock but receives HTTP 403 from the case inbox. Verify that clearing a closure updates the timeline and allows a new evaluation.
- [ ] Persist case messages with case-local sequence, authenticated author, author type, timestamp, and a unique scoped request ID. Associate the case with the driver's existing conversation and bind that conversation to the authenticated principal before returning history. Expose only the driver's own messages and booking status on driver routes. Return a coordinator-scoped audit timeline on coordinator routes.
- [ ] Route no-safe-result and missing-critical-evidence flows to the case service and show the case reference only after commit. Keep a read-only slot search read-only. Let the coordinator claim and reply from the inbox, with the driver replying in the linked chat. The default demo must work with structured prompts and buttons.
- [ ] Verify authorization on list, detail, claim, and message routes. Exercise driver and coordinator messages across reloads with Streamlit AppTest and the real API on a temporary database. Run `.venv/bin/python -m pytest tests/test_operations_cases.py -q`.

## Milestone 3 — Approved capacity changes and notification delivery

### Task 4 — Build and approve a single-move proposal

**Files:** Create `sql/004_approval_requests.sql`, `backend/approvals.py`, and `tests/test_approvals.py`. Modify `backend/scheduling.py`, `backend/scheduling_store.py`, `backend/tools.py`, `backend/db.py`, and `backend/operations_api.py`.

**Interfaces:** `propose_move(db, case_id, requested_slot_id, now) -> Proposal | None` returns a stored request. A requested open replacement for the driver's own confirmed appointment is also an approval request, with no displaced shipment. Use `POST /cases/{case_id}/proposals` for the driver or scoped coordinator, `GET /operations/approvals`, `GET /operations/approvals/{proposal_id}`, and `POST /operations/approvals/{proposal_id}/decision` with `decision`, `reason`, and `request_id`.

- [ ] Write failing cases for a safe move, equal urgency, a protected booking, a move that would miss the displaced shipment's deadline, and pending approval retaining the original slot.

  ```python
  proposal = create_proposal_for(urgent, reserved_slot)
  assert proposal["status"] == "PENDING"
  assert proposal["moves"] == [
      {"shipment_id": flexible, "from_slot": reserved_slot, "to_slot": later_slot},
      {"shipment_id": urgent, "from_slot": urgent_original_slot, "to_slot": reserved_slot},
  ]
  assert current_slot(flexible) == reserved_slot
  ```

- [ ] Apply a stable ordering when selecting a displaced booking: lowest verified urgency first, then earliest feasible replacement completion, then appointment and slot IDs. Exclude in-progress, locked, and otherwise protected bookings. Evaluate the urgent shipment against the candidate slot allowing only the intended occupant to move. Separately validate the displaced load against its verified deadline and replacement slot. If neither a direct placement nor a safe move is possible, retain the open case for the coordinator.
- [ ] Persist ordered moves, referenced appointment IDs and versions, policy versions, expiry, status, proposal reasons, and audit metadata. A proposal may be `PENDING`, `COMMITTED`, `REJECTED`, `EXPIRED`, or `STALE`. Deduplicate equivalent pending proposals. Write the alert outbox job with the proposal when a channel is configured. Store recipient configuration outside the request payload. Keep the original appointment active while review is pending.
- [ ] Check coordinator authorization inside the decision path. On approval, use one immediate write transaction to reload versions, check expiry and feasibility, and ensure the affected slots and appointments still match. Mark superseded appointments inactive before inserting replacement rows so the existing partial unique indexes apply. Store the outcome, decision reason, actor, trace ID, and each driver's booking status message in that transaction. Roll back all booking changes if any insert fails. Report stale or expired decisions without booking changes. Reject decisions durably and replay an exact retry.
- [ ] Test two concurrent approvals targeting the same slot using independent connections, with one committed outcome. Inject a failure on the second appointment insert and verify both original bookings and existing pending state survive. Test authorization on both reads and writes, and test what happens when an ETA, hold, or closure changes during review. Run `.venv/bin/python -m pytest tests/test_approvals.py -q`.

### Task 5 — Deliver approval alerts and finish the coordinator UI

**Files:** Create `backend/notifications.py` and `tests/test_approval_notifications.py`. Modify `backend/config.py`, `frontend/coordinator.py`, `frontend/app.py`, `.env.example`, and `README.md`.

**Interfaces:** `send_due_notifications(now, sender) -> int` processes due jobs. A sender accepts the channel, recipient, request reference, urgency, expiry, authenticated inbox URL, and a stable message identifier. Run the worker with `python -m backend.notifications --once` for a demo run and on a bounded poll interval in a configured environment.

- [ ] Write a failing test that creates the same approval twice and forces a transient send failure.

  ```python
  assert outbox_count(proposal_id) == 1
  send_due_notifications(now, transient_failure_sender)
  assert outbox_status(proposal_id) == "RETRY"
  assert coordinator.get("/operations/approvals?status=PENDING").json()[0]["proposal_id"] == proposal_id
  assert current_slot(flexible_shipment) == reserved_slot
  ```

- [ ] Lease queued jobs with a short transaction. Send outside it, then save the attempt count, next retry time, and provider result. Use states `QUEUED`, `SENDING`, `RETRY`, `SENT`, `FAILED`, and `SKIPPED`. Retry transient failures with capped backoff. Recover expired leases and skip obsolete alerts when a proposal is no longer pending. Use a stable message identifier and a unique outbox key for proposal, channel, and recipient. With SMTP, record server acceptance as sent. A crash after acceptance and before persisting it can cause a duplicate alert, which cannot duplicate an approval.
- [ ] Implement SMTP email and a simulated sender. Document explicit configuration for the coordinator recipient, authenticated inbox base URL, transport settings, and credentials. Keep the notification brief and exclude personal driver or cargo details. Store the request reference and inbox link as navigation only. A missing or failed channel leaves the request visible and shows its delivery state. A WhatsApp deployment can add a sender using the same job contract.
- [ ] Show pending approvals first in the coordinator UI. Display urgency, expiry, both old and proposed windows, constraints, driver conversation, and the request timeline. Provide separate approve and reject actions with a required reason. Update the view after a decision and show the recorded outcome, including stale or expired requests. The driver sees pending status and their own committed result in chat.
- [ ] Test lease recovery, retry after a transient failure, configured email payloads using a test SMTP transport, no duplicate jobs after replay, and access denial for non-coordinators. Run `.venv/bin/python -m pytest tests/test_approval_notifications.py -q`.

## End-to-end acceptance checkpoint

**Files:** Create `tests/test_disruption_demo.py` and `docs/SCENARIO_RUN.md`. Update `README.md` with the demo launch steps and the offline sender setting.

- [ ] Build a dated multi-day fixture from a database copy. Include a facility closure affecting multiple shipments, a fully published and booked following day, a verified later slot for one flexible shipment, and an urgent shipment whose deadline cannot tolerate that later slot.
- [ ] Script a driver reporting the delay in chat, an operator receiving a simulated alert and asking a clarification question, and the coordinator approving a single move through the inbox after reloading. Assert that the affected driver's original slot stays reserved until approval, the new slots respect both deadlines, and each driver sees only their own appointment update.

  ```python
  assert pending_snapshot == before_approval
  assert current_slot(urgent) == freed_slot
  assert current_slot(flexible) == approved_replacement
  assert active_booking_count(freed_slot) == 1
  assert critical_without_alternative_case["status"] == "OPEN"
  ```

- [ ] Repeat with a facility or dock closure after the proposal and with a failed alert. Verify stale approval leaves bookings intact, alert retries are visible, and a second critical shipment without any safe move receives a durable case reference.
- [ ] Run `.venv/bin/python -m pytest -q`. Capture the scenario transcript, trace IDs, before/after appointments, and the one-winner result. Record any remaining demo or provider limitations in the scenario run.

## Execution checkpoints

- [x] Scheduling policy and direct booking. The same feasibility checks run
  during search, hold, and confirmation. A new closure invalidates an
  existing hold, and a confirmed booking requires approval.
- [x] Durable escalation and coordinator conversation. Case replay returns
  the same reference. Scoped coordinators can claim and reply, and drivers
  see their own saved thread after reload.
- [x] Approved capacity changes and alerts. Two approvals targeting one slot
  produce one committed move. A failure on the second insert rolls back
  both changes. The simulated outbox recovers failed and abandoned sends.
- [x] Multi-day acceptance. The isolated fixture, both Streamlit workflows,
  no-safe-move handoff, and email construction were exercised in the
  automated suite. The final run passed all 22 tests. The live SMTP
  transport was mocked and no external alerts were sent.

See the [scenario walkthrough](../../SCENARIO_RUN.md) for the local demo.

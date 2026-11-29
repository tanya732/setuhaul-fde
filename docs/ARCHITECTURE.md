# Architecture

## Responsibility boundary

The language model interprets messages, asks for missing facts, selects a tool and explains results. Deterministic Python and SQLite decide shipment visibility, ETA evidence, slot feasibility, holds, confirmation and conflicts.

```text
Streamlit frontend
  -> FastAPI /chat
  -> JWT verification and RBAC
  -> session history
  -> SystemMessage + HumanMessage
  -> model or offline demonstration router
  -> typed tool call
  -> deterministic service
  -> SQLite transaction / unique constraint
  -> ToolMessage
  -> final AI response
  -> audit log + trace ID
```

## Message loop

1. The API authenticates the caller and creates a trace ID.
2. History is loaded and the SystemMessage and new HumanMessage are assembled.
3. The model returns an AIMessage with either text or structured tool calls.
4. Each tool call is authorized and validated before execution.
5. The structured result is appended as a ToolMessage.
6. Steps 3-5 repeat for at most eight rounds.
7. History and tool-audit evidence are saved.

## Authentication and RBAC

Local development uses short-lived HS256 demo tokens. Production should replace `backend/auth.py` with verification against an OAuth/OIDC issuer's JWKS and keep the same `Principal` contract.

- Driver: only their shipments and related actions.
- Warehouse planner: only their assigned facility.
- Operations coordinator: cases and justified overrides within the assigned facility.
- Identity, role and scope never come from model arguments.

## Concurrency

`hold_slot` uses `BEGIN IMMEDIATE`, rechecks current slot state, and inserts under a partial unique index allowing only one active hold per slot. Appointment confirmation runs in another atomic transaction and relies on the supplied unique active-appointment indexes. A losing request receives `SLOT_CONFLICT`; it never receives a success message.

Application/session locks are not treated as the integrity boundary because competing drivers can use different workers and sessions.

## Capacity and case handoff

A usable ETA and no suitable slot can trigger one automatic capacity request for an unclaimed case. The capacity rules choose the candidate window, and the planner decides whether to open it. Availability checks show pending capacity by its status. Booking or offering approved capacity uses the same validation path as other slots. The coordinator can claim a rejected case and record the recovery action and the driver’s next-update deadline.

## Observability

Every response includes a trace ID. Structured events cover HTTP requests, model calls and tool calls. `tool_audit` stores actor, arguments, result code and result. Raw access tokens and free-text messages are excluded from structured logs.


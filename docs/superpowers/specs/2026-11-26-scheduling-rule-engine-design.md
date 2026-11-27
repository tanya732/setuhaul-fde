# SetuHaul scheduling rule engine design

## Scope

Add deterministic scheduling and exception handling to the existing FastAPI,
SQLite, and Streamlit prototype. The rule engine runs as Python code and emits
structured decisions and reasons. Drivers and operators can use the scheduling
workflow without a language model. The operations coordinator is the human
approver for changes to confirmed bookings.

The driver chatbot is the communication channel for both automated guidance
and human help. Coordinators reply from a case inbox, and drivers see those
replies in the conversation where they reported the exception.

The first release can propose moving at most one confirmed appointment to make
room for a more urgent shipment. An authorized operations coordinator must approve
any change to a confirmed booking. Direct confirmation of an open slot remains
available when it creates a new appointment without replacing a confirmed one.

## Shipment policy

- Store multiple cargo tags per shipment. Initial examples include perishable,
  temperature controlled, medical, export, and defence. A tag provides context
  and may trigger a handling requirement or review. It grants no queue priority
  by itself.
- Store a single urgency value: routine, time-sensitive, urgent, or emergency.
  Operations verifies urgency changes and records their source and reason.
- Store the verified latest unload completion time separately from urgency.
  Preserve the deadline's source and the latest ETA's source and confidence.
- Use existing shipment weight, dock type, refrigeration requirement and unload
  duration. Add explicit handling requirements where the existing fields do not
  capture the constraint.
- Preserve existing shipments during migration. If a safety-critical handling
  requirement or deadline is missing, send the case for review. A confirmed
  booking is eligible to move only when its replacement can be validated using
  verified constraints and a recorded deadline.

## Feasibility and ranking

The engine consumes a snapshot of the shipment, facility, gate, dock, bookings,
active holds and published schedule. It returns eligible windows in a stable
order and structured rejection reasons. Compare timezone-aware timestamps.

Check that the truck can arrive before service starts, that the receiver and
required equipment are available, and that unloading can finish within both the
slot and the shipment's verified deadline where one applies. Reject a window
that intersects an applicable closure. Treat uncertain arrival or unverified
schedule coverage as evidence for review when it prevents a safe commitment.

Try unoccupied compatible slots first and order them by earliest completion,
then slot ID. When reviewing competing shipments, rank eligible candidates by
verified urgency, earliest verified deadline, then shipment ID. Keep the rule
inputs and outcome auditable. Warehouse staff can close a gate, dock or facility
for a defined period or until it is cleared. The schedule must distinguish a
published full day from missing or stale schedule coverage.

## Human approval and booking

1. If direct placement fails, evaluate moving one strictly lower-urgency
   booking. Exclude appointments that are locked, in service, or otherwise
   protected. Both shipments must fit their proposed windows, and the displaced
   shipment must still satisfy its own deadline and handling requirements.
2. Store a proposal containing the existing and replacement appointments,
   reason codes, relevant state versions and an expiry. Pending proposals
   communicate no confirmed change.
3. Show the coordinator both old and new windows, affected shipments, verified
   deadlines and reasons. Only an authorized operations coordinator scoped to
   the facility can approve or reject. Record the actor, decision, reason and time.
4. On approval, recheck current feasibility and proposal versions inside one
   SQLite write transaction. Reuse the existing uniqueness constraints. Commit
   both appointment changes and the audit record together. A conflict or failed
   write leaves both bookings as they were. A retry returns the recorded
   outcome. A stale or expired proposal needs a fresh review.
5. Show each driver their own resulting appointment status. Keep the original
   confirmed booking in effect until a replacement transaction commits or an
   authorized coordinator changes it through the exception process.

Use the shared feasibility check for search, hold and confirmation. This also
covers a dock shutting down or an ETA changing after a hold was placed. An
existing hold conveys no permission to replace a confirmed appointment without
review.

## Coordinator approval inbox and notifications

- Add a dedicated Streamlit view for the operations coordinator. The inbox,
  case details, and approval API require the existing `operations` role and
  an explicit facility assignment. Enforce access in FastAPI, including for
  direct API requests. Drivers and warehouse planners have no inbox or
  approval access. Drivers can see their own case and appointment updates
  in chat.
- Show pending requests by default, with urgency, deadline, expiry, and
  facility filters where applicable. Each request shows affected shipments,
  current and proposed windows, the rule engine's reasons, the case
  conversation, and a timeline of updates and decisions. The coordinator
  can claim the case, reply, and approve or reject with a recorded reason.
  Refresh the view to show pending, approved and committed, rejected,
  expired, or stale requests.
- Save a notification job in the same transaction that creates the approval
  request. Send the assigned facility coordinator an email or WhatsApp
  message using the facility's configured channel and recipient. Include
  the request reference, urgency, review deadline, and a link to the
  authenticated inbox. Keep detailed cargo and driver data in the inbox.
- Approval takes place in the inbox. Email and WhatsApp alerts do not
  release a slot or authorize a booking change. The original booking
  remains confirmed while the request is pending.
- Track notification attempts and status. Retry transient failures with
  backoff and deduplicate jobs by request, recipient, and channel. Keep
  pending requests visible in the inbox if delivery fails. Use a test
  notification sender in the demo and label its results as simulated.

## Escalation

Create a durable, deduplicated operations case for a shipment when no safe
window or move is available, evidence is insufficient, or a disruption requires
human review. Link related shipments to one incident when the cause is shared.
Record shipment and appointment references, deadlines, handling constraints,
ETA evidence, schedule coverage, rejection reasons, owner and next update due.
Return the case reference to the driver after it is saved. Operators own
decisions such as authorized extra receiving capacity, alternate facilities and
cargo quality or safety actions.

## Driver and operator conversation

1. A driver reports a delay or asks for help in chat. The assistant identifies
   the shipment, asks for missing details, and presents the rule engine's
   results and reasons. Use structured prompts and buttons in the default
   demo. An optional language model can interpret free text.
2. When human review is needed, link the saved operations case to the
   existing conversation. Post the case reference, current booking status,
   and next update due. The driver can continue adding updates while the
   case is waiting for an operator.
3. An authorized coordinator claims the case, reviews its evidence and
   conversation, and can ask the driver for clarification or explain a
   decision. The driver replies in the same thread. Label messages by
   author type so the driver can distinguish the assistant from operations.
4. Approve or reject a proposal through a dedicated authenticated action.
   A chat message by itself does not authorize a confirmed booking change.
   Post the booking result to the thread after the transaction commits.
5. Persist the thread, case assignment, and decisions across reloads.
   Drivers see only their own conversations. Coordinators see cases within
   their authorized scope. For a move involving two drivers, each driver
   receives updates in their own thread without the other driver's details.

## Delivery sequence and acceptance

1. Add shipment policy and shared feasibility checks. Verify unload duration,
   cold-chain compatibility, unknown deadlines and a closure after hold.
2. Add closure and schedule coverage records, durable escalation, the
   coordinator inbox, and two-way case chat. Verify a full published day, a
   missing schedule, and a multi-day closure with an urgent shipment. Check
   that a coordinator can claim a case and exchange messages with the driver
   after both clients reload, and that another driver cannot read the thread.
3. Add single-move proposals, the coordinator approval queue, email or
   WhatsApp notification delivery, transactional booking, and driver status
   updates. Verify that proposal creation queues one notification, a failed
   send leaves the request visible, and neither drivers, warehouse planners,
   nor coordinators assigned elsewhere can access or approve the request.
   Verify that the slot stays booked while approval is pending. Test a safe
   move, an infeasible displacement, a protected appointment, a rejected
   proposal, a stale approval, and simultaneous approvals that can produce
   only one committed outcome.

Use an isolated multi-day fixture alongside the existing one-day snapshot. The
acceptance demo uses a shared facility disruption and a fully booked following
day. One time-sensitive shipment receives an approved move that preserves the
other shipment's deadline. A second critical shipment has no safe move and
receives a durable operations case.

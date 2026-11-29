# SetuHaul delay assistant

Client readout for the Head of Operations and Warehouse Planner, Jaipur DC

## What the pilot does

Drivers report delays in chat, get compatible receiving options, and see whether a window is available, held, or confirmed. If no window fits, SetuHaul can request extra capacity. The warehouse decides whether to open it. The coordinator approves changes to existing bookings and takes over cases that need a recovery plan.

## Operating policy

- Holds expire after five minutes. A booking is committed only at confirmation, after the system checks the slot again.
- Slot checks cover ETA confidence, dock and load compatibility, unloading duration, hours, closures, and verified deadlines. Added capacity needs warehouse approval.
- Facility plans serve higher-priority loads first, then use arrival time. In-progress work stays fixed. A displaced booking can move later by up to 12 hours for perishable loads or 24 hours for others, within any verified deadline.

## What we verified

In the concurrency test, 134 requests produced one booking and zero double bookings. A dock closure invalidated a hold before confirmation. In the reefer replay, the warehouse declined the extra slot, and the coordinator recorded a cold-storage handoff and the driver’s next update.

## Limits and risks

- Two Critical shipments require 75 minutes in a 60-minute standard slot. Under the current fit policy, they need a longer window.
- There is no live GPS. Driver-declared ETAs can be uncertain. The supplied schedule covers one day, and the planner owns future capacity.
- The scripted verification uses deterministic chat and simulated notifications. Live LLM behavior and live message delivery need verification before rollout.

## Decisions for operations

Confirm whether a slot covers the full unload, who verifies urgent deadlines, and how far ahead the warehouse should publish capacity. Agree on hold duration, planner response targets, and responsibility for overdue handoffs.

[Data audit](DATA_AUDIT.md) · [Scenario replay](../submit/04_scenario_run.md) · [Integrity proof](../submit/05_integrity_proof.md)

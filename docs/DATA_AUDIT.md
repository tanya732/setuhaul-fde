# Problem definition and data audit

## Problem

SetuHaul needs to answer delayed drivers conversationally while preventing stale or competing requests from creating conflicting dock promises.

## Facts

- The snapshot is dated 4 August 2026 in Asia/Kolkata.
- It contains 18 operational tables, two facilities, nine docks and 21 shipments.
- The supplied database already enforces one active appointment per slot and one current active appointment per shipment.
- ETA evidence can come from the original plan, driver, warehouse or operations override.

## Assumptions used by this prototype

- A displayed option is not reserved.
- An active hold lasts five minutes by default.
- Confirmation replaces the shipment's current active appointment atomically.
- The facility's persisted timestamps are treated as authoritative.
- A no-slot result requires human operations review rather than an invented alternative.

## Findings proven by `sql/audit_queries.sql`

1. `THR010` has no shipment linkage while `DRV004` has two active shipments. The agent must clarify the shipment before querying or changing capacity.
2. Three active appointments overlap dock events: `APT1002` and `APT1004` overlap a capacity-reduction event; `APT1005` overlaps a breakdown. The event semantics do not say whether every overlapping appointment is invalid, so this is a policy ambiguity requiring deterministic interpretation or human review.
3. The snapshot query found no latest-ETA mismatch, blocked-slot active appointment, dock-type mismatch, refrigerated incompatibility or duplicate chat key under the tested definitions. These are tested controls, not discovered defects.
4. The database's two appointment indexes do not implement temporary holds, hold expiry, idempotency, message deduplication, or a fairness policy. Runtime tables and application policy must cover these gaps.

## Unknowns to confirm with the client

- Whether capacity reduction invalidates all appointments or only some dock throughput.
- The final priority ordering across physical arrival, appointment commitment, severity and waiting time.
- Which bookings require warehouse approval instead of automatic confirmation.
- Hold TTL by facility and whether a driver receives a grace extension.
- Notification recipients and retry policy after a confirmation.


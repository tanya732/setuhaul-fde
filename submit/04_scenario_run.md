# Scenario run

Run `python -m scripts.scenario_run` to replay the driver, coordinator and planner actions. The script uses a fresh copy of the supplied Jaipur snapshot, deterministic chat and the August demo clock. Assistant, booking and case replies come from the same API the apps use. The winning driver, case IDs and timings can vary across runs.

The driver reports the delay, the coordinator owns case decisions, and the warehouse planner owns dock capacity. ⚙️ marks a tool or API result.

## Measures

| Scenario | Driver turns | Clarifying questions | Elapsed | Resolved without takeover | Outcome |
|---|---|---|---|---|---|
| 1 · DRV004 delay, two shipments | 3 | 1 | 40 ms | no | Booked 19:00 after coordinator approval |
| 2 · DRV007 / DRV012 / DRV010 compete | 5 | 0 | 51 ms | yes | Exactly one of two simultaneous holds won; its dock then closed, so it was never promised. DRV012 booked a fresh option |
| 3 · SHP1004 waiting in the yard | 1 | 0 | 23 ms | no | Re-sequenced by the scheduling tool, approved by the coordinator |
| 4 · DRV015 reefer, road blocked | 3 | 1 | 38 ms | no | Escalated: case open, cold-storage hand-off, next update set |

Elapsed time measures local API replay. It excludes human response time and live model latency.
Scenarios resolved without coordinator takeover: **1/4**.

Integrity check after the run: **0** slots with more than one active booking, **0** slots with more than one active hold.

## Scenario 1 · A delay with a missing fact, later options, and a booking that needs approval

*Covers brief points: 1 (delay + clarification), 2 (later options compared)*

> **Driver DRV004:** Stuck in traffic near Kotputli, running late

<sub>⚙️ tool `identify_active_shipments`({}) → `OK`</sub>

> **Assistant:** You have 2 active shipments: SHP1004 and SHP1020. Which one is this about? Select it above or reply with the shipment ID.

> **Driver DRV004:** It's SHP1020, the evening one. Can I get something after 7?

<sub>⚙️ tool `report_problem`({"shipment_id": "SHP1020"}) → `CASE_OPEN`</sub>

<sub>⚙️ tool `find_feasible_slots`({"shipment_id": "SHP1020", "earliest_ts": "2026-08-04T19:00:00+05:30"}) → `OK`</sub>

> **Assistant:** I've shared this with the operations team (case CASE-F8A7EAFBADD8). A coordinator can see this conversation.
>
> Looking only at windows from 04 Aug, 19:00 IST onwards.
>
> These receiving windows fit SHP1020 right now:
>
> - 04 Aug, 19:00–20:00 IST · Dock D1
> - 04 Aug, 19:00–20:00 IST · Dock D2
> - 04 Aug, 19:00–20:00 IST · Dock D3
> - 04 Aug, 19:00–20:00 IST · Dock D4
> - 04 Aug, 20:00–21:00 IST · Dock D1
>
> They are options, not bookings. Hold one in the appointment panel to reserve it.

04 Aug, 19:00–20:00 IST · Dock D1 and 04 Aug, 19:00–20:00 IST · Dock D2 have the same time. The driver chooses the second dock.

> **Driver DRV004:** 04 Aug, 19:00–20:00 IST · Dock D2

<sub>⚙️ tool `receiving_window_status`({"shipment_id": "SHP1020", "day": "4 aug", "start": "19:00", "end": "20:00", "dock": "D2"}) → `AVAILABLE`</sub>

> **Assistant:** 04 Aug, 19:00–20:00 · Dock D2 is available, and you haven’t booked or held it. To select it, open Replacement appointment and click Hold slot for this window.

<sub>⚙️ `hold_slot` → `HELD` (held until 10:35 UTC)</sub>

<sub>⚙️ `confirm_hold` → `APPROVAL_REQUIRED`: SHP1020 already has a confirmed booking, so a person must approve</sub>

> **Booking API:** A coordinator must approve a change to a confirmed appointment.

<sub>⚙️ Coordinator claims CASE-F8A7EAFBADD8 and books the held window → `CONFIRMED`</sub>

> **SetuHaul:** Confirmed: 04 Aug, 19:00–20:00 IST · Dock D2. Your earlier booking is cancelled.

## Scenario 2 · Several drivers, one facility, two of them chasing the same slot

*Covers brief points: 3 (several requests on one schedule), 4 (two requests compete), 5 (an option disappears)*

> **Driver DRV010:** Any reefer slot this afternoon?

<sub>⚙️ tool `find_feasible_slots`({"shipment_id": "SHP1010"}) → `OK`</sub>

> **Assistant:** These receiving windows fit SHP1010 right now:
>
> - 04 Aug, 12:00–13:00 IST · Dock D5
> - 04 Aug, 13:00–14:00 IST · Dock D5
> - 04 Aug, 14:00–15:00 IST · Dock D5
> - 04 Aug, 15:00–16:00 IST · Dock D5
> - 04 Aug, 16:00–17:00 IST · Dock D5
>
> They are options, not bookings. Hold one in the appointment panel to reserve it.

> **Driver DRV007:** What windows are open for me?

<sub>⚙️ tool `find_feasible_slots`({"shipment_id": "SHP1007"}) → `OK`</sub>

> **Assistant:** These receiving windows fit SHP1007 right now:
>
> - 04 Aug, 10:00–11:00 IST · Dock D2
> - 04 Aug, 12:00–13:00 IST · Dock D2
> - 04 Aug, 12:00–13:00 IST · Dock D4
> - 04 Aug, 13:00–14:00 IST · Dock D1
> - 04 Aug, 13:00–14:00 IST · Dock D2
>
> They are options, not bookings. Hold one in the appointment panel to reserve it.

> **Driver DRV012:** Running about 40 minutes late, what's open?

<sub>⚙️ tool `report_problem`({"shipment_id": "SHP1012"}) → `CASE_OPEN`</sub>

<sub>⚙️ tool `find_feasible_slots`({"shipment_id": "SHP1012"}) → `OK`</sub>

> **Assistant:** I've shared this with the operations team (case CASE-EE0457FB5192). A coordinator can see this conversation.
>
> These receiving windows fit SHP1012 right now:
>
> - 04 Aug, 12:00–13:00 IST · Dock D2
> - 04 Aug, 12:00–13:00 IST · Dock D4
> - 04 Aug, 13:00–14:00 IST · Dock D1
> - 04 Aug, 13:00–14:00 IST · Dock D2
> - 04 Aug, 13:00–14:00 IST · Dock D3
>
> They are options, not bookings. Hold one in the appointment panel to reserve it.

Both DRV012 and DRV007 tap **Hold** on **12:00 · D2** within the same instant (sent in parallel):

<sub>⚙️ DRV007: HTTP 200 `HELD` · DRV012: HTTP 409 `SLOT_CONFLICT` (Slot is no longer feasible or available)</sub>

> **Booking API:** To DRV012: Slot is no longer feasible or available.

> **Driver DRV012:** OK, what else is open?

<sub>⚙️ tool `find_feasible_slots`({"shipment_id": "SHP1012"}) → `OK`</sub>

> **Assistant:** These receiving windows fit SHP1012 right now:
>
> - 04 Aug, 12:00–13:00 IST · Dock D4
> - 04 Aug, 13:00–14:00 IST · Dock D1
> - 04 Aug, 13:00–14:00 IST · Dock D2
> - 04 Aug, 13:00–14:00 IST · Dock D3
> - 04 Aug, 13:00–14:00 IST · Dock D4
>
> They are options, not bookings. Hold one in the appointment panel to reserve it.

While DRV007 is deciding, the warehouse planner records a broken leveller at dock D2 for the held window.

<sub>⚙️ Planner `report_closure` → CLS-835866A6CF89</sub>

<sub>⚙️ DRV007 taps Confirm → re-checked at confirmation → `SLOT_CONFLICT` ['DOCK_CLOSED']</sub>

> **Booking API:** To DRV007: Slot is no longer feasible or available.

> **Driver DRV012:** Then show me what's still open.

<sub>⚙️ tool `find_feasible_slots`({"shipment_id": "SHP1012"}) → `OK`</sub>

> **Assistant:** These receiving windows fit SHP1012 right now:
>
> - 04 Aug, 12:00–13:00 IST · Dock D4
> - 04 Aug, 13:00–14:00 IST · Dock D1
> - 04 Aug, 13:00–14:00 IST · Dock D2
> - 04 Aug, 13:00–14:00 IST · Dock D3
> - 04 Aug, 13:00–14:00 IST · Dock D4
>
> They are options, not bookings. Hold one in the appointment panel to reserve it.

<sub>⚙️ DRV012 holds 12:00 · D4 → `HELD`, confirms → `CONFIRMED`</sub>

## Scenario 3 · Scheduling tool after a gate check-in

*Covers brief points: 7 (optional scheduling tool)*

> **Driver DRV004:** I'm at the gate for SHP1004, missed my 09:00 slot, sorry I'm late

<sub>⚙️ tool `report_problem`({"shipment_id": "SHP1004"}) → `CASE_OPEN`</sub>

<sub>⚙️ tool `find_feasible_slots`({"shipment_id": "SHP1004"}) → `OK`</sub>

> **Assistant:** I've shared this with the operations team (case CASE-E50F00DA3F73). A coordinator can see this conversation.
>
> These receiving windows fit SHP1004 right now:
>
> - 04 Aug, 10:00–11:00 IST · Dock D2
> - 04 Aug, 13:00–14:00 IST · Dock D1
> - 04 Aug, 13:00–14:00 IST · Dock D2
> - 04 Aug, 13:00–14:00 IST · Dock D3
> - 04 Aug, 13:00–14:00 IST · Dock D4
>
> They are options, not bookings. Hold one in the appointment panel to reserve it.

The coordinator opens **Suggest a plan**. The rule-based tool reads the facility snapshot (gate-in 09:25, current bookings, closures) and ranks options:

1. **free** · score 70 {'waiting': 70}
   - SHP1004 takes 04 Aug, 10:00–11:00 IST at dock D2, waiting 35 min after it arrives. No other booking changes.

2. **free** · score 430 {'waiting': 430}
   - SHP1004 takes 04 Aug, 13:00–14:00 IST at dock D1, waiting 3 h 35 min after it arrives. No other booking changes.

<sub>⚙️ Coordinator applies option 1 → `APPLIED`</sub>

> **SetuHaul:** Confirmed: 04 Aug, 10:00–11:00 IST · Dock D2. Your earlier booking is cancelled.

## Scenario 4 · No safe automatic outcome: escalation

*Covers brief points: 6 (ends in escalation)*

> **Driver DRV015:** Tree fell, road blocked, about 6 hours late

<sub>⚙️ tool `report_problem`({"shipment_id": "SHP1015"}) → `CASE_OPEN`</sub>

<sub>⚙️ tool `find_feasible_slots`({"shipment_id": "SHP1015"}) → `NO_FEASIBLE_SLOT`</sub>

> **Assistant:** I've shared this with the operations team (case CASE-8493391F83DF). A coordinator can see this conversation.
>
> I couldn't find a safe window for SHP1015 right now (it starts before the truck can arrive, the dock is closed or under maintenance, the slot or dock is blocked).
>
> What’s the earliest you can realistically arrive? Reply with a time like “Earliest arrival 7:15 pm” or “Earliest arrival 19:15”.

> **SetuHaul:** Case CASE-8493391F83DF is open with operations. No replacement appointment has been confirmed. Next update due 04 Aug, 17:00 IST.

> **Driver DRV015:** Earliest arrival 12:30 am ?

<sub>⚙️ tool `find_feasible_slots`({"shipment_id": "SHP1015"}) → `NO_FEASIBLE_SLOT`</sub>

> **Assistant:** There’s no available window for your shipment right now. The warehouse is reviewing 05 Aug, 06:00–07:00 IST · Dock D5. That window is awaiting approval.

<sub>⚙️ SetuHaul automatically requested extra capacity → CAP-3DF6257718 · dock D5 · 05 Aug, 06:00–07:00 IST · `PENDING`</sub>

> **SetuHaul:** Expected arrival saved as 05 Aug, 00:30 IST.

> **SetuHaul:** I’ve asked the warehouse for an extra slot for you. No replacement has been confirmed.

> **Driver DRV015:** Which window is available?

<sub>⚙️ tool `find_feasible_slots`({"shipment_id": "SHP1015"}) → `NO_FEASIBLE_SLOT`</sub>

> **Assistant:** There’s no available window for your shipment right now. The warehouse is reviewing 05 Aug, 06:00–07:00 IST · Dock D5. That window is awaiting approval.

<sub>⚙️ Planner `decide_capacity` → `REJECTED`: no reefer crew before 08:00, D5 maintenance overrunning</sub>

> **SetuHaul:** A coordinator has picked up this case.

<sub>⚙️ Coordinator `record_handoff` → `OK`</sub>

> **SetuHaul:** Operations update: arranging temporary cold storage. Dairy will be held at the Sitapura cold store until D5 is back. Next update by 04 Aug, 18:00 IST.

**Hand-off record from the operations case**

```json
{
  "case_id": "CASE-8493391F83DF",
  "status": "OPEN",
  "shipment_id": "SHP1015",
  "owner": "coordinator-fac-jai-01",
  "next_update_at": "2026-08-04T12:30:00.138007+00:00",
  "evidence": {
    "priority": "HIGH",
    "product_category": "Dairy products",
    "refrigerated": true,
    "urgency": "time_sensitive",
    "eta": "2026-08-05T00:30:00+05:30",
    "eta_source": "DRIVER_DECLARED",
    "eta_confidence": "MEDIUM",
    "reason_codes": [
      "DRIVER_REPORTED_PROBLEM"
    ],
    "schedule_coverage": "SCHEDULE_UNVERIFIED"
  },
  "current_booking": {
    "appointment_id": "APT1015A",
    "slot_id": "SLOT-JAI-066",
    "appointment_status": "CONFIRMED"
  },
  "rejected_capacity_request": {
    "window": "05 Aug, 06:00\u201307:00 IST",
    "dock": "D5",
    "requested_by": "setuhaul",
    "reason": "No reefer crew before 08:00 and D5 maintenance is overrunning"
  },
  "timeline": [
    "2026-08-04T10:30 CASE_OPENED by driver-drv015",
    "2026-08-04T10:30 ETA_UPDATED by setuhaul",
    "2026-08-04T10:30 CAPACITY_REQUESTED by setuhaul",
    "2026-08-04T10:30 CAPACITY_REJECTED by planner-fac-jai-01",
    "2026-08-04T10:30 CASE_CLAIMED by coordinator-fac-jai-01",
    "2026-08-04T10:30 HANDOFF_RECORDED by coordinator-fac-jai-01"
  ]
}
```


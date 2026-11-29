# Problem definition and data audit

SetuHaul needs to give a delayed driver a usable next step while several drivers compete for the same dock. Success means the driver sees the status of a real compatible window, keeps their previous commitment until a replacement is confirmed, and knows who owns the next update when capacity is unavailable.

## Facts and estimates

- **Facts from the snapshot.** The 4 August 2026 dataset contains 18 source tables, two facilities, nine docks, 21 shipments and 106 slots. The 106 slots all start on 4 August. Jaipur has 79 slots, including 7 marked blocked, and accepts receiving from 06:00 to 22:00 IST, with last new starts at 21:00. Queries F1–F3, F6 and F8.
- **Estimates.** The effective ETA may come from the original plan or a driver update. Two effective ETAs are low confidence. Expected unload durations are estimates. Where a gate check-in exists, it is observed arrival evidence. Queries E1–E3, D8 and D11.
- **Assumptions.** The prototype treats each slot as a full service block and takes five-minute holds as a starting policy. It requires credible arrival evidence and checks restrictions again when a user holds or confirms. Where the schedule has no future capacity, a planner can open a validated window. A driver sees a pending request until that happens.

## Findings with reproducible queries

Run the [read-only audit SQL](../submit/data_audit.sql) against the original snapshot.

```bash
sqlite3 -bail -readonly -header -column data/setuhaul.db < submit/data_audit.sql
```

- **Duration conflicts.** Four active appointments exceed their slot lengths. Both Critical loads, SHP1009 and SHP1014, need 75 minutes in the 60-minute standard grid. Queries D1 and D1b.
- **Arrival conflicts.** Six active appointments start before the effective ETA. SHP1015’s 17:00 slot is 90 minutes before its 18:30 ETA. This is evidence of a timing conflict, since ETA may change. Query D2.
- **Weight conflicts.** SHP1005 and SHP1014 exceed the weight limit of their booked docks. D2 and D4 fit their weights, subject to the remaining checks. Query D3.
- **Pending commitments and delivery failures.** APT1013A and APT1014A lack warehouse confirmation references. OM002 is queued and OM004 failed. A sent request is still awaiting a decision until one is recorded. Queries D4 and D5.
- **Duplicate and unlinked messages.** DRV006 sent the same report in THR001 and THR009 with different external IDs. The two exceptions share a deduplication key. THR010 has no shipment link and DRV004 has two candidates, SHP1004 and SHP1020. Queries D6a–D6d (the first query is labeled D6) and D9.
- **Dock events.** APT1002 and APT1004 overlap a capacity reduction. APT1005 overlaps a breakdown. Treating an overlapping reduction as unavailable for new bookings is a prototype policy. Query D10.
- **Lifecycle and freshness.** SHP1018 is still assigned after a no-show with no active replacement. Check-ins end at 09:30 while shipment and appointment updates extend to 16:30. A fixture timestamp cannot establish that a physical dock is free now. Queries D11–D13.
- **Coverage and contacts.** Jaipur opens at 06:00, but its supplied slots start at 08:00. Gurgaon’s night coordinator contact is marked vacant and has no email. Queries D14 and D15.

Control queries C1–C9 returned no rows. C10 showed the two supplied partial unique indexes. They protect active appointments per slot and current active appointments per shipment. Runtime holds, expiry, retry handling and allocation policy have separate controls. [Integrity proof](../submit/05_integrity_proof.md)

## Questions for the client

Confirm whether a slot is a start window or a full block, how a capacity reduction changes actual throughput, who verifies urgent unload deadlines, how far ahead capacity must be published, and who owns failed alerts. These decisions affect both feasible options and who can make a commitment.

# Decision register

1. **Minimum information:** authenticated driver, unambiguous shipment, revised ETA or usable time window, and destination. Ask only for missing fields.
2. **Conversation linkage:** derive driver identity from auth, list active shipments, and require clarification when multiple candidates remain.
3. **Revised ETA:** retain source and confidence. Do not convert a repair duration into arrival time without a departure/location basis.
4. **Feasibility:** require facility/time, dock type, refrigeration, weight, availability, dock events and facility rules to pass.
5. **Availability:** a read result is only an offer. Ownership begins only after an atomic active hold succeeds.
6. **Commitment states:** offered → held → pending warehouse when required → confirmed. Each state has an owner and expiry rule.
7. **Competing requests:** database transaction and unique constraint select one winner. Policy ranking happens before the claim, not instead of integrity controls.
8. **Optional schedule recalculation:** defer until mandatory work passes. Work already unloading is fixed; existing promises incur a change penalty.
9. **Stale options and retries:** revalidate at hold and confirmation; use idempotency keys; duplicate requests replay the stored result.
10. **No feasible slot:** create an escalation with shipment, ETA, rules checked, rejected reasons and contacts. Never invent capacity.
11. **Preferred slot refused:** state the concrete reason without exposing another driver's personal information; offer the next safe option.
12. **Human approval:** safety, regulated loads, commercial penalties, customer disputes, contradictory data, no-slot cases and policy overrides.
13. **Integrity proof:** simultaneous separate connections compete for the same slot; exactly one active hold/appointment must remain.

Each production decision should also record its evidence query, trade-off, owner and review date.


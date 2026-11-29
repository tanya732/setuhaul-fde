-- A coordinator asks the warehouse planner for extra capacity; only an approval creates the slot.
CREATE TABLE IF NOT EXISTS capacity_requests (
    request_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES operations_cases(case_id),
    shipment_id TEXT NOT NULL REFERENCES shipments(shipment_id),
    facility_id TEXT NOT NULL REFERENCES facilities(facility_id),
    dock_id TEXT NOT NULL REFERENCES docks(dock_id),
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    note TEXT NOT NULL,
    urgency TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING','APPROVED','REJECTED','WITHDRAWN')),
    requested_by TEXT NOT NULL,
    request_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    answer_by TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    decision_reason TEXT,
    suggested_start TEXT,
    suggested_end TEXT,
    slot_id TEXT REFERENCES appointment_slots(slot_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_pending_capacity_request_per_case
ON capacity_requests(case_id) WHERE status = 'PENDING';
CREATE INDEX IF NOT EXISTS ix_capacity_requests_facility
ON capacity_requests(facility_id, status, answer_by);

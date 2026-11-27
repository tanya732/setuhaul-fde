PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS slot_holds (
    hold_id TEXT PRIMARY KEY,
    slot_id TEXT NOT NULL REFERENCES appointment_slots(slot_id),
    shipment_id TEXT NOT NULL REFERENCES shipments(shipment_id),
    owner_subject TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE','CONFIRMED','RELEASED','EXPIRED')),
    expires_at TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_active_hold_per_slot
ON slot_holds(slot_id) WHERE status = 'ACTIVE';

CREATE UNIQUE INDEX IF NOT EXISTS ux_active_hold_per_shipment
ON slot_holds(shipment_id) WHERE status = 'ACTIVE';

CREATE TABLE IF NOT EXISTS conversation_history (
    session_id TEXT NOT NULL,
    sequence_no INTEGER NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('human','ai','tool')),
    content_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(session_id, sequence_no)
);

CREATE TABLE IF NOT EXISTS tool_audit (
    audit_id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    actor_subject TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    result_code TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_tool_audit_trace ON tool_audit(trace_id, created_at);


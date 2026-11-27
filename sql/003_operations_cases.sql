CREATE TABLE IF NOT EXISTS scheduling_incidents (
    incident_id TEXT PRIMARY KEY REFERENCES receiving_closures(closure_id)
);
CREATE TABLE IF NOT EXISTS operations_cases (
    case_id TEXT PRIMARY KEY,
    shipment_id TEXT NOT NULL REFERENCES shipments(shipment_id),
    facility_id TEXT NOT NULL REFERENCES facilities(facility_id),
    incident_id TEXT REFERENCES scheduling_incidents(incident_id),
    evidence_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','RESOLVED')),
    owner_subject TEXT,
    next_update_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_open_case_per_shipment
ON operations_cases(shipment_id) WHERE status='OPEN';

CREATE TABLE IF NOT EXISTS case_messages (
    sequence INTEGER PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES operations_cases(case_id),
    author_subject TEXT NOT NULL,
    author_type TEXT NOT NULL CHECK (author_type IN ('driver','coordinator','system')),
    request_id TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(case_id, author_subject, request_id)
);
CREATE TABLE IF NOT EXISTS conversation_owners (
    session_id TEXT PRIMARY KEY,
    actor_subject TEXT NOT NULL,
    driver_id TEXT,
    role TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS case_conversations (
    case_id TEXT NOT NULL REFERENCES operations_cases(case_id),
    session_id TEXT NOT NULL REFERENCES conversation_owners(session_id),
    PRIMARY KEY (case_id, session_id)
);
CREATE TABLE IF NOT EXISTS operations_audit (
    event_id INTEGER PRIMARY KEY,
    facility_id TEXT NOT NULL REFERENCES facilities(facility_id),
    actor_subject TEXT NOT NULL,
    action TEXT NOT NULL,
    reference TEXT NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

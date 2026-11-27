CREATE TABLE IF NOT EXISTS approval_requests (
    proposal_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES operations_cases(case_id),
    facility_id TEXT NOT NULL REFERENCES facilities(facility_id),
    status TEXT NOT NULL CHECK (status IN ('PENDING','COMMITTED','REJECTED','EXPIRED','STALE')),
    moves_json TEXT NOT NULL,
    signature TEXT NOT NULL,
    urgency TEXT NOT NULL,
    reason TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    decided_by TEXT,
    decision_reason TEXT,
    decision_key TEXT,
    decision_action TEXT,
    decided_at TEXT,
    trace_id TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_equivalent_pending_proposal
ON approval_requests(case_id, signature) WHERE status='PENDING';

CREATE TABLE IF NOT EXISTS approval_notifications (
    job_id TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL REFERENCES approval_requests(proposal_id),
    channel TEXT NOT NULL,
    recipient TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('QUEUED','SENDING','RETRY','SENT','FAILED','SKIPPED')),
    due_at TEXT NOT NULL,
    lease_until TEXT,
    lease_token TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    UNIQUE(proposal_id, channel, recipient)
);

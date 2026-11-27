CREATE TABLE IF NOT EXISTS shipment_scheduling_policy (
    shipment_id TEXT PRIMARY KEY REFERENCES shipments(shipment_id),
    urgency TEXT NOT NULL CHECK (urgency IN ('routine','time_sensitive','urgent','emergency')),
    latest_unload_by TEXT,
    deadline_source TEXT,
    handling_json TEXT NOT NULL DEFAULT '[]',
    verified_by TEXT NOT NULL,
    verification_reason TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS shipment_cargo_tags (
    shipment_id TEXT NOT NULL REFERENCES shipment_scheduling_policy(shipment_id),
    tag TEXT NOT NULL,
    PRIMARY KEY (shipment_id, tag)
);
CREATE TABLE IF NOT EXISTS facility_schedule_coverage (
    facility_id TEXT NOT NULL REFERENCES facilities(facility_id),
    local_date TEXT NOT NULL,
    published_at TEXT NOT NULL,
    valid_until TEXT NOT NULL,
    published_by TEXT NOT NULL,
    PRIMARY KEY (facility_id, local_date)
);
CREATE TABLE IF NOT EXISTS receiving_closures (
    closure_id TEXT PRIMARY KEY,
    facility_id TEXT NOT NULL REFERENCES facilities(facility_id),
    scope TEXT NOT NULL CHECK (scope IN ('facility','gate','dock')),
    dock_id TEXT REFERENCES docks(dock_id),
    starts_at TEXT NOT NULL,
    ends_at TEXT,
    cleared_at TEXT,
    cleared_by TEXT,
    reported_by TEXT NOT NULL,
    reason TEXT NOT NULL,
    CHECK ((scope = 'dock') = (dock_id IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS appointment_locks (
    appointment_id TEXT PRIMARY KEY REFERENCES appointments(appointment_id),
    locked_by TEXT NOT NULL,
    reason TEXT NOT NULL
);

-- A coordinator's offer of one slot to a driver. The offer holds the slot (slot_holds)
-- until the driver accepts, declines, or the offer expires.
CREATE TABLE IF NOT EXISTS slot_offers (
    offer_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES operations_cases(case_id),
    shipment_id TEXT NOT NULL REFERENCES shipments(shipment_id),
    slot_id TEXT NOT NULL REFERENCES appointment_slots(slot_id),
    hold_id TEXT NOT NULL REFERENCES slot_holds(hold_id),
    status TEXT NOT NULL CHECK (status IN ('OFFERED','ACCEPTED','DECLINED','EXPIRED','WITHDRAWN')),
    offered_by TEXT NOT NULL,
    request_id TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_open_offer_per_shipment
ON slot_offers(shipment_id) WHERE status = 'OFFERED';

-- A1. Shipments whose latest ETA differs from the newest ETA event.
SELECT s.shipment_id, s.latest_eta_ts, v.effective_eta_ts AS newest_eta_event
FROM shipments s
LEFT JOIN v_latest_eta v ON v.shipment_id = s.shipment_id
WHERE COALESCE(s.latest_eta_ts, '') <> COALESCE(v.effective_eta_ts, '');

-- A2. Active appointments that point at a slot which is blocked or closed.
SELECT a.appointment_id, a.shipment_id, a.slot_id, sl.slot_status, sl.block_reason
FROM appointments a
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
  AND sl.slot_status <> 'OPEN';

-- A3. Appointment dock incompatibility with required shipment dock type.
SELECT a.appointment_id, a.shipment_id, s.required_dock_type, d.dock_type
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN docks d ON d.dock_id = sl.dock_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
  AND s.required_dock_type <> d.dock_type;

-- A4. Refrigerated shipments assigned to docks that do not support refrigeration.
SELECT a.appointment_id, a.shipment_id, d.dock_code
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN docks d ON d.dock_id = sl.dock_id
WHERE s.temperature_control_required = 1
  AND d.supports_refrigerated = 0
  AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS');

-- A5. Active appointments overlapping a dock outage or breakdown.
SELECT a.appointment_id, a.shipment_id, e.dock_event_id, e.event_type
FROM appointments a
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN dock_status_events e ON e.dock_id = sl.dock_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
  AND e.event_start_ts < sl.slot_end_ts
  AND COALESCE(e.event_end_ts, sl.slot_end_ts) > sl.slot_start_ts;

-- A6. Threads without a linked shipment where the driver has multiple active shipments.
SELECT t.thread_id, t.driver_id, COUNT(s.shipment_id) AS active_shipments
FROM chat_threads t
JOIN shipments s ON s.driver_id = t.driver_id
WHERE t.shipment_id IS NULL
  AND s.current_status NOT IN ('COMPLETED','CANCELLED')
GROUP BY t.thread_id, t.driver_id
HAVING COUNT(s.shipment_id) > 1;

-- A7. Duplicate external chat messages or duplicate message text/timestamps.
SELECT COALESCE(external_message_id, thread_id || '|' || message_ts || '|' || message_text) AS dedupe_key,
       COUNT(*) AS copies
FROM chat_messages
GROUP BY dedupe_key
HAVING COUNT(*) > 1;

-- A8. Confirm existing database integrity indexes.
SELECT name, sql FROM sqlite_master
WHERE type='index' AND name IN (
  'ux_active_appointment_per_slot',
  'ux_current_active_appointment_per_shipment'
);

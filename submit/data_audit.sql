-- SetuHaul data audit: every finding in 01_problem_definition_and_data_audit.md
-- comes from a query in this file.
-- Run (read-only):
--   sqlite3 -readonly -header -column data/setuhaul.db < submit/data_audit.sql
-- All queries are SELECTs. Nothing is written.
-- Durations are computed with strftime('%s'), which respects the +05:30 offset.

.print '=== F. Facts (counts) ==='

-- F1. Row count per table
.print 'F1. Row count per table'
SELECT 'facilities' AS table_name, COUNT(*) AS n FROM facilities
UNION ALL SELECT 'docks', COUNT(*) FROM docks
UNION ALL SELECT 'facility_rules', COUNT(*) FROM facility_rules
UNION ALL SELECT 'facility_contacts', COUNT(*) FROM facility_contacts
UNION ALL SELECT 'carriers', COUNT(*) FROM carriers
UNION ALL SELECT 'drivers', COUNT(*) FROM drivers
UNION ALL SELECT 'vehicle_types', COUNT(*) FROM vehicle_types
UNION ALL SELECT 'vehicles', COUNT(*) FROM vehicles
UNION ALL SELECT 'shipments', COUNT(*) FROM shipments
UNION ALL SELECT 'eta_updates', COUNT(*) FROM eta_updates
UNION ALL SELECT 'appointment_slots', COUNT(*) FROM appointment_slots
UNION ALL SELECT 'appointments', COUNT(*) FROM appointments
UNION ALL SELECT 'facility_checkins', COUNT(*) FROM facility_checkins
UNION ALL SELECT 'dock_status_events', COUNT(*) FROM dock_status_events
UNION ALL SELECT 'chat_threads', COUNT(*) FROM chat_threads
UNION ALL SELECT 'chat_messages', COUNT(*) FROM chat_messages
UNION ALL SELECT 'driver_exceptions', COUNT(*) FROM driver_exceptions
UNION ALL SELECT 'operational_messages', COUNT(*) FROM operational_messages;

-- F2. Facilities: hours, grace, default unload
.print 'F2. Facilities: hours, grace, default unload'
SELECT facility_id, open_time, close_time, checkin_grace_min, default_unload_min
FROM facilities ORDER BY facility_id;

-- F3. Docks by facility and type
.print 'F3. Docks by facility and type'
SELECT facility_id, dock_type, COUNT(*) AS docks,
       GROUP_CONCAT(dock_code || '(' || dock_status || ', max ' || max_vehicle_weight_kg || ' kg)', '; ') AS detail
FROM docks GROUP BY facility_id, dock_type ORDER BY facility_id, dock_type;

-- F4. Shipments by status
.print 'F4. Shipments by status'
SELECT current_status, COUNT(*) AS n FROM shipments GROUP BY 1 ORDER BY 2 DESC;

-- F5. Shipments by priority
.print 'F5. Shipments by priority'
SELECT priority_code, COUNT(*) AS n FROM shipments GROUP BY 1
ORDER BY CASE priority_code WHEN 'CRITICAL' THEN 1 WHEN 'HIGH' THEN 2 WHEN 'NORMAL' THEN 3 ELSE 4 END;

-- F6. Slots by facility, day, status and length
.print 'F6. Slots by facility, day, status and length'
SELECT sl.facility_id, substr(sl.slot_start_ts, 1, 10) AS day, d.dock_type, sl.slot_status,
       (strftime('%s', sl.slot_end_ts) - strftime('%s', sl.slot_start_ts)) / 60 AS slot_min,
       COUNT(*) AS slots, MIN(substr(sl.slot_start_ts, 12, 5)) AS first_start,
       MAX(substr(sl.slot_end_ts, 12, 5)) AS last_end
FROM appointment_slots sl JOIN docks d ON d.dock_id = sl.dock_id
GROUP BY 1, 2, 3, 4, 5 ORDER BY 1, 2, 3, 4;

-- F7. Appointments by status and is_current
.print 'F7. Appointments by status and is_current'
SELECT appointment_status, is_current, COUNT(*) AS n FROM appointments GROUP BY 1, 2 ORDER BY 1, 2;

-- F8. Facility rules
.print 'F8. Facility rules'
SELECT rule_id, facility_id, rule_type, rule_value, description FROM facility_rules ORDER BY rule_id;

.print '=== E. Estimates (predicted values) ==='

-- E1. ETA updates by source and confidence
.print 'E1. ETA updates by source and confidence'
SELECT source_type, confidence_code, COUNT(*) AS n FROM eta_updates GROUP BY 1, 2 ORDER BY 1, 2;

-- E2. Effective ETA source per shipment (v_latest_eta)
.print 'E2. Effective ETA source per shipment (v_latest_eta)'
SELECT eta_source, eta_confidence, COUNT(*) AS shipments FROM v_latest_eta GROUP BY 1, 2 ORDER BY 1, 2;

-- E3. expected_unload_min by required dock type
.print 'E3. expected_unload_min by required dock type'
SELECT required_dock_type, expected_unload_min, COUNT(*) AS shipments,
       GROUP_CONCAT(shipment_id, ',') AS shipment_ids
FROM shipments GROUP BY 1, 2 ORDER BY 1, 2;

.print '=== D. Data issues ==='

-- D1. Active booking whose expected unload is longer than its slot
.print 'D1. Active booking whose expected unload is longer than its slot'
SELECT a.appointment_id, a.shipment_id, s.priority_code, a.appointment_status, d.dock_code,
       substr(sl.slot_start_ts, 12, 5) || '-' || substr(sl.slot_end_ts, 12, 5) AS slot,
       (strftime('%s', sl.slot_end_ts) - strftime('%s', sl.slot_start_ts)) / 60 AS slot_min,
       s.expected_unload_min AS unload_min
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN docks d ON d.dock_id = sl.dock_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
  AND s.expected_unload_min * 60 > strftime('%s', sl.slot_end_ts) - strftime('%s', sl.slot_start_ts)
ORDER BY a.appointment_id;

-- D1b. Shipments that no slot of their dock type can ever hold (unload > longest slot)
.print 'D1b. Shipments that no slot of their dock type can ever hold (unload > longest slot)'
SELECT s.shipment_id, s.priority_code, s.current_status, s.required_dock_type, s.expected_unload_min,
       MAX((strftime('%s', sl.slot_end_ts) - strftime('%s', sl.slot_start_ts)) / 60) AS longest_slot_min
FROM shipments s
JOIN docks d ON d.facility_id = s.destination_facility_id
            AND (s.required_dock_type = 'ANY' OR d.dock_type = s.required_dock_type)
JOIN appointment_slots sl ON sl.dock_id = d.dock_id
GROUP BY s.shipment_id
HAVING s.expected_unload_min > longest_slot_min
ORDER BY s.shipment_id;

-- D2. Active booking that will be missed: latest ETA is after the slot start
.print 'D2. Active booking that will be missed: latest ETA is after the slot start'
SELECT a.appointment_id, a.shipment_id, a.appointment_status,
       substr(sl.slot_start_ts, 12, 5) || '-' || substr(sl.slot_end_ts, 12, 5) AS slot,
       substr(v.effective_eta_ts, 12, 5) AS latest_eta, v.eta_confidence,
       (strftime('%s', v.effective_eta_ts) - strftime('%s', sl.slot_start_ts)) / 60 AS eta_after_start_min,
       substr(c.gate_in_ts, 12, 5) AS gate_in,
       CASE WHEN CAST(strftime('%s', COALESCE(c.gate_in_ts, v.effective_eta_ts)) AS INTEGER)
                 + s.expected_unload_min * 60
                 > CAST(strftime('%s', sl.slot_end_ts) AS INTEGER) THEN 'YES' ELSE 'no' END AS arrival_plus_unload_past_slot_end
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN v_latest_eta v ON v.shipment_id = a.shipment_id
LEFT JOIN facility_checkins c ON c.shipment_id = a.shipment_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
  AND a.is_current = 1
  AND CAST(strftime('%s', v.effective_eta_ts) AS INTEGER) > CAST(strftime('%s', sl.slot_start_ts) AS INTEGER)
ORDER BY a.appointment_id;

-- D3. Active booking where the load is heavier than the booked dock allows
.print 'D3. Active booking where the load is heavier than the booked dock allows'
SELECT a.appointment_id, a.shipment_id, s.priority_code, a.appointment_status, d.dock_code,
       s.load_weight_kg, d.max_vehicle_weight_kg,
       (SELECT GROUP_CONCAT(d2.dock_code, ',') FROM docks d2
         WHERE d2.facility_id = d.facility_id AND d2.dock_type = d.dock_type
           AND d2.max_vehicle_weight_kg >= s.load_weight_kg) AS same_type_docks_that_fit
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN docks d ON d.dock_id = sl.dock_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
  AND s.load_weight_kg > d.max_vehicle_weight_kg
ORDER BY a.appointment_id;

-- D4. Pending bookings with no warehouse confirmation, and the state of the message that asked for it
.print 'D4. Pending bookings with no warehouse confirmation, and the state of the message that asked for it'
SELECT a.appointment_id, a.shipment_id, a.appointment_status, a.warehouse_confirmation_ref,
       substr(sl.slot_start_ts, 12, 5) AS slot_start,
       om.operational_message_id, om.channel, om.delivery_status, om.subject
FROM appointments a
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
LEFT JOIN operational_messages om ON om.appointment_id = a.appointment_id OR
     (om.appointment_id IS NULL AND om.shipment_id = a.shipment_id)
WHERE a.appointment_status = 'PENDING_CONFIRMATION'
ORDER BY a.appointment_id;

-- D5. Operational messages that were not delivered (FAILED or still QUEUED)
.print 'D5. Operational messages that were not delivered (FAILED or still QUEUED)'
SELECT operational_message_id, shipment_id, appointment_id, channel, recipient_address,
       delivery_status, subject
FROM operational_messages
WHERE delivery_status IN ('FAILED','QUEUED')
ORDER BY operational_message_id;

-- D5b. All operational messages (context)
.print 'D5b. All operational messages (context)'
SELECT operational_message_id, shipment_id, appointment_id, channel, delivery_status, subject
FROM operational_messages ORDER BY operational_message_id;

-- D6. Duplicate driver message: flagged duplicates and whether external_message_id can find them
.print 'D6. Duplicate driver message: flagged duplicates and whether external_message_id can find them'
SELECT m.chat_message_id, m.thread_id, t.driver_id, t.shipment_id, m.external_message_id,
       m.is_duplicate, substr(m.message_ts, 12, 5) AS ts,
       (SELECT COUNT(*) FROM chat_messages x
         WHERE x.external_message_id = m.external_message_id
           AND x.chat_message_id <> m.chat_message_id) AS other_rows_same_external_id,
       m.message_text
FROM chat_messages m JOIN chat_threads t ON t.thread_id = m.thread_id
WHERE m.is_duplicate = 1;

-- D6b. Open threads per driver and shipment (more than one = split conversation)
.print 'D6b. Open threads per driver and shipment (more than one = split conversation)'
SELECT t.driver_id, t.shipment_id, COUNT(*) AS threads,
       GROUP_CONCAT(t.thread_id || ':' || t.thread_status, ', ') AS thread_list
FROM chat_threads t
GROUP BY t.driver_id, t.shipment_id
HAVING COUNT(*) > 1;

-- D6c. Driver messages in those threads (same report, two external ids)
.print 'D6c. Driver messages in those threads (same report, two external ids)'
SELECT m.chat_message_id, m.thread_id, m.external_message_id, m.is_duplicate,
       substr(m.message_ts, 12, 5) AS ts, m.message_text
FROM chat_messages m JOIN chat_threads t ON t.thread_id = m.thread_id
WHERE t.driver_id = 'DRV006' AND t.shipment_id = 'SHP1006' AND m.sender_type = 'DRIVER'
ORDER BY m.message_ts, m.chat_message_id;

-- D6d. Exceptions sharing a dedupe_key
.print 'D6d. Exceptions sharing a dedupe_key'
SELECT e.exception_id, e.thread_id, e.shipment_id, e.exception_status, e.dedupe_key
FROM driver_exceptions e
WHERE e.dedupe_key IN (SELECT dedupe_key FROM driver_exceptions
                       WHERE dedupe_key IS NOT NULL GROUP BY dedupe_key HAVING COUNT(*) > 1)
ORDER BY e.exception_id;

-- D7. Driver messages that need human review but have no extracted ETA
.print 'D7. Driver messages that need human review but have no extracted ETA'
SELECT m.chat_message_id, m.thread_id, t.shipment_id, m.parsed_intent, m.extracted_eta_ts,
       m.requires_human_review, m.message_text
FROM chat_messages m JOIN chat_threads t ON t.thread_id = m.thread_id
WHERE m.sender_type = 'DRIVER' AND m.requires_human_review = 1 AND m.extracted_eta_ts IS NULL
ORDER BY m.chat_message_id;

-- D8. LOW-confidence effective ETAs, and shipments with more than one ETA update
.print 'D8. LOW-confidence effective ETAs, and shipments with more than one ETA update'
SELECT v.shipment_id, v.effective_eta_ts, v.eta_source, v.eta_confidence, v.eta_note
FROM v_latest_eta v WHERE v.eta_confidence = 'LOW' ORDER BY v.shipment_id;

SELECT e.shipment_id, e.eta_update_id, e.declared_eta_ts, e.confidence_code, e.created_at
FROM eta_updates e
WHERE e.shipment_id IN (SELECT shipment_id FROM eta_updates GROUP BY shipment_id HAVING COUNT(*) > 1)
ORDER BY e.shipment_id, e.created_at;

-- D9. Threads with no shipment link where the driver has more than one active shipment
.print 'D9. Threads with no shipment link where the driver has more than one active shipment'
SELECT t.thread_id, t.driver_id, t.thread_status, t.thread_intent,
       COUNT(s.shipment_id) AS active_shipments, GROUP_CONCAT(s.shipment_id, ',') AS candidates
FROM chat_threads t
JOIN shipments s ON s.driver_id = t.driver_id
WHERE t.shipment_id IS NULL AND s.current_status NOT IN ('COMPLETED','CANCELLED')
GROUP BY t.thread_id, t.driver_id
HAVING COUNT(s.shipment_id) > 1;

-- D10. Active bookings overlapping a dock status event
.print 'D10. Active bookings overlapping a dock status event'
SELECT a.appointment_id, a.shipment_id, d.dock_code,
       substr(sl.slot_start_ts, 12, 5) || '-' || substr(sl.slot_end_ts, 12, 5) AS slot,
       e.dock_event_id, e.event_type,
       substr(e.event_start_ts, 12, 5) || '-' || COALESCE(substr(e.event_end_ts, 12, 5), 'open') AS event_window,
       e.reason
FROM appointments a
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN docks d ON d.dock_id = sl.dock_id
JOIN dock_status_events e ON e.dock_id = sl.dock_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
  AND e.event_type <> 'REOPENED'
  AND strftime('%s', e.event_start_ts) < strftime('%s', sl.slot_end_ts)
  AND (e.event_end_ts IS NULL OR strftime('%s', e.event_end_ts) > strftime('%s', sl.slot_start_ts))
ORDER BY a.appointment_id;

-- D10b. All dock status events (context)
.print 'D10b. All dock status events (context)'
SELECT e.dock_event_id, d.facility_id, d.dock_code, e.event_type, e.event_start_ts, e.event_end_ts, e.reason
FROM dock_status_events e JOIN docks d ON d.dock_id = e.dock_id ORDER BY e.dock_event_id;

-- D11. Check-ins: yard state versus booking
.print 'D11. Check-ins: yard state versus booking'
SELECT c.shipment_id, s.current_status, c.arrival_state, c.queue_state,
       substr(c.gate_in_ts, 12, 5) AS gate_in, substr(c.unload_start_ts, 12, 5) AS unload_start,
       substr(c.unload_end_ts, 12, 5) AS unload_end, s.expected_unload_min,
       a.appointment_id, a.appointment_status,
       substr(sl.slot_start_ts, 12, 5) || '-' || substr(sl.slot_end_ts, 12, 5) AS slot
FROM facility_checkins c
JOIN shipments s ON s.shipment_id = c.shipment_id
LEFT JOIN appointments a ON a.shipment_id = c.shipment_id AND a.is_current = 1
LEFT JOIN appointment_slots sl ON sl.slot_id = a.slot_id
ORDER BY c.shipment_id;

-- D12. Appointment outcome contradicts shipment status (no-show / cancelled)
.print 'D12. Appointment outcome contradicts shipment status (no-show / cancelled)'
SELECT a.appointment_id, a.shipment_id, a.appointment_status, a.is_current,
       s.current_status AS shipment_status, a.cancellation_reason,
       (SELECT COUNT(*) FROM appointments x WHERE x.shipment_id = a.shipment_id AND x.is_current = 1
          AND x.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')) AS active_replacements
FROM appointments a JOIN shipments s ON s.shipment_id = a.shipment_id
WHERE (a.appointment_status = 'NO_SHOW' AND s.current_status NOT IN ('CANCELLED','COMPLETED'))
   OR s.current_status = 'CANCELLED'
ORDER BY a.appointment_id;

-- D12b. Threads and messages about cancelled shipments
.print 'D12b. Threads and messages about cancelled shipments'
SELECT t.thread_id, t.shipment_id, t.thread_status, t.thread_intent,
       (SELECT GROUP_CONCAT(om.operational_message_id || ':' || om.channel || ':' || om.delivery_status, ', ')
          FROM operational_messages om WHERE om.shipment_id = t.shipment_id) AS operational_messages
FROM chat_threads t JOIN shipments s ON s.shipment_id = t.shipment_id
WHERE s.current_status = 'CANCELLED';

-- D13. No single as-of time: latest write per table, and active bookings whose slot ended before the newest write
.print 'D13. No single as-of time: latest write per table, and active bookings whose slot ended before the newest write'
SELECT 'shipments' AS source, MIN(updated_at) AS earliest, MAX(updated_at) AS latest FROM shipments
UNION ALL SELECT 'appointments', MIN(updated_at), MAX(updated_at) FROM appointments
UNION ALL SELECT 'facility_checkins', MIN(updated_at), MAX(updated_at) FROM facility_checkins
UNION ALL SELECT 'chat_messages', MIN(message_ts), MAX(message_ts) FROM chat_messages
UNION ALL SELECT 'operational_messages', MIN(sent_at), MAX(sent_at) FROM operational_messages
UNION ALL SELECT 'eta_updates', MIN(created_at), MAX(created_at) FROM eta_updates;

SELECT a.appointment_id, a.shipment_id, a.appointment_status, s.current_status,
       substr(sl.slot_start_ts, 12, 5) || '-' || substr(sl.slot_end_ts, 12, 5) AS slot
FROM appointments a
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN shipments s ON s.shipment_id = a.shipment_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
  AND CAST(strftime('%s', sl.slot_end_ts) AS INTEGER)
      < (SELECT MAX(CAST(strftime('%s', updated_at) AS INTEGER)) FROM shipments)
ORDER BY sl.slot_end_ts, a.appointment_id;

-- D14. Facility opening hours versus the slot grid
.print 'D14. Facility opening hours versus the slot grid'
SELECT f.facility_id, f.open_time, f.close_time,
       MIN(substr(sl.slot_start_ts, 12, 5)) AS first_slot_start,
       MAX(substr(sl.slot_end_ts, 12, 5)) AS last_slot_end,
       (SELECT rule_value FROM facility_rules r
         WHERE r.facility_id = f.facility_id AND r.rule_type = 'LAST_NEW_START_TIME') AS last_new_start_rule,
       SUM(CASE WHEN substr(sl.slot_start_ts, 12, 5) > '21:00' THEN 1 ELSE 0 END) AS slots_starting_after_2100
FROM facilities f JOIN appointment_slots sl ON sl.facility_id = f.facility_id
GROUP BY f.facility_id ORDER BY f.facility_id;

-- D15. Facility contacts with missing email or placeholder name
.print 'D15. Facility contacts with missing email or placeholder name'
SELECT contact_id, facility_id, contact_role, contact_name, email, phone, active_flag
FROM facility_contacts
WHERE email IS NULL OR TRIM(email) = '' OR contact_name LIKE '%Vacant%'
ORDER BY contact_id;

.print '=== C. Controls (expected: zero rows) ==='

-- C1. shipments.latest_eta_ts differs from the newest ETA event
.print 'C1. shipments.latest_eta_ts differs from the newest ETA event'
SELECT s.shipment_id, s.latest_eta_ts, v.effective_eta_ts
FROM shipments s JOIN v_latest_eta v ON v.shipment_id = s.shipment_id
WHERE COALESCE(s.latest_eta_ts, '') <> COALESCE(v.effective_eta_ts, '');

-- C2. Active booking on a BLOCKED or CLOSED slot
.print 'C2. Active booking on a BLOCKED or CLOSED slot'
SELECT a.appointment_id, a.slot_id, sl.slot_status
FROM appointments a JOIN appointment_slots sl ON sl.slot_id = a.slot_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
  AND sl.slot_status <> 'OPEN';

-- C3. Active booking on a dock of the wrong type
.print 'C3. Active booking on a dock of the wrong type'
SELECT a.appointment_id, s.required_dock_type, d.dock_type
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN docks d ON d.dock_id = sl.dock_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
  AND s.required_dock_type <> 'ANY' AND s.required_dock_type <> d.dock_type;

-- C4. Temperature-controlled load booked on a non-reefer dock
.print 'C4. Temperature-controlled load booked on a non-reefer dock'
SELECT a.appointment_id, d.dock_code
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN docks d ON d.dock_id = sl.dock_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
  AND s.temperature_control_required = 1 AND d.supports_refrigerated = 0;

-- C5. Shipment carrier differs from its driver or vehicle carrier
.print 'C5. Shipment carrier differs from its driver or vehicle carrier'
SELECT s.shipment_id, s.carrier_id, dr.carrier_id AS driver_carrier, v.carrier_id AS vehicle_carrier
FROM shipments s
JOIN drivers dr ON dr.driver_id = s.driver_id
JOIN vehicles v ON v.vehicle_id = s.vehicle_id
WHERE s.carrier_id <> dr.carrier_id OR s.carrier_id <> v.carrier_id;

-- C6. Temperature-controlled load on a truck without refrigeration
.print 'C6. Temperature-controlled load on a truck without refrigeration'
SELECT s.shipment_id, s.vehicle_id
FROM shipments s JOIN vehicles v ON v.vehicle_id = s.vehicle_id
WHERE s.temperature_control_required = 1 AND v.refrigeration_capable = 0;

-- C7. Two active bookings on one slot, or two current active bookings for one shipment
.print 'C7. Two active bookings on one slot, or two current active bookings for one shipment'
SELECT 'slot' AS scope, slot_id AS ref, COUNT(*) AS active
FROM appointments WHERE appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
GROUP BY slot_id HAVING COUNT(*) > 1
UNION ALL
SELECT 'shipment', shipment_id, COUNT(*)
FROM appointments WHERE is_current = 1 AND appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
GROUP BY shipment_id HAVING COUNT(*) > 1;

-- C8. Overlapping slots on the same dock
.print 'C8. Overlapping slots on the same dock'
SELECT a.slot_id, b.slot_id AS overlaps_with, a.dock_id
FROM appointment_slots a JOIN appointment_slots b
  ON a.dock_id = b.dock_id AND a.slot_id < b.slot_id
 AND strftime('%s', a.slot_start_ts) < strftime('%s', b.slot_end_ts)
 AND strftime('%s', b.slot_start_ts) < strftime('%s', a.slot_end_ts);

-- C9. Thread, exception and shipment point at different drivers
.print 'C9. Thread, exception and shipment point at different drivers'
SELECT t.thread_id, t.driver_id AS thread_driver, s.driver_id AS shipment_driver
FROM chat_threads t JOIN shipments s ON s.shipment_id = t.shipment_id
WHERE t.driver_id <> s.driver_id
UNION ALL
SELECT e.exception_id, e.driver_id, t.driver_id
FROM driver_exceptions e JOIN chat_threads t ON t.thread_id = e.thread_id
WHERE e.driver_id <> t.driver_id OR COALESCE(e.shipment_id, '') <> COALESCE(t.shipment_id, '');

-- C10. The two integrity indexes that do exist (rows expected: 2)
.print 'C10. The two integrity indexes that do exist (rows expected: 2)'
SELECT name, sql FROM sqlite_master
WHERE type = 'index' AND name IN ('ux_active_appointment_per_slot','ux_current_active_appointment_per_shipment');

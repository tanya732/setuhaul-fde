# SetuHaul delay assistant: client readout

**For:** Head of Operations and Warehouse Planner, Jaipur DC

## What it does today

- **Drivers** report delays in a chat. The assistant finds their shipment (asking which one if they have two) and opens a case for operations when a problem is reported. It lists only receiving windows that truly fit: dock type, refrigeration, weight, hours, closures, arrival time and verified deadlines. These are options, not bookings. A hold lasts 5 minutes. Only a confirmation books.
- **Coordinators** see every reported problem in one "Needs attention" list. They can update the arrival time (suggested from the driver's words), view the dock board, book or offer a slot, ask the planner for extra capacity, apply a suggested plan, or record a hand-off (cold storage, another receiver, reroute) with the next update time.
- **The warehouse planner** approves or rejects capacity requests with a reason and a suggested time, publishes a full day of standard slots in one click, and reports dock, gate or facility closures. Planners never see driver details or chats.

## How it decides

- **Priority:** Critical, then High, Normal, Low. It comes from the shipment's priority code. A coordinator can raise it, with a reason. "Urgent" or "emergency" also needs a verified unload deadline.
- **Moving a booking:** only later, and only to make room for a higher-priority load. At most 12 hours for perishable goods (refrigerated, tagged perishable, or food) and 24 hours for others.
- **Never broken:** verified deadlines are always kept. Trucks at the gate or on the dock are never bumped.
- **People approve:** every suggested plan shows its reasons and score. A coordinator approves it. Every moved driver is told why.
- **Changes need a coordinator:** the assistant cannot change a booking that is already confirmed or waiting for approval.

## What we proved

- **No slot was ever promised twice.** 134 requests sent at the same moment produced 2 bookings and 0 double bookings.
- **Unsafe slots are refused.** If a slot stops fitting between choosing and confirming (for example, its dock closes), the booking is refused and the driver gets fresh options.

## Limits and open risks (most important first)

1. **Slot length blocks both Critical loads.** Every standard slot is 60 minutes. Four loads need 70 to 75 minutes to unload, including both Critical ones (SHP1009, SHP1014). The system will not book a 75-minute unload into a 60-minute slot, so today it cannot rebook those two. Your warehouse already books such loads into 60-minute slots.
2. **No live GPS.** Arrival times come from the plan, the driver or operations. Uncertain ones are not booked until someone confirms them.
3. **One day of slots.** The data covers 4 Aug 2026 only. Later days need the planner to publish them.
4. **Chat understanding.** The offline mode spots key words ("late", "breakdown", "after 7") but cannot read free text like the AI mode. The AI mode has only been tested against a simulated model, not a live one.
5. **Messages can fail quietly.** The data shows a failed warehouse email (OM004). Our own alerts retry, but email and WhatsApp to drivers are simulated, not live.
6. **Duplicates across chats.** The same message sent in two chat threads (THR001 and THR009) is not merged automatically.
7. **Not production-ready yet.** Screens refresh every 15 seconds, not instantly. Sign-in is a demo; drivers need real accounts with phone sign-in. It is sized for one site on one database; more sites and staff need a production database.
8. **People keep the hard calls.** Safety, penalties, customs, hazardous goods and disputes stay with your team. The system only records them and routes them to the right person.

## Decisions we need from you

1. **What is a slot:** a start time (unloading may run past the hour) or a fixed block? This unblocks SHP1009 and SHP1014.
2. **Who verifies** urgency and unload deadlines?
3. **Move limits:** are 12 hours (perishable) and 24 hours (other) right?
4. **Timings:** is a 5-minute hold right? Should the planner answer within 15 minutes for urgent requests and 30 for others?
5. **Planning ahead:** how many days ahead should the planner publish slots?

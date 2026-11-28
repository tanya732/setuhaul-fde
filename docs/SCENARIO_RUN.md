# SetuHaul multi-day disruption demo

The fixture replays a Jaipur receiving closure on 5 August 2026. The sole
published dock window the following day is reserved. A perishable shipment
must unload by 14:00 IST on 6 August. The lower-urgency load can safely move to
13:00 IST on 7 August. A separate medical shipment has no compatible window
within its deadline and stays with operations.

## Start the demo

From the project root, activate the virtual environment. Create a new
temporary copy of the database. The seed command refuses to overwrite a file.

```bash
source .venv/bin/activate
DEMO_DB="$(mktemp -d)/disruption.db"
python -m scripts.seed_disruption_demo "$DEMO_DB"
echo "$DEMO_DB"
SETUHAUL_DB_PATH="$DEMO_DB" SETUHAUL_NOTIFICATION_MODE=simulated \
  python -m uvicorn backend.app:app --host 127.0.0.1 --port 8080
```

Start each frontend in its own terminal from the same project root.

```bash
.venv/bin/python -m streamlit run frontend/app.py --server.port 8501
.venv/bin/python -m streamlit run frontend/coordinator.py --server.port 8502
```

1. At http://localhost:8501, connect **DRV013** and select **SHP1013**.
   Choose **Find later slots**, then **Ask operations to review**. Verify the
   request is pending and the original booking remains in place.
2. In a separate terminal, run the simulated alert worker using the same
   printed database path.

   ```bash
   SETUHAUL_DB_PATH=/path/printed/above/disruption.db SETUHAUL_NOTIFICATION_MODE=simulated \
     .venv/bin/python -m backend.notifications --once
   ```

3. At http://localhost:8502, connect the demo coordinator for **FAC-JAI-01**.
   **Needs attention** lists the case with its pending request first. Check the simulated alert
   status, the two windows, and the deadlines. Expand **Linked case and
   messages**, claim the case, and ask the driver to verify the delay.
4. Use **Refresh updates** in the driver chat and reply. Refresh the
   coordinator inbox, enter a decision reason, and select **Approve change**.
   The final status should be **Committed**. The driver chat should report
   the new appointment. Connect **DRV001** and select **SHP1017** to verify
   their appointment moved to 7 August.
5. Connect **DRV015** and select **SHP1015**. Repeat the search and review
   steps. The case stays open without an approval proposal because the
   refrigerated load has no safe move.

## Replay the checks

```bash
.venv/bin/python -m pytest tests/test_disruption_demo.py -q
.venv/bin/python -m pytest -q
```

The automated run verifies the Streamlit driver and coordinator workflows,
private persistent case messages, one alert job on repeated requests, and
a committed move that preserves both deadlines. It also verifies that a
closure arriving during review makes the proposal stale, a failed alert is
retried without dropping the request, and a forced insert failure leaves both
original bookings in place. Concurrent decisions yield one committed result.

## Live email

Set `SETUHAUL_NOTIFICATION_MODE=email` in the API process. Set
`SETUHAUL_NOTIFICATION_RECIPIENTS` to a JSON map of facilities to assigned
coordinator addresses. Configure the worker with the same database path,
`SETUHAUL_COORDINATOR_URL`, `SETUHAUL_SMTP_HOST`, `SETUHAUL_SMTP_PORT`,
`SETUHAUL_SMTP_SENDER`, and any required `SETUHAUL_SMTP_USERNAME` and
`SETUHAUL_SMTP_PASSWORD`. The worker requires SMTP STARTTLS. Run without
`--once` to poll the outbox. A successful SMTP response records server
acceptance. The message links back to the authenticated inbox. WhatsApp
delivery requires a sender integration. The demo uses local demo identities
and makes no live sends.

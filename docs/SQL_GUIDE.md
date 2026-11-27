# SQL guide

## Supplied database

The project ships with a working copy at `data/setuhaul.db`. The original source package remains unchanged.

## Runtime migration

`sql/001_runtime_tables.sql` adds:

- `slot_holds` for temporary capacity ownership and idempotency.
- `conversation_history` for server-owned chat state.
- `tool_audit` for decision evidence.
- Partial unique indexes that allow only one active hold per slot and per shipment.

The migration is idempotent and runs during FastAPI startup.

## Audit queries

Run the evidence queries with:

```bash
sqlite3 -header -column data/setuhaul.db < sql/audit_queries.sql
```

Each query is intended to support one written audit finding. A zero-row result is still evidence that the tested inconsistency was not found in this snapshot; do not report it as a discovered issue.

## Inspect runtime evidence

```sql
SELECT * FROM slot_holds ORDER BY created_at DESC;
SELECT * FROM tool_audit ORDER BY created_at DESC;
SELECT slot_id, COUNT(*) FROM slot_holds
WHERE status='ACTIVE' GROUP BY slot_id HAVING COUNT(*) > 1;
```


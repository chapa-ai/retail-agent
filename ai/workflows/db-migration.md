# Workflow: SQLite Schema Change

Safe schema change workflow for the SQLite persistence layer (Saved Reports, user preferences).

> SQLite has no Alembic. We use `Base.metadata.create_all()` on startup. Schema changes must be handled manually.

## When to Use

- Adding new columns or tables
- Changing column types or constraints
- Backfilling data in SQLite

---

## Phase 1: Validate Change

**Agent**: `architect` — `claude-opus-4-6`

Checks:
- [ ] Is the change additive? (new column with default, new table)
- [ ] If destructive — is there a data export step first?
- [ ] Will existing data survive the migration (nulls, defaults)?
- [ ] Is the change idempotent? (safe to run twice)

```
🔴 HUMAN GATE: Schema Change Approval

Change: [description]
Type: [additive / destructive]
Existing data impact: [none / migration needed]

A) Approve — proceed
B) Require changes: [specific issue]
```

---

## Phase 2: Apply Change

For additive changes, update the SQLAlchemy model — `create_all()` on restart handles new tables automatically.

For column additions to existing tables (SQLite doesn't support ADD COLUMN with constraints):

```python
# Manual migration script: scripts/migrate_<date>_<description>.py
import sqlite3

conn = sqlite3.connect("data/retail_agent.db")
conn.execute("ALTER TABLE saved_reports ADD COLUMN tags TEXT DEFAULT ''")
conn.commit()
conn.close()
```

Run before restarting the app:
```bash
python scripts/migrate_<date>_<description>.py
```

---

## Phase 3: Verify

```python
# Quick sanity check after migration
import sqlite3
conn = sqlite3.connect("data/retail_agent.db")
print(conn.execute("PRAGMA table_info(saved_reports)").fetchall())
print(conn.execute("SELECT COUNT(*) FROM saved_reports").fetchone())
conn.close()
```

Check:
- [ ] Column appears in `PRAGMA table_info`
- [ ] Row count unchanged (no data loss)
- [ ] App starts without SQLAlchemy errors

---

## Rollback

SQLite doesn't support transactional DDL reliably. Keep a backup before any destructive change:

```bash
cp data/retail_agent.db data/retail_agent.db.backup-$(date +%Y%m%d)
```

Rollback = restore the backup file.

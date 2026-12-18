# Private stock-data readiness

Run from the TEMCE repository with its Python environment:

```powershell
.\venv\Scripts\python.exe -B scripts/check_private_data_readiness.py --date 2026-12-06 --symbol فولاد
```

- Set `--date` to an explicitly completed Tehran exchange trading day, not the current calendar date by default. Choose a representative tradeable BRSAPI history symbol.
- The readiness check compares the market-wide coverage report against the official traded TSETMC universe, checks the latest local capture against a Tehran-time cutoff (default 13:00), and reports the adjusted stock input source, date window, and row count. The defaults are 99% minimum coverage and at least 60 bars in 120 calendar days.
- On the same read-only PostgreSQL repeatable-read snapshot it fetches the ordered adjusted input twice and compares SHA-256 fingerprints. After the connection closes, the same bars drive two in-memory runs of the actual event engine with a fixed one-entry/one-exit smoke strategy. The gate checks two fills and equal economic-result fingerprints (cash, equity, fills and return; random order IDs and completion timestamps are excluded). This is not a replay of a production strategy, a completeness proof across all symbols, or evidence that yesterday's database can be reconstructed. Save a dated report and run manifest for cross-run comparisons.
- The configured database's Alembic revisions must match the checkout's heads. The check never applies or stamps a migration.
- Status codes: **0 PASS**, **1 NO-GO**, **2 UNKNOWN**. SQL/reference/connection failures cannot produce PASS. `--coverage-json PATH` consumes a previously saved coverage JSON for the same trading day and does not refetch the official reference.
- No database tables, jobs, credentials, or network settings are changed. This does not replace the private configuration check, restore rehearsal, operational API check, or a full strategy replay.

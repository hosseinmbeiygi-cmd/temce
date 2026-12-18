# TEMCE — Remaining Work Master

Audit date: 2026-12-17  
Audit mode: Professional — Audit Then Fix  
Scope: current working tree at `D:\temce`; no reset, checkout, deletion, or broad fix was performed.

## Executive status

The repository is not release-ready. The strongest release blockers are an uncontrolled working tree, schema/model drift, a failing lint gate, and incomplete proof of production security/operations. Passing unit suites do not establish product readiness.

## Repository baseline

- Current branch: `main`, tracking `origin/main`.
- Related local and remote branches were inventoried; they were not checked out or merged because the working tree is already modified.
- Working tree at audit time: 603 tracked paths changed, 23,415 untracked paths, and 6 tracked deletions.
- `git diff --check`: failed on `frontend/src/__tests__/MonitorWorkspace-refresh.test.tsx:460` (blank line at EOF).
- Operational/data artifacts were preserved and were not removed.

## Verified historical fixes

These items were not counted as open because current code and executable tests support the claimed behavior:

1. Backtest cost/engine integrity: `python -m pytest tests/unit/backtesting -q` — **445 passed**.
2. ML leakage/weight-validation suite: `python -m pytest tests/unit/ml -q` — **89 passed, 2 skipped, 5 deselected**.
3. Fund identity regression suite: `python -m pytest tests/unit/services/test_fund_identity.py -q` — **16 passed**.
4. Notification token/redaction smoke tests: the selected Bale/Telegram tests — **16 passed**.

These results validate the tested paths only; they do not close the product, database, provider, or deployment findings below.

## Open findings

### RW-001 — Working tree cannot provide a trustworthy release baseline — P0

Evidence: `git status --porcelain=v1` reported 603 tracked changes, 23,415 untracked paths, and 6 deletions. The tree includes generated data, archives, reports, screenshots, and code mixed together.

Root cause: changes from multiple audit/agent runs were accumulated without a clean commit boundary or an immutable audit snapshot.

Required action: create a clean, reviewable commit/snapshot; classify generated data; remove only explicitly approved scratch artifacts; rerun all gates from that baseline.

### RW-002 — Alembic/model/schema drift — P0

Evidence: `python -m alembic check` exited 1 and emitted a large autogenerate diff including type, nullable, comment, index, and constraint changes across tables such as `instruments`, `quotes`, `trades`, `paper_trades`, `signals`, `users`, and `user_sessions`.

Root cause: database state, ORM metadata, and migration history are not a single reproducible contract.

Required action: reconcile the live schema against the intended model using reviewed migrations; run `upgrade head`, `check`, and a fresh-database rebuild in CI. Do not use `stamp` as a substitute for an applied migration without independent schema proof.

### RW-003 — Python quality gate fails — P1

Evidence: `python -m ruff check .` reported **81 errors**, including import ordering, unused imports/variables, multiple statements, unsafe zip usage, and style errors in migrations, ingestion scripts, services, and tests.

Root cause: the repository-wide lint gate is weaker than the documented release claims or has not been rerun after the latest changes.

Required action: fix or explicitly scope each finding, then make the same command a blocking CI gate. Do not auto-fix blindly across operational scripts.

### RW-004 — Frontend repository hygiene gate fails — P1

Evidence: `git diff --check` failed at `frontend/src/__tests__/MonitorWorkspace-refresh.test.tsx:460`.

Root cause: a modified test file contains trailing blank-line whitespace.

Required action: normalize the file and rerun `git diff --check`, frontend lint, test, and build.

### RW-005 — Type-check command/configuration is not a valid release proof — P1

Evidence: the audit command `python -m mypy apps/api brsapi backtesting ml services --ignore-missing-imports --no-incremental` exited 1 with `There are no .py[i] files in directory 'backtesting'` rather than producing a type-check result.

Root cause: the configured invocation and package layout do not agree.

Required action: define an explicit mypy file/package target, run it in CI from a clean checkout, and record a real pass/fail result.

### RW-006 — Token revocation remains fail-open during Redis outage — P1 security

Evidence: `core/security/tokens.py:is_token_revoked` returns `False` when Redis is unavailable or errors; the module documents that a revoked token remains usable until expiry. `is_user_session_revoked` follows the same policy. Runtime tests also logged repeated `Revocation check skipped: Redis unavailable` warnings.

Root cause: availability-first policy for a security control.

Required action: choose and document an explicit security policy. For public SaaS, use a fail-closed or bounded degraded mode with a tested maximum exposure window, alerting, and an outage drill.

### RW-007 — Queue outage fallback is not production-equivalent — P1 operations

Evidence: `jobs/queue_publisher.py` returns `None` when Redis is unavailable; `apps/worker/consumer.py` logs that the worker is idle and that the scheduler runs jobs in-process. This behavior was also observed in the comprehensive runtime logs.

Root cause: the fallback changes execution topology and delivery guarantees without a durable reconciliation/dead-letter proof.

Required action: define one explicit degraded-mode contract: durable local queue, fail-closed scheduling, or proven in-process execution with idempotency, recovery, and alert tests.

### RW-008 — Silent empty parser results remain in provider paths — P1 data integrity

Evidence: `providers/funds/parser.py:24,36,48,64`, `providers/historical/tse_archive/parser.py:24`, and `providers/historical/file_archive/parser.py:50` return `[]` for unsupported/invalid input; some paths only log a warning. Although the newer BrsApi parser contract raises structured parse errors, these legacy/provider parsers still collapse invalid data into an empty dataset.

Root cause: valid no-data and parse failure are not uniformly represented across providers.

Required action: standardize a typed parse-error/no-data contract and add regression tests proving that malformed payloads cannot be persisted as successful empty responses.

### RW-009 — Public billing/payment lifecycle is not implemented or proven — P1 / blocked for SaaS

Evidence: product-platform models exist in `models/product_platform.py` and quota dependencies are referenced by selected endpoints, but repository search found no implemented external billing provider, checkout, invoice reconciliation, or billing webhook flow. The prior productization report therefore correctly remains No-Go for public SaaS.

Root cause: entitlement data models are ahead of the external billing and reconciliation workflow.

Required action: implement provider-neutral billing events, idempotent webhook ingestion, subscription reconciliation, entitlement revocation, and end-to-end tests with a test provider.

### RW-010 — Tenant isolation is present in parts of the code but not proven globally — P1

Evidence: many models contain nullable `tenant_id` columns and selected endpoints use `require_quota`; however, legacy models still allow nullable tenant ownership and repositories expose compatibility scopes. No full route-to-repository isolation matrix or cross-tenant negative test was found in the audited evidence.

Root cause: tenant migration is incremental and legacy rows cannot always be assigned safely.

Required action: produce a complete endpoint/repository matrix, make tenant context mandatory for private resources, quarantine unassignable legacy rows, and add cross-tenant read/write denial tests.

### RW-011 — Live provider and continuous ingestion are not release-proven — P1 / blocked

Evidence: the previous private-product report records that `BRSAPI_ENABLED=false` was intentionally retained and that only a limited `AllSymbols` probe was run. Current scheduler/worker behavior also supports DB-only/in-process fallback.

Root cause: quota/provider safety prevented a full live run; the operational state is therefore intentionally unverified.

Required action: run a bounded, authorized provider canary; verify quota accounting, retry/skip/resume, source outage recovery, and data freshness with persisted evidence.

### RW-012 — Full-system release gate is not yet closed — P1

Evidence: targeted unit suites pass, but at audit cutoff the comprehensive and frontend jobs were still running; earlier reports documented comprehensive failures and environment-specific blocks. The audit therefore cannot claim a current full-suite pass until those jobs finish and their final summaries are captured.

Required action: capture final exit codes for comprehensive pytest, frontend Vitest, ESLint, frontend build, migration rebuild, security scan, and live-independent health checks from the clean baseline.

## Blocked verification

- Real credential authentication and external notification delivery were not executed; no credentials or external-send authorization were assumed.
- Full BrsApi/live ingestion was not executed to avoid uncontrolled quota consumption.
- Cross-tenant isolation against a fresh multi-tenant database was not proven because schema drift prevents treating the current DB as a stable fixture.

## Recommended order

1. Freeze and snapshot the working tree.
2. Reconcile migrations and rebuild a fresh database.
3. Restore blocking lint/type/frontend gates.
4. Resolve security and queue degraded-mode contracts.
5. Complete parser error semantics and cross-tenant negative tests.
6. Implement/prove billing and run the bounded provider canary.
7. Execute the full release matrix and update this file with command, commit, exit code, and artifact evidence.

## Audit counts

- Findings identified after deduplication: **12**
- Findings verified fixed during this audit: **4 historical fixes**
- Open findings: **8**
- Blocked/unverified findings: **3** (RW-009, RW-011, and the explicitly blocked verification items under RW-012; counted as one finding for RW-012)
- Broad code fixes performed in this phase: **0**

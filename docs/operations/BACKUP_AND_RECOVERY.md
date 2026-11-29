# Backup and Disaster Recovery

## Targets (proposed — owner approval required)

| Objective | Proposed target | Basis |
|---|---|---|
| RPO (max data loss) | ≤ 5 minutes | Managed PostgreSQL continuous WAL archiving / point-in-time recovery (PITR) |
| RTO (time to restore service) | ≤ 2 hours | Provision-from-backup + redeploy; local drill restore+verify took 1.57 s for a small dataset, so the target is dominated by provider operations and data size, not by our procedure |
| Retention | 35 days PITR + monthly snapshots kept 12 months | Typical managed-provider maximums; legal retention review pending |

## What is backed up

- **PostgreSQL** — the only system of record (tenants, ledger, audit, usage). Required: provider PITR + daily logical dumps (`pg_dump -Fc`) to separate storage.
- **Object storage** (proof photos) — enable bucket versioning and cross-region replication or a scheduled copy; metadata (`stored_objects`, SHA-256) lives in PostgreSQL, so restored files can be integrity-checked against it.
- **Configuration** — environment variables in the host secret store (export to the operator vault); the repository holds no secrets.
- Not backed up: instance filesystems (nothing durable lives there by design), `rate_limit_buckets` (ephemeral), worker heartbeat files.

## Encryption

Backups must be encrypted at rest (provider-managed keys or customer-managed KMS) and in transit. Logical dumps leaving the provider must be encrypted before storage, e.g. `age -r <recipient> -o backup.dump.age backup.dump` or `gpg --encrypt`. **Not exercised locally**: no encryption tool is available in the local toolchain/container, so the drill verified integrity (SHA-256) but not encryption. Key custody (who holds the decryption key, escrow) is an owner decision.

## Procedures

Backup (logical, per database):
```
pg_dump -Fc --no-owner --no-privileges -d <db> -f mini-courier-<date>.dump
sha256sum mini-courier-<date>.dump > mini-courier-<date>.dump.sha256
age -r <recipient> -o mini-courier-<date>.dump.age mini-courier-<date>.dump   # then delete the plaintext
```

Restore:
1. Create an empty database (owner role). 2. `pg_restore --no-owner --no-privileges --exit-on-error -d <new_db> <dump>`.
3. Re-apply runtime grants: `python scripts/db_roles.py grant --role <runtime>` (privileges are environment-specific and not part of the dump).
4. Verify: `alembic current` equals `CURRENT_SCHEMA_REVISION`; `python scripts/db_roles.py check` reports `enforced=True`; row counts/checksums against the source where available; `/api/v1/health/ready` = 200; a test sign-in.
5. Point the app at the restored database; restart workers last.

Point-in-time recovery: use the provider's PITR to a timestamp just before the incident into a **new** instance, verify as above, then switch the app's `COURIER_DATABASE_URL`. Never restore over the live database.

## Verified drill (executed)

`scripts/backup_restore_drill.py` creates a disposable database, migrates it, provisions the restricted role, seeds it through the real API (2 organizations, 20 shipments with events, couriers, vehicles), dumps it with `pg_dump -Fc`, restores into a second disposable database, compares every table's row count and content checksum, checks the revision, RLS policies and SECURITY DEFINER functions, starts the app on the restored database and signs in, then drops everything. Latest result (2026-11-29, `docs/operations/BACKUP_DRILL_RESULTS.md`): **PASSED** — 65 tables, 172 rows, 0 mismatched tables, revision `20261129_0011`, 50 RLS tables / 50 policies, 6 SECURITY DEFINER functions, readiness 200, login 200 on the restored database; dump 0.41 s (316 KB), restore 1.31 s, verify 0.26 s (restore+verify 1.57 s).

Re-run after every schema change (~10 s): `. .\scripts\load-dev-env.ps1; .venv\Scripts\python.exe scripts\backup_restore_drill.py --workdir <scratch> --report docs\operations\BACKUP_DRILL_RESULTS.md`.

## Limits of this evidence

Small synthetic dataset; local Docker PostgreSQL, not a managed provider; no PITR exercise (requires a provider); no encryption exercise; no object-storage restore (no bucket). These must be repeated on the chosen production platform before launch and then quarterly.

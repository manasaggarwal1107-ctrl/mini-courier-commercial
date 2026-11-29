# Backup/restore drill result

Executed 2026-11-29 22:35:26 India Standard Time by `scripts/backup_restore_drill.py` against disposable local PostgreSQL 17 databases (the development database was not touched).

- seeded_shipments: 20
- dump_bytes: 315920
- dump_sha256: 57d095857622f55a063e1d17031153f2ec4d7d2b88b6044c67e958d0657f3f6b
- tables: 65
- rows: 172
- mismatched_tables: []
- revision: 20261129_0011
- rls_tables: 50
- policies: 50
- security_definer_functions: 6
- ready: 200
- login_after_restore: 200
- time create_and_migrate: 2.1 s
- time seed_via_api: 3.41 s
- time pg_dump: 0.41 s
- time restore: 1.31 s
- time verify: 0.26 s

**Result: PASSED** - total 7.49 s.

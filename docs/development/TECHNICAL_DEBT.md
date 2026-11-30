# Technical Debt Register — updated after the remediation wave and full-system audit (2026-11-29)

Priority reflects product risk, not effort.

| Priority | Finding | Impact / planned resolution |
|---|---|---|
| Resolved | CI defined but never executed | Executed and passing on GitHub since 2026-11-29 (3 runs, all jobs green) |
| Resolved | All work since Phase 02 was uncommitted | Committed as `98fd359`, merged into `main` via PR #1 (`f1fbc59`) |
| High | Academic remote configured; history shared with the academic repo; branding/provenance decision pending | Owner decision before any publication |
| High | No production environment, providers, monitoring or PITR backups | See `PRODUCTION_READINESS.md` |
| Medium | Local dev `.env` still points the app at the superuser `courier_dev` (RLS bypassed in dev; startup warns) | Create a dev runtime role (`db_roles.py create`) and switch `COURIER_DATABASE_URL`; keep `COURIER_MIGRATION_DATABASE_URL` for Alembic |
| Medium | No MFA/SSO | Before onboarding real customers |
| Medium | No retention/deletion jobs (proofs, coordinates, audit, sessions, usage) | After the owner/legal retention schedule |
| Medium | S3 adapter and SMTP never exercised against real services | Contract tests in a provider sandbox |
| Medium | `storage_mb` plan limit recorded but not enforced | Meter `stored_objects.size_bytes` per org and gate uploads |
| Medium | Webhook delivery DNS-rebinding window between address check and connection (redirects are now refused) | Egress proxy in production (infrastructure decision) |
| Low | Downgrades of 0005/0006 still drop routing/delivery tables when executed (0008 and 0010 now refuse while records exist) | Add guards if downgrades are ever used outside development |
| Low | ETA-risk endpoint issues per-stop shipment lookups (N+1, bounded to 50 runs) | Batch-load shipments when run sizes grow |
| Low | Service worker never prunes old content-hashed chunks from its cache | Prune on `activate` against the current asset list |
| Medium | Legacy planner handlers still run synchronous DB work inside async handlers (body cap now applied) | Port to `framework.endpoint` when the planner is next changed |
| Medium | Routing: straight-line distances, single depot, one active dispatch per courier/vehicle | Road-network provider (approval), multi-depot, shift calendars |
| Medium | AI rules calibrated only on synthetic data; triage/question sets were used for fixes | Collect real outcomes; held-out labelled set from operations staff |
| Medium | Offline queue is foreground-only and lives in `localStorage` | IndexedDB + Background Sync where supported; native app only if requirements demand |
| Low | Tracking-number check character misses substitutions at even-weight positions (3.8 % of single typos overall, 22.6 % at position 9); now documented by `test_tracking_check_character_known_limitation_is_explicit`; generated numbers are always valid and unique | Versioned check algorithm (`MC2…`) accepting both formats — owner decision (issued numbers must stay valid) |
| Low | `style-src 'unsafe-inline'` in CSP | Remove inline styles from charts |
| Low | Runtime DB role has DML on global tables (`plans`, `billing_events`) beyond what it needs | Per-table grants in `scripts/db_roles.py` (plans read-only) |
| Low | Reserved webhook events `dispatch.completed`, `invoice.issued` not emitted yet | Emit from dispatch completion / invoice issue |
| Low | Offset pagination; analytics on demand over OLTP tables | Keyset pagination / pre-aggregation when volume requires |
| Low | `frontend/dist` tracked in git | Decide on build-at-deploy |
| Low | Starlette TestClient `httpx2` deprecation warning | Switch when stable |
| Low | Exports CSV only | XLSX/accounting connectors on demand |

## Resolved in the remediation wave and full-system audit (2026-11-29)

| Finding | Disposition | Evidence |
|---|---|---|
| API key could call `/leave` (any scope) | Explicit fail-closed route contract; keys only on opted-in routes | `test_api_key_authorization.py` |
| CI port 55433 assumption | `POSTGRES_PORT`-aware guard; CI sets 5432 | `test_ci_configuration.py`; CI passed on GitHub with port 5432 |
| Worker lacked startup checks; post-hoc timeout duplicated side effects | Preflight (exit 3, nothing claimed); statement/lock timeouts; overruns logged only | `test_worker_preflight.py` |
| Offline queue turned 401 into dismiss-only conflicts; retries after lost responses refused; mid-flight re-queue lost key and location | Error classes, auth pause/resume, backoff, retryable conflicts; transport-independent idempotency fingerprint | `queue-recovery.test.ts`, `test_offline_sync_recovery.py`, browser scenario |
| Suspended/past-due orgs could reactivate by choosing a plan; rollover never ran; no re-check; no lock | Refusal, lazy locked rollover with re-check and audit | `test_subscription_safeguards.py` |
| `.gitignore` lacked dumps/keys | `*.dump`, `*.pem`, `*.key` | `git check-ignore` |
| Webhook redirects followed (SSRF) | Redirects refused (also S3 adapter) | `test_audit_regressions.py` |
| Nested JSON → 500 | 400 everywhere | `test_audit_regressions.py` |
| Shipment create retries duplicated shipments and usage | Optional `Idempotency-Key` | `test_audit_regressions.py` |
| Planner FKs not tenant-composite | Migration 0011 | `test_migrations_final.py` |
| Lossy 0008/0010 downgrades | Refuse while records exist | `test_migrations_final.py` |
| Tracking pre-check tenant-scoped under RLS | SECURITY DEFINER boolean | suite |
| Load planning crashed for new organizations | Guided empty state | `e2e/roles.spec.ts` |
| Stale RLS/head/FK statements in docs | Corrected | docs |
| API-key `last_used_at` touched by refused requests | Updated only for allowed requests | `test_api_key_last_used_only_for_allowed_requests` |

## Resolved in the final wave (2026-11-29)

RLS not enabled; app connected as DB owner; no signing-key rotation; invitations without verified email; local-only object storage; legacy routes without body cap; no session management; no structured logging/request ids; no backup/restore evidence; worker without graceful shutdown, stale-job recovery or health; dependency audit never run; 519 KB unsplit bundle; no component/accessibility tests; Edge-only browser tests; no AI, mobile offline, API keys, webhooks, plans, entitlements, metering or platform administration.

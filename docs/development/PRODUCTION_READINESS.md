# Production Readiness Checklist

Updated 2026-11-29 (end of the final wave). Legend: **COMPLETE** (implemented + executed evidence) · **INCOMPLETE** · **BLOCKED** · **OWNER DECISION** · **EXTERNAL PROVIDER** · **LEGAL REVIEW**.

**Overall assessment: NOT production-ready.** The codebase is technically prepared (security model, tests, recovery procedure, fail-closed configuration), but launching needs owner decisions, real providers, a first CI run, production backups/monitoring on a chosen platform, a penetration test and legal review. Technical readiness ≠ business approval.

**Production target inspected read-only (2026-11-29):** Vercel project `mini-courier-commercial`, production URL serves the legacy v1.0.1 app; production environment holds only `COURIER_DATA_DIR`. No production database, secrets, SMTP or object storage exist, so deployment of the commercial release is BLOCKED until they are provisioned (owner/provider decision).

## Security & data protection

| Item | Status |
|---|---|
| Tenant isolation at application layer (membership context, scoped repositories, composite FKs) | COMPLETE |
| PostgreSQL RLS under a least-privilege runtime role; production refuses RLS-bypassing roles | COMPLETE (local + disposable DBs); production role provisioning INCOMPLETE |
| Auth hardening (Argon2id, rotation + reuse detection, `kid` key rotation, session list/revocation, verified-email invitations) | COMPLETE |
| MFA / SSO for administrators | INCOMPLETE |
| Shared rate limiting, fail-closed on backend failure | COMPLETE |
| Security headers / CSP (no `unsafe-eval`; `style-src 'unsafe-inline'` remains) | COMPLETE with residual |
| Dependency audit (pip-audit, npm audit: 0 known) | COMPLETE (2026-11-29); recurring in CI once CI runs |
| External penetration test | INCOMPLETE (OWNER DECISION: vendor) |
| Data retention schedule & deletion jobs | OWNER DECISION + LEGAL REVIEW |

## Reliability & operations

| Item | Status |
|---|---|
| Backup/restore procedure and executed local drill (checksummed, app smoke-tested) | COMPLETE (local) |
| Managed PostgreSQL with PITR, encrypted backups, restore drill on that platform | EXTERNAL PROVIDER / OWNER DECISION |
| Worker supervision, graceful shutdown, retries, dead letter, stale reclaim, health check | COMPLETE (code + tests); platform supervisor config INCOMPLETE |
| Structured logs with request ids, redaction; metrics endpoint | COMPLETE |
| Log sink, error monitoring, alert routing, on-call | EXTERNAL PROVIDER / OWNER DECISION |
| Liveness/readiness checks | COMPLETE |
| Incident response | INCOMPLETE (outline in RUNBOOK; notification duties LEGAL REVIEW) |
| Load/performance testing beyond routing benchmark | INCOMPLETE |

## Platform & delivery

| Item | Status |
|---|---|
| Fail-closed production configuration | COMPLETE |
| Deployment architecture | COMPLETE as a design; provider selection OWNER DECISION |
| CI workflow (PostgreSQL as restricted role, SQLite, typecheck, unit, build, audits, 3-browser Playwright + axe) | COMPLETE — executed on GitHub and passing (runs 46288372977, 46290085173, 46290120915 on 2026-11-29) |
| Migrations never automatic; reversible; owner-role only | COMPLETE |
| Object storage (S3-compatible adapter) | EXTERNAL PROVIDER — adapter not verified against a live bucket |
| SMTP | EXTERNAL PROVIDER — untested against a real relay |
| Provenance/branding and repository publication | OWNER DECISION |

## Product

| Item | Status |
|---|---|
| Design system, accessible shell, axe-clean main screens (3 engines) | COMPLETE; manual screen-reader review INCOMPLETE |
| Courier PWA with offline queue and idempotent sync | COMPLETE (foreground only; no background sync by design) |
| AI assistance (rule-based, audited, human-approved) | COMPLETE; real-world calibration INCOMPLETE (needs operating history); live model OWNER DECISION |
| API keys and signed webhooks | COMPLETE |
| Road-network routing, geocoding, maps, SMS | EXTERNAL PROVIDER / OWNER DECISION |

## Commercial & legal

| Item | Status |
|---|---|
| Plans, entitlements, metering, trial/grace/suspension | COMPLETE (concepts) |
| Approved prices | OWNER DECISION |
| Subscription payment provider (sandbox simulator only) | EXTERNAL PROVIDER |
| Invoice payment gateway (manual recording only) | EXTERNAL PROVIDER |
| Terms, privacy policy, DPA, cookie policy, tax treatment, SLA | LEGAL REVIEW (`docs/legal/LEGAL_AND_COMMERCIAL_REVIEW.md`) |
| Platform admin with audited support access | COMPLETE |

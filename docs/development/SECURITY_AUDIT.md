# Security Audit

Last updated: 2026-11-29 (final wave, Phases 11-15). Scope: full source/configuration review against the threat model (`docs/architecture/THREAT_MODEL.md`), automated security tests executed on PostgreSQL 17 **as the least-privilege runtime role**, browser tests, `pip-audit` and `npm audit`. Not performed: external penetration test, history secret scan, production probe, live-provider verification (no providers are connected).

## Findings closed in this wave

| Severity | Finding (from Wave 2) | Resolution | Evidence |
|---|---|---|---|
| MEDIUM | PostgreSQL RLS not enabled; app connected as the database owner | Runtime role + RLS on 50 tables + transaction-local tenant context + SECURITY DEFINER helpers; production refuses an RLS-bypassing role | `tests/test_rls.py` (12) and the full 392-test suite run as the restricted role |
| MEDIUM | `COURIER_AUTH_SECRET` rotation unsupported | `kid` header + verification-only previous keys, CSRF tokens honour previous keys | `test_security_hardening.py::test_tokens_carry_kid_and_survive_rotation_during_overlap` |
| MEDIUM | Invitations did not require a verified email | Required in preview/production | `test_invitations_require_verified_email_when_configured` |
| MEDIUM | Object storage local-dev only | S3-compatible SigV4 adapter (verified against AWS's published signing example; not against a live bucket), failure mapping, signed URL lifetime cap, production requires `COURIER_OBJECT_STORAGE=s3` | `test_sigv4_presign_matches_the_aws_published_example`, `test_s3_adapter_maps_provider_failures...` |
| LOW | Legacy planner routes lacked the body cap | Uniform 1 MB `BodyLimitMiddleware` for all `/api` routes | `test_body_cap_applies_to_legacy_planner_routes` |
| LOW | No session list | `GET/DELETE /api/v1/auth/sessions` | `test_session_list_and_targeted_revocation` |
| INFO | Dependency audit never run | `pip-audit -r backend/requirements.lock`: no known vulnerabilities; `npm audit`: 0 vulnerabilities (2026-11-29); CI now gates both | command output in `TEST_BASELINE.md` |

## Remediation wave and full-system audit (2026-11-29)

| Severity | Finding | Status |
|---|---|---|
| HIGH | API keys could reach routes without a declared permission (`/leave` removed the creator's membership) | Fixed: fail-closed, build-time-checked route contract (`test_api_key_authorization.py`) |
| HIGH | Webhook delivery followed HTTP redirects to unvalidated addresses (SSRF) | Fixed: redirects refused (`test_audit_regressions.py`) |
| HIGH | Suspended / past-due subscriptions could self-reactivate by choosing a plan | Fixed: `subscription_requires_payment` (`test_subscription_safeguards.py`) |
| MEDIUM | Worker could run as an RLS-bypassing role and without production configuration | Fixed: preflight, exit 3 before claiming (`test_worker_preflight.py`) |
| MEDIUM | Offline courier actions could be lost after session expiry or a lost response | Fixed (`queue-recovery.test.ts`, `test_offline_sync_recovery.py`, browser scenario) |
| MEDIUM | Deeply nested JSON caused a 500 | Fixed: 400 |
| MEDIUM | Two planner FKs allowed cross-tenant references at the database level | Fixed: migration 0011 |
| LOW | Runtime role grants broader than necessary (DML on global tables such as `plans`) | Open (tighten grants per table) |
| LOW | Webhook DNS-rebinding window | Open (egress proxy) |

Open findings below remain valid unless listed as fixed above.

## Bugs found by the new controls during this wave

- **RLS exposed a latent ordering bug**: changes made inside a temporary tenant scope were flushed after the scope ended and silently matched 0 rows. `tenant_scope()` now flushes before leaving (caught by the PostgreSQL run of `test_platform_admin_sees_aggregates_and_needs_a_grant_for_content`).
- Tracking-number check character misses some single-character substitutions (weights share factors with 32); the old test was flaky (~9 %). Test made deterministic; algorithm change deferred (would invalidate issued numbers). See `TECHNICAL_DEBT.md`.
- The AI evaluation harness found three rule bugs (window check from "now", "road closed" mis-triaged, "failed deliveries" answered as "delivered"); fixed with regression tests.

## Open findings

| Severity | Finding | Recommendation / owner |
|---|---|---|
| MEDIUM | Proof photos and delivery coordinates have no retention/deletion policy | Owner + legal decision; then a scheduled retention job (`stored_objects` is immutable today) |
| MEDIUM | No MFA / SSO | Add TOTP/WebAuthn for owners and admins before onboarding real customers |
| MEDIUM | No external penetration test | Commission before production release |
| LOW | RLS does not protect against SQL executed as the runtime role (defence in depth only) | Keep all SQL parameterised; code review gate |
| LOW | Webhook delivery has a DNS-rebinding window between the address check and the connection | Route outbound webhooks through an egress proxy in production |
| LOW | `style-src 'unsafe-inline'` remains in the CSP (React inline styles in charts) | Move dynamic styles to CSS variables, then drop it |
| LOW | Fixed-window limiter allows up to 2x the limit across a window boundary | Accepted; sliding window if abuse is observed |
| LOW | Registration reveals whether an email exists | Accepted trade-off (rate limited) |
| LOW | Webhook signing key falls back to an ephemeral per-process key outside production | Production requires `COURIER_WEBHOOK_SIGNING_KEY` (startup check) |
| INFO | CI executed on GitHub (2026-11-29) | Passed: runs 46288372977, 46290085173, 46290120915 |

## Secret handling

`.env` remains git-ignored and was never printed. New variables are documented in `.env.example` with empty values. Test roles get random passwords that exist only in-process and are dropped with the disposable database. API keys and refresh tokens are stored as SHA-256 digests; webhook secrets are derived, not stored. Logs pass through a redacting formatter (tested).

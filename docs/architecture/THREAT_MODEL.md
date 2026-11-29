# Threat Model (Phase 12)

Written 2026-11-29 from a source review of the current code (not a copy of earlier reports). Method: assets → trust boundaries → entry points → STRIDE-style abuse cases → implemented mitigations → residual risk. Status labels: **Mitigated (tested)**, **Mitigated (untested)**, **Residual**, **Owner decision**.

## Assets

| Asset | Why it matters |
|---|---|
| Tenant business data (shipments, addresses, contacts, invoices, payments, proofs) | Customer PII and commercial confidentiality; cross-tenant leakage is the top risk of a multi-tenant SaaS |
| Credentials and sessions (password hashes, refresh tokens, API keys, CSRF tokens) | Account takeover |
| Signing material (`COURIER_AUTH_SECRET`, `COURIER_WEBHOOK_SIGNING_KEY`, billing webhook secret, object-store keys) | Forged sessions, forged webhooks, data exfiltration |
| Proof-of-delivery photos and delivery coordinates | Personal data (location, images) |
| Financial ledger (issued invoices, payments, refunds) | Integrity and legal record keeping |
| Audit trail (audit_events, ai_audit_records, shipment/dispatch events) | Accountability; must be append-only |
| Availability of dispatch operations | Couriers on the road depend on it |

## Trust boundaries

```mermaid
flowchart LR
  B[Browser / PWA / API client] -- HTTPS, cookies or Bearer --> P[Reverse proxy / platform edge]
  P -- X-Forwarded-For (trusted hops) --> A[Starlette app]
  A -- runtime role, RLS, SET LOCAL tenant --> D[(PostgreSQL)]
  W[Worker] -- runtime role, per-job tenant --> D
  W -- signed HTTPS POST --> R[Customer webhook receivers]
  A -- SigV4 --> S[(Object storage)]
  A -- SMTP --> M[Mail relay]
  X[Billing provider] -- signed webhook --> A
  O[Operator CLI / migrations] -- owner role --> D
```

Boundaries: internet ↔ app; app ↔ database (runtime role vs. owner role); tenant ↔ tenant inside the database (RLS); staff ↔ customer portal contexts; courier ↔ the rest of the organization; platform operator ↔ tenants; app ↔ external providers.

## Abuse cases and mitigations

| # | Abuse case | Mitigation in code | Status |
|---|---|---|---|
| T1 | User of org A reads/changes org B data by changing ids in the URL/body | Tenant from verified membership only; `TenantRepository`; composite FKs; **PostgreSQL RLS** with transaction-local `app.organization_id` under a non-owner runtime role | Mitigated (tested: per-resource cross-tenant tests, `test_rls.py` as the restricted role) |
| T2 | Application bug forgets a tenant filter | RLS returns zero rows / rejects writes without the matching context | Mitigated (tested: missing/wrong context, child tables) |
| T3 | Pooled connection leaks the previous request's tenant | `set_config(..., is_local => true)` inside the request transaction; cleared at COMMIT/ROLLBACK | Mitigated (tested: same backend PID, empty setting after commit and rollback) |
| T4 | App deployed with the owner/superuser role (RLS silently bypassed) | Startup `runtime_role_report`: production refuses to start; development logs a warning | Mitigated (tested) |
| T5 | SQL injection used to switch tenant via `set_config` | Only parameterised SQLAlchemy; no string-built SQL from user input; AI never generates SQL. RLS is defence in depth against bugs, not against arbitrary SQL execution as the runtime role | Residual (documented) |
| T6 | Credential stuffing / brute force | Argon2id; per-IP and per-email login limits in the shared PostgreSQL limiter; uniform errors; dummy verification for unknown users | Mitigated (tested) |
| T7 | Stolen refresh token replay | Rotation on every use; reuse revokes the session | Mitigated (tested, Wave 1) |
| T8 | Signing key compromise / rotation | Key ids (`kid`) + verification-only previous keys (`COURIER_AUTH_SECRET_PREVIOUS`); forged/unknown-kid tokens rejected | Mitigated (tested); rotation procedure in `docs/operations/RUNBOOK.md` |
| T9 | CSRF from another site | SameSite cookies, Origin/Sec-Fetch-Site checks, HMAC CSRF token bound to the session | Mitigated (tested) |
| T10 | Lost device stays signed in | Session list + targeted revocation (`/auth/sessions`), logout-all, password change revokes others | Mitigated (tested) |
| T11 | Invitation hijack by an unverified address | Invitations bound to email; **verified email required in preview/production** (`COURIER_REQUIRE_VERIFIED_EMAIL`) | Mitigated (tested) |
| T12 | Courier sees other couriers' work / org data | Courier role = `courier.operate` only; endpoints scoped to own assigned dispatches | Mitigated (tested) |
| T13 | Customer sees another customer's shipments/invoices | Portal context from `customer_accounts`; queries filtered by org + customer; RLS | Mitigated (tested) |
| T14 | Tracking-number enumeration on the public page | Random 55-bit numbers, uniform 404, per-IP and per-number limits, city-level fields only, SECURITY DEFINER lookup returns only an org id | Mitigated (tested). Residual: check character misses some substitutions (TECHNICAL_DEBT) |
| T15 | Malicious upload (polyglot, oversized, path traversal) | Magic-byte sniffing, 700 KB cap, server-generated keys under the org prefix, key regex, no overwrite, private storage | Mitigated (tested) |
| T16 | Object store outage reported as success | Adapter maps failures to 503 `storage_unavailable` | Mitigated (tested with a fake transport); real provider not verified |
| T17 | Oversized bodies / slowloris on legacy routes | Uniform 1 MB body cap middleware for every `/api` route (Content-Length and streamed) | Mitigated (tested) |
| T18 | Error responses leak internals | Generic 500 with request id; 503 for database outage; details only in structured logs | Mitigated (tested) |
| T19 | Secrets in logs | Redacting JSON formatter (keys and JWT/Bearer/API-key/webhook-secret patterns); query strings never logged | Mitigated (tested) |
| T20 | Worker processes a job in the wrong tenant | Claim via SECURITY DEFINER (ids only); each job bound to its own org before reading; payload ids resolved inside that scope | Mitigated (tested) |
| T21 | Rate limiter outage turns limits off | Limiter errors propagate → 503 (fail closed) | Mitigated (tested) |
| T22 | Webhook SSRF into the internal network | https only; resolved addresses must be global (loopback allowed only in development/test); credentials in URLs refused | Mitigated (tested). Residual: DNS-rebinding window between check and connect |
| T23 | Forged / replayed inbound billing webhook | HMAC over raw bytes + 5-minute timestamp window; dedupe by (provider, event id) | Mitigated (tested, sandbox provider only) |
| T24 | Leaked API key | Hash-only storage, shown once, scopes ∩ creator's current role, expiry, revocation, per-key rate limit, plan gate | Mitigated (tested) |
| T25 | Platform operator browses customer data | Operator endpoints return metadata/aggregates via SECURITY DEFINER; content only with an owner-issued, time-limited support grant; every use audit-logged | Mitigated (tested) |
| T26 | AI output triggers a harmful action | AI is advisory; only `resolve_exception` is executable and only after an authorised human approves; no cancel/refund/charge paths exist | Mitigated (tested) |
| T27 | Prompt injection / hallucinated analytics | No model sees tenant data; question → approved intent catalogue → fixed query; invalid provider output discarded; unsupported questions declined | Mitigated (tested + evaluation harness) |
| T28 | Subscription lapse used to hold data hostage | Reads, export and account management are never gated; only new work | Mitigated (tested) |
| T29 | Backups unusable when needed | Restore drill with checksum comparison and app smoke test | Mitigated for local drill; production backup/PITR is an owner/provider decision |
| T30 | Dependency vulnerability | Pinned lockfiles; `pip-audit` and `npm audit` (0 findings 2026-11-29); CI gates both | Mitigated (as of the audit date) |
| T31 | Ledger tampering | Immutability triggers on issued financial records and history tables (also apply to the runtime role) | Mitigated (tested) |
| T32 | XSS / clickjacking | React escaping; strict CSP (`script-src 'self'`, `object-src 'none'`, `frame-ancestors 'none'`), COOP/CORP, nosniff | Mitigated (header tests). `style-src 'unsafe-inline'` remains (Residual) |

## Residual risks (accepted or awaiting decisions)

- RLS does not defend against arbitrary SQL executed as the runtime role (T5); keep SQL parameterised and reviewed.
- Identity tables, the audit log, idempotency records and portal account tables are application-enforced, not RLS (rationale in `SECURITY_ARCHITECTURE.md`).
- No MFA/SSO yet; no WAF/bot management chosen (owner decision, provider dependent).
- Webhook DNS rebinding window; consider an egress proxy in production.
- Proof photos/coordinates retention period undefined (owner + legal decision).
- No external penetration test has been performed.

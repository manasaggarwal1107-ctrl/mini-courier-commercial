# Master Roadmap: 15 Phases in 5 Execution Waves

## Execution waves (adopted 2026-11-27)

The 15 phases below are delivered in five coordinated waves. A wave starts only after the previous wave is implemented, tested against PostgreSQL and documented.

| Wave | Phases | Scope | Status |
|---|---|---|---|
| 1 | 03–05 | SaaS identity, tenant isolation, shipments, fleet and dispatch | **VERIFIED** (see `WAVE_1_IMPLEMENTATION_REPORT.md`) |
| 2 | 06–10 | Route optimisation, real-time delivery operations and public tracking, customer portal, finance and billing, analytics | **VERIFIED** (see `WAVE_2_IMPLEMENTATION_REPORT.md`) |
| 3 (final) | 11–15 | Design system, security and reliability, AI assistance, mobile and integrations, commercialization | **VERIFIED locally**, except Phase 15 release items awaiting owner, external-provider or legal action (`FINAL_WAVE_IMPLEMENTATION_REPORT.md`) |

Re-planning note (2026-11-29): the owner's final master prompt merged Phases 11–15 into one final wave, executed in the order 12 → 11 → 13 → 14 → 15.

Re-planning note (2026-11-28): the owner's Wave 2 master prompt merged the originally planned Waves 2 (06–07) and 3 (08–10) into a single Wave 2. Later waves were renumbered; phase numbers are unchanged.

Long-term constraints: modular monolith; PostgreSQL authoritative; migration-controlled schema; tenant isolation on every new table (organization_id + composite FKs + scoped repository + cross-tenant tests); existing algorithms preserved and never misrepresented as exact VRP; no production/academic access without explicit authorization.

## Phases

This is a controlled roadmap, not a claim of commercial readiness. Status is tracked in `IMPLEMENTATION_TRACKER.md`; acceptance criteria are evidence-based and phases are not complete merely because documents exist.

1. **Repository Audit and Engineering Foundation** — verified audit, architecture baseline, security/test/deployment findings, tracker, handoff. Acceptance: source-referenced docs; current test attempt and limits recorded; no application refactor/deployment.
2. **Backend and Database Foundation** — application lifecycle/config, PostgreSQL schema and Alembic, repository/service boundaries, isolated migrations and disposable-DB tests. Acceptance: clean DB migrates; CRUD transaction/integrity tests; no production DB touched without separate authorization.
3. **Multi-Tenant SaaS Identity and Access** — identity, organizations/branches, memberships, roles, tenant context and enforced authorization. Acceptance: cross-tenant denial tests across every resource; session/token lifecycle and recovery flows reviewed.
4. **Shipment and Parcel Management** — tenant-scoped shipment/customer/address lifecycle, validation, imports and audit history. Acceptance: API/UI CRUD, idempotency and state transition tests.
5. **Fleet, Courier and Dispatch Management** — vehicles, courier assignments, dispatch runs, availability/capacity. Acceptance: validated dispatch lifecycle and concurrency tests.
6. **Advanced Route Optimization Engine** — preserve baseline; add requirements-led VRP/time windows/multi-vehicle improvements. Acceptance: golden/regression cases, feasibility constraints and reproducible benchmark comparison.
7. **Real-Time Tracking and Delivery Operations** — event ingestion, status transitions, proof references and privacy-controlled public tracking. Acceptance: ordered/idempotent events, access tests and operational replay checks.
8. **Customer Portal** — customer identity/access and shipment visibility/actions. Acceptance: customer isolation and usability/accessibility scenarios.
9. **Finance and Billing** — invoices, payments integration, reconciliation and tax/currency policy. Acceptance: provider sandbox tests, idempotency, audit and accounting review.
10. **Analytics and Business Intelligence** — tenant-scoped operational/financial reporting. Acceptance: metric definitions, query boundaries, aggregation tests and export privacy checks.
11. **Frontend Redesign and Design System** — accessible, responsive operational UX. Acceptance: component/accessibility/browser tests for supported workflows.
12. **Security and Reliability** — threat model, hardening, backup/restore, observability, rate limits, incident/runbooks. Acceptance: reviewed security tests, recovery exercise and SLO signals.
13. **AI and Advanced Intelligence** — only data-backed assistive capabilities with human control. Acceptance: measurable evaluation, safety/privacy review, fallbacks and no autonomous irreversible delivery decisions.
14. **Mobile Applications and Integrations** — driver experience and selected maps, messaging, accounting or carrier integrations. Acceptance: device/network/offline and integration contract tests.
15. **SaaS Commercialization and Production Release** — plans/entitlements, support/legal/ops readiness and gradual release. Acceptance: owner-approved go-live checklist, support/rollback, tenant isolation evidence, restore test, monitoring and explicit release approval.

Dependencies are intentionally sequential where they establish data/security foundations; parallel implementation should not bypass tenant isolation, migration review, or acceptance evidence.
